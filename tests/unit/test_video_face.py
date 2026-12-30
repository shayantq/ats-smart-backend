import json
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2", reason="وابستگی های ویدیو لازم است")
from app.video_analytics import face  # noqa: E402
from app.video_analytics.__main__ import report_batch  # noqa: E402
from app.video_analytics.sampling import Sample, SamplingError  # noqa: E402


def test_scaled_pose_and_axis_order():
    pitch, yaw, roll = np.radians([12, -30, 45])
    rx = cv2.Rodrigues(np.array([pitch, 0, 0]))[0]
    ry = cv2.Rodrigues(np.array([0, yaw, 0]))[0]
    rz = cv2.Rodrigues(np.array([0, 0, roll]))[0]
    matrix = np.eye(4)
    matrix[:3, :3] = 1.7 * rz @ ry @ rx
    matrix[:3, 3] = [1, 2, -40]
    assert face.head_angles(matrix) == pytest.approx({"pitch_deg": 12, "yaw_deg": -30, "roll_deg": 45})


@pytest.mark.parametrize("matrix", [np.zeros((4, 4)), np.eye(3), np.diag([1, 1, -1, 1]), np.full((4, 4), np.nan)])
def test_invalid_pose(matrix):
    assert face.head_angles(matrix) is None


def eye_mesh(dx=0, dy=0, angle=0):
    mesh: list[SimpleNamespace | None] = [None] * 478
    rotation = cv2.getRotationMatrix2D((0, 0), angle, 1)[:, :2]
    for indices, center in [((33, 133, 159, 145, 468), 100), ((362, 263, 386, 374, 473), 300)]:
        for i, point in zip(indices, [(-40, 0), (40, 0), (0, -10), (0, 10), (dx, dy)]):
            x, y = rotation @ point
            mesh[i] = SimpleNamespace(x=(center + x) / 400, y=(100 + y) / 200)
    return mesh


@pytest.mark.parametrize("angle", [0, 35, -20])
@pytest.mark.parametrize("dx,dy", [(0, 0), (-16, 5), (16, -5)])
def test_gaze_uses_eye_axes_and_pixel_aspect(angle, dx, dy):
    result = face.gaze_proxy(eye_mesh(dx, dy, angle), 400, 200)
    assert result == pytest.approx({"horizontal_ratio": dx / 80, "vertical_ratio": dy / 20})


def test_closed_or_missing_eye_has_no_gaze_value():
    mesh = eye_mesh()
    mesh[145] = mesh[159]
    assert face.gaze_proxy(mesh, 400, 200) is None
    assert face.gaze_proxy(mesh[:468], 400, 200) is None
    assert face.gaze_proxy(eye_mesh(60), 400, 200) is None


@pytest.mark.parametrize("count,status", [(0, "no_face"), (2, "multiple_faces")])
def test_ambiguous_frames_have_no_measurements(count, status):
    result = SimpleNamespace(face_landmarks=[eye_mesh()] * count)
    assert face.measure_face(result, 400, 200) == {"face_status": status, "head_pose": None, "gaze_proxy": None}


def test_batch_preserves_original_times_and_keeps_mesh_private(capsys):
    batch = (Sample(8, 320.25, 820.25, np.zeros((2, 2, 3))),)
    report_batch(batch)
    original = json.loads(capsys.readouterr().out)["samples"][0]
    assert original == {"index": 8, "timestamp_ms": 320.25, "timeline_ms": 820.25}
    result = SimpleNamespace(face_landmarks=[eye_mesh()], facial_transformation_matrixes=[np.eye(4)])
    report_batch(batch, estimate=lambda _: face.measure_face(result, 400, 200))
    row = json.loads(capsys.readouterr().out)["samples"][0]
    assert row == {**original, **face.measure_face(result, 400, 200)}
    assert set(row) == {*original, "head_pose", "gaze_proxy", "face_status"}


def test_unverified_model_rejected(tmp_path):
    pytest.importorskip("mediapipe")
    path = tmp_path / "invalid.task"
    path.write_bytes(b"invalid")
    with pytest.raises(SamplingError, match="invalid_face_model"):
        with face.face_estimator(path):
            pytest.fail("مدل نامعتبر پذیرفته شد")


def test_real_model_with_public_fixture():
    # تصویر نمونه رسمی MediaPipe و مدل از بیرون کانتینر به صورت فقط خواندنی وصل می شوند.
    if "VIDEO_TEST_ASSETS" not in os.environ:
        pytest.skip("مسیر مدل و تصویر عمومی با VIDEO_TEST_ASSETS تعیین می شود")
    assets = Path(os.environ["VIDEO_TEST_ASSETS"])
    portrait = cv2.imread(str(assets / "portrait-test.jpg"))
    assert portrait is not None
    with face.face_estimator(assets / "face_landmarker.task") as estimate:
        first = estimate(Sample(0, 0, None, portrait))
        assert first["face_status"] == "single_face"
        assert all(np.isfinite(v) for v in first["head_pose"].values())
        assert all(abs(v) <= 0.5 for v in first["gaze_proxy"].values())
        blank = estimate(Sample(1, 500, None, np.zeros_like(portrait)))
        assert blank == {"face_status": "no_face", "head_pose": None, "gaze_proxy": None}


def test_tile_fallback_merges_repeated_face_and_rejects_another_person():
    image = np.zeros((600, 900, 3), dtype=np.uint8)
    tiles = list(face._tiles(900, 600))

    def results(centers):
        for (x, y, side), center in zip(tiles, centers):
            points = []
            if center is not None:
                points = [
                    SimpleNamespace(x=(center + dx - x) / side, y=(200 + dy - y) / side)
                    for dx, dy in [(-50, -60), (50, 60)]
                ]
            yield SimpleNamespace(face_landmarks=[points] if points else [], facial_transformation_matrixes=[np.eye(4)])

    repeated = iter(results([300, 300] + [None] * (len(tiles) - 2)))
    row = face._tile_measurement(image, lambda _: next(repeated))
    assert row["face_status"] == "single_face" and row["face_source"] == "tile"
    assert row["head_pose"]["yaw_deg"] == 0
    separate = iter(results([100, 450]))
    row = face._tile_measurement(image, lambda _: next(separate))
    assert row["face_reason"] == "conflicting_tiles"
    assert row["face_status"] == "multiple_faces" and row["head_pose"] is None and row["gaze_proxy"] is None

    conflict = iter(results([280, 330] + [None] * (len(tiles) - 2)))
    row = face._tile_measurement(image, lambda _: next(conflict), on_mesh=lambda *_: pytest.fail("ambiguous"))
    assert row == dict(face_status="ambiguous_face", face_reason="conflicting_tiles", head_pose=None, gaze_proxy=None)


@pytest.mark.parametrize("bounds", [(-0.02, 0.3), (0.4, 0.41), (0.2, np.nan)])
def test_clipped_tiny_or_invalid_mesh_is_not_used(bounds):
    points = [SimpleNamespace(x=value, y=value) for value in bounds]
    output = SimpleNamespace(face_landmarks=[points], facial_transformation_matrixes=[np.eye(4)])
    row = face._tile_measurement(np.zeros((600, 900, 3), dtype=np.uint8), lambda _: output)
    assert row == {"face_status": "no_face", "head_pose": None, "gaze_proxy": None}

import json
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2", reason="وابستگی های ویدیو لازم است")
from app.video_analytics.__main__ import report_batch  # noqa: E402
from app.video_analytics.pose import UpperBodyTracker, pose_estimator  # noqa: E402
from app.video_analytics.sampling import Sample, SamplingError  # noqa: E402


def skeleton(shift=0):
    points = [SimpleNamespace(presence=0, visibility=0) for _ in range(33)]
    for i, x, y in [(11, 120, 25), (12, 80, 25), (15, 150, 50), (16, 50, 50), (23, 110, 75), (24, 90, 75)]:
        points[i] = SimpleNamespace(x=(x + shift) / 200, y=y / 100, presence=1, visibility=1)
    return points


def test_body_translation_and_independent_hand_motion():
    tracker = UpperBodyTracker(3)
    first = tracker.measure([skeleton()], 200, 100, 25)["upper_body"]
    assert first["shoulder_center"]["speed_px_s"] is None
    assert first["shoulder_width_px"] == 40
    assert first["shoulder_tilt_deg"] == first["torso_from_vertical_deg"] == 0
    moved = skeleton(10)
    moved[15].y += 0.1
    body = tracker.measure([moved], 200, 100, 425)["upper_body"]
    assert body["interval_ms"] == 400
    assert body["shoulder_center"]["speed_px_s"] == pytest.approx(25)
    assert body["left_wrist"]["delta_px"] == pytest.approx([10, 10])
    assert body["left_wrist"]["relative_speed_px_s"] == pytest.approx(25)
    assert body["right_wrist"]["relative_speed_px_s"] == pytest.approx(0)


def test_angles_use_actual_image_dimensions():
    points = skeleton()
    points[11].y += 0.4
    body = UpperBodyTracker(3).measure([points], 200, 100, 0)["upper_body"]
    assert body["shoulder_tilt_deg"] == pytest.approx(45)


@pytest.mark.parametrize("count", [0, 2])
def test_lost_or_ambiguous_pose_breaks_continuity(count):
    tracker = UpperBodyTracker(3)
    tracker.measure([skeleton()], 200, 100, 0)
    assert tracker.measure([skeleton()] * count, 200, 100, 300)["upper_body"] is None
    assert tracker.measure([skeleton()], 200, 100, 600)["upper_body"]["left_wrist"]["delta_px"] is None


@pytest.mark.parametrize("next_ms", [0, 100, 1500])
def test_timestamp_discontinuity(next_ms):
    tracker = UpperBodyTracker(3)
    tracker.measure([skeleton()], 200, 100, 100)
    body = tracker.measure([skeleton(10)], 200, 100, next_ms)["upper_body"]
    assert body["interval_ms"] is None
    assert body["shoulder_center"]["delta_px"] is None


@pytest.mark.parametrize("field,value", [("presence", 0.2), ("visibility", None), ("x", -0.1), ("y", np.nan)])
def test_partial_visibility_preserves_only_observed_points(field, value):
    tracker = UpperBodyTracker(3)
    points = skeleton()
    setattr(points[15], field, value)
    points[23].visibility = 0
    body = tracker.measure([points], 200, 100, 0)["upper_body"]
    assert body["torso_from_vertical_deg"] is None
    assert body["left_wrist"] is None
    assert body["right_wrist"]["x_px"] == 50
    next_body = tracker.measure([skeleton()], 200, 100, 300)["upper_body"]
    assert next_body["left_wrist"]["speed_px_s"] is None
    assert next_body["right_wrist"]["speed_px_s"] == 0


@pytest.mark.parametrize("change", ["jump", "scale", "swap", "missing", "gap"])
def test_disconnected_shoulders_do_not_bridge_tracks(change):
    tracker = UpperBodyTracker(3)
    tracker.measure([skeleton()], 200, 100, 0)
    next_points = skeleton(40 if change == "jump" else 0)
    if change == "scale":
        next_points[11].x, next_points[12].x = 0.75, 0.25
    elif change == "swap":
        next_points[11], next_points[12] = next_points[12], next_points[11]
    elif change == "missing":
        next_points[12].visibility = 0
    now = 650 if change == "gap" else 330
    body = tracker.measure([next_points], 200, 100, now)["upper_body"]
    assert body["interval_ms"] is None
    assert body["left_wrist"]["x_px"] is not None
    assert body["left_wrist"]["relative_speed_px_s"] is None
    assert body["right_wrist"]["delta_px"] is None
    following = tracker.measure([next_points], 200, 100, now + 330)["upper_body"]
    assert following["left_wrist"]["speed_px_s"] == (None if change == "missing" else 0)


def test_combined_output_keeps_timestamps_across_batches(capsys):
    tracker = UpperBodyTracker(3)
    for index in range(2):
        frame = Sample(index, index * 350, 1250 + index * 350, np.zeros((2, 2, 3)))
        report_batch(
            (frame,),
            estimate=lambda _: {"face_status": "no_face"},
            pose=lambda f: tracker.measure([skeleton()], 200, 100, f.timestamp_ms),
        )
    row = json.loads(capsys.readouterr().out.splitlines()[-1])["samples"][0]
    assert row["timestamp_ms"] == 350 and row["timeline_ms"] == 1600
    assert row["face_status"] == "no_face"
    assert row["upper_body"]["interval_ms"] == 350


def test_bad_model(tmp_path):
    pytest.importorskip("mediapipe")
    path = tmp_path / "bad.task"
    path.write_bytes(b"bad")
    with pytest.raises(SamplingError, match="invalid_pose_model"):
        with pose_estimator(path, 3):
            pytest.fail("مدل نامعتبر پذیرفته شد")


def test_pose_model_with_public_sample():
    if "VIDEO_TEST_ASSETS" not in os.environ:
        pytest.skip("مسیر مدل و تصویر عمومی با VIDEO_TEST_ASSETS تعیین می شود")
    root = Path(os.environ["VIDEO_TEST_ASSETS"])
    image = cv2.imread(str(root / "pose-test.jpg"))
    assert image is not None
    with pose_estimator(root / "pose_landmarker_lite.task", 3) as estimate:
        body = estimate(Sample(0, 0, None, image))["upper_body"]
        assert body["shoulder_width_px"] > 0
        assert body["left_wrist"] and body["right_wrist"]
        assert estimate(Sample(1, 330, None, np.zeros_like(image)))["upper_body"] is None

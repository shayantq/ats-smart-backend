import json
import logging
import weakref
from types import SimpleNamespace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2", reason="وابستگی های ویدیو لازم است")
from app.video_analytics.__main__ import report_batch  # noqa: E402
from app.video_analytics.quality import QualityMonitor, Thresholds  # noqa: E402
from app.video_analytics.sampling import Sample  # noqa: E402


def face():
    return {
        "face_status": "single_face",
        "head_pose": {"yaw_deg": 0, "pitch_deg": 0, "roll_deg": 0},
        "gaze_proxy": {"horizontal_ratio": 0},
        "facial_movement": {"ratios": {"a": 0, "b": 0}},
        "pose_status": "single_pose",
        "upper_body": dict.fromkeys(("shoulder_center", "right_wrist", "left_wrist", "torso_from_vertical_deg"), 0),
    }


def image(level=120):
    rng = np.random.default_rng(42)
    return rng.integers(level - 25, level + 25, size=(320, 320, 3), dtype=np.uint8)


def locate(monitor, x=0.25, origin: str | tuple[int, int, int] = "full"):
    mesh = [SimpleNamespace(x=0.5, y=0.5)] * 478
    mesh[5] = SimpleNamespace(x=x, y=0.25)
    mesh[6] = SimpleNamespace(x=0.75, y=0.75)
    monitor.locate(mesh, origin, (320, 320))


@pytest.mark.parametrize("bad", [0, 29, 30, 31, 100])
def test_strict_limit_and_no_double_counting(bad, caplog):
    monitor = QualityMonitor(5)
    for i in range(100):
        row = face()
        monitor.record(row, {"blur", "underexposure"} if i < bad else set())
        if i < bad:
            assert row["visual_quality"]["status"] == "insufficient_visual_data"
            assert all(row[k] is None for k in row["visual_quality"]["modules"])
    with caplog.at_level(logging.WARNING):
        summary = monitor.summary()
        assert summary is not None
    assert summary["insufficient_frames"] == bad
    assert summary["intervals"] == int(bad > 0)
    assert summary["module_confidence"]["head_pose"] == 100 - bad
    assert summary["warning"] == (bad > 30)
    assert len(caplog.records) == int(bad > 30)
    assert summary["confidence"] == pytest.approx((100 - bad) * min(1, (100 - bad) / 70), abs=0.005)


def test_partial_module_availability_and_intervals():
    monitor = QualityMonitor(3)
    assert monitor.summary() is None
    ids = []
    for bad in [True, True, False, True]:
        row = face()
        row["gaze_proxy"] = None
        row["facial_movement"]["ratios"]["a"] = None
        monitor.record(row, {"blur"} if bad else set())
        ids.append(row["visual_quality"]["interval_id"])
        if not bad:
            assert row["visual_quality"]["confidence"] == 62.5
    assert ids == [1, 1, None, 2]
    summary = monitor.summary()
    assert summary is not None
    assert summary["module_confidence"]["facial_movement"] == 12.5


@pytest.mark.parametrize(
    "pixels,reason",
    [
        (np.zeros((360, 640, 3), np.uint8), "camera_interruption"),
        (np.full((360, 640, 3), 249, np.uint8), "overexposure"),
        (np.full((360, 640, 3), 20, np.uint8), "underexposure"),
        (cv2.GaussianBlur(image(), (25, 25), 6), "blur"),
        (image()[:120], "insufficient_resolution"),
    ],
)
def test_pixels_checked_even_without_face(pixels, reason):
    issues = QualityMonitor(5).inspect(Sample(0, 0, None, pixels), {"face_status": "no_face"})
    assert {reason, "no_face"} <= issues


def test_landmarks_do_not_override_occlusion_or_backlight():
    monitor = QualityMonitor(3)
    pixels = image()
    pixels[130:190, 130:190] = 50
    locate(monitor)
    assert "possible_occlusion" in monitor.inspect(Sample(0, 0, None, pixels), face())
    pixels[:] = 250
    pixels[80:240, 80:240] = image(50)[:160, :160]
    locate(monitor)
    assert "backlighting" in monitor.inspect(Sample(1, 330, None, pixels), face())


@pytest.mark.parametrize("cover", [35, 185])
def test_uniform_region_even_if_landmarks_miss_the_cover(cover):
    monitor = QualityMonitor(5)
    pixels = image()
    pixels[180:236, 100:220] = cover
    locate(monitor)
    assert "possible_occlusion" in monitor.inspect(Sample(0, 0, None, pixels), face())


@pytest.mark.parametrize("level", [70, 120, 185])
def test_textured_regions_over_a_range_of_signal_levels(level):
    pixels = image(level)
    pixels[:160] += 35
    monitor = QualityMonitor(5)
    locate(monitor)
    assert not monitor.inspect(Sample(0, 0, None, pixels), face())


def test_configurable_minimum_size():
    sample = Sample(0, 0, None, image())
    assert "insufficient_resolution" not in QualityMonitor(3).inspect(sample, {})
    assert "insufficient_resolution" in QualityMonitor(3, Thresholds(min_height=360)).inspect(sample, {})


@pytest.mark.parametrize("axis", ["pitch", "yaw", "roll"])
def test_extreme_angle(axis):
    monitor = QualityMonitor(3)
    locate(monitor)
    row = face()
    row["head_pose"][axis + "_deg"] = -65
    assert "extreme_view_angle" in monitor.inspect(Sample(0, 0, None, image()), row)


def test_tile_coordinates_and_leaving_frame():
    monitor = QualityMonitor(3)
    locate(monitor, x=0.0, origin=(80, 80, 160))
    assert "face_out_of_frame" not in monitor.inspect(Sample(0, 0, None, image()), face())
    locate(monitor, x=0.0)
    assert "face_out_of_frame" in monitor.inspect(Sample(1, 330, None, image()), face())
    assert "face_out_of_frame" in monitor.inspect(Sample(2, 670, None, image()), {"face_status": "no_face"})
    assert "multiple_faces" in monitor.inspect(Sample(3, 1000, None, image()), {"face_status": "multiple_faces"})


def test_freeze_and_time_gap():
    monitor = QualityMonitor(3, Thresholds(freeze_ms=500))
    for t, expected in [(0, False), (330, False), (670, True), (2000, True), (2330, False)]:
        issues = monitor.inspect(Sample(0, t, None, image()), {})
        assert ("camera_interruption" in issues) == expected


def test_noisy_freeze_expires_and_recovers():
    tracker = QualityMonitor(5, Thresholds(freeze_ms=600))
    rng = np.random.default_rng(7)
    original = image()
    for i in range(5):
        frame = original + rng.integers(0, 3, original.shape, dtype=np.uint8)
        issues = tracker.inspect(Sample(i, 200 * i, None, frame), {})
        assert ("camera_interruption" in issues) == (i >= 3)
    original[160:180, 160:180] += 60
    assert "camera_interruption" not in tracker.inspect(Sample(5, 1000, None, original), {})


def test_local_motion_and_slow_drift_do_not_freeze():
    tracker = QualityMonitor(5, Thresholds(freeze_ms=600))
    for i in range(12):
        pixels = image()
        pixels[160:180, 160:180] += 30 * (i % 2)
        assert "camera_interruption" not in tracker.inspect(Sample(i, i * 200, None, pixels), {})
    tracker = QualityMonitor(5, Thresholds(freeze_ms=600))
    for i in range(12):
        assert "camera_interruption" not in tracker.inspect(Sample(i, i * 200, None, image() + i), {})


def test_configurable_noise_limits():
    with pytest.raises(ValueError):
        Thresholds(freeze_mean_delta=3, freeze_block_delta=1)
    tracker = QualityMonitor(5, Thresholds(freeze_ms=200, freeze_mean_delta=2.1, freeze_block_delta=4))
    tracker.inspect(Sample(0, 0, None, image()), {})
    assert "camera_interruption" in tracker.inspect(Sample(1, 200, None, image() + 2), {})


def test_black_and_frozen_samples_bypass_both_models_and_keep_time(capsys):
    tracker = QualityMonitor(5, Thresholds(freeze_ms=200))
    pixels = image()
    pixels[:160] += 35
    calls = []

    def estimate(frame):
        calls.append(("face", frame.frame_index))
        locate(tracker)
        return face()

    def pose(frame):
        calls.append(("pose", frame.frame_index))
        return {"pose_status": "single_pose", "upper_body": face()["upper_body"]}

    frames = [pixels, pixels, np.zeros_like(pixels), pixels]
    samples = tuple(Sample(i, i * 200, 1250 + i * 200, f) for i, f in enumerate(frames))
    report_batch(samples, estimate=estimate, pose=pose, quality=tracker)
    assert calls == [("face", 0), ("pose", 0), ("face", 3), ("pose", 3)]
    rows = json.loads(capsys.readouterr().out)["samples"]
    for i in (1, 2):
        row = rows[i]
        assert row["timeline_ms"] == 1250 + i * 200
        assert row["face_status"] == row["pose_status"] == "skipped_quality"
        assert row["visual_quality"]["confidence"] == 0
        assert "camera_interruption" in row["visual_quality"]["issues"]
    summary = tracker.summary()
    assert summary is not None
    assert summary["insufficient_frames"] == 2
    summary = tracker.summary()
    assert summary is not None
    assert summary["intervals"] == 1


def test_single_rgb_conversion_per_sample_is_not_retained(monkeypatch, capsys):
    refs = []
    convert = cv2.cvtColor

    def count(image, code):
        converted = convert(image, code)
        if code == cv2.COLOR_BGR2RGB:
            assert not refs or refs[-1]() is None
            refs.append(weakref.ref(converted))
        return converted

    def inspect(frame):
        assert frame.as_rgb() is refs[-1]()
        return {}

    monkeypatch.setattr(cv2, "cvtColor", count)
    frames = tuple(Sample(i, 200 * i, None, image()) for i in range(2))
    report_batch(frames, estimate=inspect, pose=inspect)
    assert len(refs) == 2 and refs[-1]() is None


@pytest.mark.parametrize("side,too_small", [(40, True), (60, False)])
def test_face_size_measured_in_original_pixels(side, too_small):
    tracker = QualityMonitor(3)
    mesh = [SimpleNamespace(x=0.5, y=0.5)] * 478
    for i, sign in enumerate((-1, 1)):
        mesh[i] = SimpleNamespace(x=0.5 + sign * side / 3840, y=0.5 + sign * side / 2160)
    tracker.locate(mesh, "full", (1080, 1920))
    pixels = np.tile(image(), (4, 6, 1))[:1080]
    pixels[:540] += 50
    issues = tracker.inspect(Sample(0, 0, None, pixels), face())
    assert ("insufficient_resolution" in issues) == too_small


@pytest.mark.parametrize("limits", [{"blur": np.nan}, {"yaw": 190}, {"edge": 1}, {"dark": 240}, {"dark": True}])
def test_invalid_config(limits):
    with pytest.raises(ValueError):
        Thresholds(**limits)


def test_cut_resets_tracking_and_keeps_timestamp(capsys):
    tracker = QualityMonitor(5)
    resets = []
    pixels = image()
    pixels[:160] += 65
    sample = Sample(0, 200, 1250, pixels)
    reset = {name: lambda n=name: resets.append(n) for name in ("facial_movement", "upper_body")}
    report_batch((sample,), estimate=lambda _: face(), quality=tracker, reset=reset)
    row = json.loads(capsys.readouterr().out)["samples"][0]
    assert resets == ["facial_movement"]
    assert row["timestamp_ms"] == 200 and row["timeline_ms"] == 1250
    assert row["visual_quality"]["issues"] == ["invalid_landmarks"]
    assert row["upper_body"] == face()["upper_body"]
    assert row["visual_quality"]["confidence"] == 25
    assert row["facial_movement"] is row["head_pose"] is row["gaze_proxy"] is None


def test_no_models_never_reports_available_data(capsys):
    monitor = QualityMonitor(3)
    pixels = image()
    pixels[:160] += 35
    report_batch((Sample(0, 0, None, pixels),), quality=monitor)
    quality = json.loads(capsys.readouterr().out)["samples"][0]["visual_quality"]
    assert quality["issues"] == ["missing_measurements"]
    assert quality["status"] == "insufficient_visual_data"
    assert quality["modules"] == {}
    summary = monitor.summary()
    assert summary is not None
    assert quality["confidence"] == summary["confidence"] == 0


def test_multiple_poses_preserve_face_and_only_reset_body(capsys):
    monitor = QualityMonitor(5)
    locate(monitor)
    pixels = image()
    pixels[:160] += 35
    resets = []
    report_batch(
        (Sample(0, 0, 123, pixels),),
        estimate=lambda _: face(),
        pose=lambda _: {"pose_status": "multiple_poses", "upper_body": None},
        quality=monitor,
        reset={"upper_body": lambda: resets.append("body"), "facial_movement": lambda: pytest.fail("face")},
    )
    row = json.loads(capsys.readouterr().out)["samples"][0]
    assert resets == ["body"] and row["timeline_ms"] == 123
    assert row["visual_quality"]["unavailable_modules"] == ["upper_body"]
    assert row["visual_quality"]["confidence"] == 75
    for key in ("gaze_proxy", "head_pose", "facial_movement"):
        assert row[key] == face()[key]


@pytest.mark.parametrize("global_blur", [False, True])
def test_blur_scope_and_overlapping_defects(global_blur):
    monitor = QualityMonitor(3)
    locate(monitor)
    pixels = image()
    pixels[:160] += 35
    pixels[80:240, 80:240] = 125
    if global_blur:
        pixels[:] = 125
    row = face()
    issues = monitor.inspect(Sample(0, 0, None, pixels), row)
    assert "blur" in issues
    monitor.record(row, issues)
    assert row["facial_movement"] is None
    assert (row["upper_body"] is None) == global_blur
    summary = monitor.summary()
    assert summary is not None
    assert summary["insufficient_frames"] == 1


@pytest.mark.parametrize("status", ["no_face", "multiple_faces", "ambiguous_face"])
def test_uncertain_face_keeps_body(status):
    monitor = QualityMonitor(5)
    row = face()
    row["face_status"] = status
    pixels = image()
    pixels[:160] += 35
    monitor.record(row, monitor.inspect(Sample(0, 0, None, pixels), row))
    assert row["upper_body"] == face()["upper_body"]
    assert row["visual_quality"]["issues"] == [status]
    assert row["visual_quality"]["modules"]["upper_body"] == 100
    assert row["visual_quality"]["modules"]["head_pose"] == 0

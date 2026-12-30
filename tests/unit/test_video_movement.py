import json
from types import SimpleNamespace

import numpy as np
import pytest

from app.video_analytics.movement import MovementTracker, geometry


def mesh(opening=0.3, brow=0.2, gap=0.03, jaw=0.5):
    p = [SimpleNamespace(x=0.5, y=0.5) for _ in range(478)]
    for i, x in [(33, -0.5), (133, -0.2), (362, 0.2), (263, 0.5), (61, -0.2), (291, 0.2)]:
        p[i].x += x / 2
    for i in [145, 374]:
        p[i].y += opening * 0.15
    for i in [70, 105, 107, 336, 334, 300]:
        p[i].y -= brow / 2
    p[1].y += 0.1
    p[152].y += 0.1 + jaw / 2
    p[13].y = 0.72
    p[14].y = 0.72 + gap / 2
    return p


def test_motion_units_and_scale():
    tracker = MovementTracker(5)
    first = tracker.update(mesh(), 200, 200, 50, "full")
    assert first is not None
    assert first["change_per_sec"] is None
    moved = tracker.update(mesh(brow=0.3, gap=0.13, jaw=0.55), 200, 200, 250, "full")
    assert moved is not None and moved["change_per_sec"] is not None
    assert moved["change_per_sec"]["left_brow_height"] == pytest.approx(0.5)
    assert moved["change_per_sec"]["lip_gap"] == pytest.approx(0.5)
    assert moved["change_per_sec"]["chin_to_nose_vertical"] == pytest.approx(0.25)
    scaled = geometry(mesh(), 800, 800)
    assert scaled is not None
    assert scaled[0] == pytest.approx(first["ratios"])


@pytest.mark.parametrize("fps", [2, 3, 4, 5])
def test_blink_reporting_is_explicitly_sampled(fps):
    sample = MovementTracker(fps).update(mesh(), 200, 200, 0, "full")
    assert sample is not None
    blink = sample["sampled_blinks"]
    if fps == 2:
        assert blink is None
    else:
        assert blink["coverage"] == "sampled_cycles_only"
        assert blink["sampled_cycles_per_min"] is None


def test_only_completed_observed_bilateral_cycles_count():
    tracker = MovementTracker(5)
    events = []
    blink = None
    for i in range(151):
        state = tracker.update(mesh(0.03 if i in (2, 3, 10) else 0.3), 200, 200, i * 200, "full")
        assert state is not None
        blink = state["sampled_blinks"]
        assert blink is not None
        if blink["observed_cycle"]:
            events.append(i)
        if i < 150:
            assert blink["sampled_cycles_per_min"] is None
    assert events == [4, 11]
    assert blink is not None
    assert blink["sampled_cycles_per_min"] == 4


@pytest.mark.parametrize("middle", [None, [], mesh()[:477]])
def test_missing_face_resets_blink_and_motion(middle):
    tracker = MovementTracker(5)
    tracker.update(mesh(), 200, 200, 0, "full")
    tracker.update(mesh(0.02), 200, 200, 200, "full")
    assert tracker.update(middle, 200, 200, 400, "full") is None
    row = tracker.update(mesh(), 200, 200, 600, "full")
    assert row is not None and row["sampled_blinks"] is not None
    assert row["sampled_blinks"]["observed_cycle"] is None
    assert row["change_per_sec"] is None


@pytest.mark.parametrize("time,source", [(0, "full"), (1000, "full"), (200, (0, 0, 200))])
def test_discontinuities(time, source):
    tracker = MovementTracker(5)
    tracker.update(mesh(), 200, 200, 0, "full")
    sample = tracker.update(mesh(), 200, 200, time, source)
    assert sample is not None
    assert sample["interval_ms"] is None


def test_sudden_axis_change_breaks_blink_and_movement_history():
    tracker = MovementTracker(5)
    tracker.update(mesh(), 200, 200, 0, "full")
    tracker.update(mesh(0.02), 200, 200, 200, "full")
    rotated = mesh()
    for point in rotated:
        point.x, point.y = 1 - point.y, point.x
    result = tracker.update(rotated, 200, 200, 400, "full")
    assert result is not None and result["sampled_blinks"] is not None
    assert result["interval_ms"] is result["change_per_sec"] is None
    assert result["sampled_blinks"]["segment_cycles"] == 0
    assert result["sampled_blinks"]["observed_cycle"] is None


def test_bad_points_and_missing_features():
    p = mesh()
    p[14].y = float("nan")
    p[145].y = -1
    row = MovementTracker(5).update(p, 200, 200, 0, "full")
    assert row is not None
    assert row["ratios"]["lip_gap"] is None
    assert row["sampled_blinks"] is None
    json.dumps(row, allow_nan=False)
    p[33].x = p[263].x
    assert geometry(p, 200, 200) is None
    sample = MovementTracker(2).update(mesh(), 200, 200, 0, "full")
    assert sample is not None
    assert sample["sampled_blinks"] is None


def test_tiled_mesh_is_reused_once():
    pytest.importorskip("cv2")
    from app.video_analytics.face import _tile_measurement

    calls = []
    results = [SimpleNamespace(face_landmarks=[mesh()], facial_transformation_matrixes=[np.eye(4)])]
    empty = SimpleNamespace(face_landmarks=[])
    result = _tile_measurement(
        np.zeros((480, 640, 3), dtype=np.uint8),
        lambda _: results.pop() if results else empty,
        on_mesh=lambda *args: calls.append(args),
    )
    assert result["face_source"] == "tile" and len(calls) == 1
    assert geometry(*calls[0][:3]) is not None

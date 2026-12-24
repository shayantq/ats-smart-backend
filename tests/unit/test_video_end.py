import io
import json
import struct
import sys
import weakref
from contextlib import contextmanager

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
from app.video_analytics import __main__ as cli  # noqa: E402
from app.video_analytics import face, pose, sampling  # noqa: E402
from app.video_analytics.container_frames import _elements, container_frames  # noqa: E402


def clip(tmp_path, suffix="webm"):
    path = tmp_path / ("variable." + suffix)
    codec = "VP80" if suffix == "webm" else "mp4v"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*codec), 5, (320, 240))
    try:
        assert writer.isOpened()
        rng = np.random.default_rng(42)
        for _ in range(6):
            pixels = rng.integers(30, 150, (240, 320, 3), dtype=np.uint8)
            pixels[:120] += 70
            writer.write(pixels)
    finally:
        writer.release()
    return path


@pytest.mark.parametrize("duration", [200.0, 9000.0, 0.0])
def test_real_webm_variable_rate_ignores_estimated_count(tmp_path, duration):
    path = clip(tmp_path)
    stream = io.BytesIO(path.read_bytes())
    times = [0, 211, 466, 799, 1020, 1540]
    changed = i = 0
    for kind, stop in _elements(stream, path.stat().st_size):
        if kind != 0x18538067:
            continue
        for key, limit in _elements(stream, stop):
            if key == 0x1549A966:
                for tag, bound in _elements(stream, limit):
                    if tag == 0x4489:
                        assert bound - stream.tell() == 8
                        stream.write(struct.pack(">d", duration))
                        changed += 1
            if key == 0x1F43B675:
                for tag, bound in _elements(stream, limit):
                    if tag == 0xA3:
                        assert stream.read(1) == b"\x81"
                        stream.write(times[i].to_bytes(2, "big"))
                        i += 1
    assert (i, changed) == (6, 1)
    path.write_bytes(stream.getvalue())
    rows = []
    stats = sampling.sample_video(path, rows.extend, fps=5, offset_ms=1250)
    assert stats.frames_read == 6 and len(rows) == 6
    assert [r.timestamp_ms for r in rows] == pytest.approx(times)
    assert [r.timeline_ms for r in rows] == pytest.approx([1250 + t for t in times])


@pytest.mark.parametrize("suffix", ["mp4", "webm"])
def test_cut_file_even_when_payload_is_preserved(tmp_path, suffix):
    path = clip(tmp_path, suffix)
    assert container_frames(path) == 6
    path.write_bytes(path.read_bytes()[:-5])
    with pytest.raises(sampling.SamplingError, match="video_incomplete"):
        container_frames(path)
    with pytest.raises(sampling.SamplingError):
        sampling.sample_video(path, lambda _: None)


def test_missing_decoded_frame_rejected_even_with_bad_metadata(tmp_path, monkeypatch):
    path = clip(tmp_path)
    original = cv2.VideoCapture

    class ShortCapture:
        def __init__(self):
            self.inner = original()
            self.n = 0

        def __getattr__(self, attr):
            return getattr(self.inner, attr)

        def get(self, attr):
            return 5 if attr == cv2.CAP_PROP_FRAME_COUNT else self.inner.get(attr)

        def grab(self):
            self.n += 1
            return self.n <= 5 and self.inner.grab()

    monkeypatch.setattr(cv2, "VideoCapture", ShortCapture)
    with pytest.raises(sampling.SamplingError, match="video_incomplete"):
        sampling.sample_video(path, lambda _: None)


def test_session_owns_detectors_but_drops_all_recording_state(tmp_path, monkeypatch, capsys):
    path = clip(tmp_path, "mp4")
    events, refs = [], []

    @contextmanager
    def detector(model_path, **kwargs):
        events.append("open")

        def estimate(frame, **state):
            refs.extend(weakref.ref(obj) for obj in state.values())
            refs.append(weakref.ref(frame.bgr))
            if "tracker" in state:
                return dict(pose_status="no_pose", upper_body=None)
            return dict(face_status="no_face", head_pose=None, gaze_proxy=None, facial_movement=None)

        try:
            yield estimate
        finally:
            events.append("close")

    monkeypatch.setattr(face, "face_estimator", detector)
    monkeypatch.setattr(pose, "pose_estimator", detector)
    monkeypatch.setattr(sys, "argv", ["video", str(path), "--face-model", str(path), "--pose-model", str(path)])
    normal = cli.sample_video

    def fail(source, consume, **kwargs):
        normal(source, consume, **kwargs)
        raise sampling.SamplingError("video_decode_failed")

    with cli.ModelSession() as session:
        for broken in (False, True, False):
            monkeypatch.setattr(cli, "sample_video", fail if broken else normal)
            assert cli.main(session) == int(broken)
            result = capsys.readouterr()
            assert ("summary" in result.out) != broken
            if broken:
                assert json.loads(result.err)["error"] == "video_decode_failed"
            assert refs and all(ref() is None for ref in refs)
            assert events == ["open", "open"]
    assert events == ["open", "open", "close", "close"]


def test_reuse_requires_open_serial_session_and_fixed_model(tmp_path):
    path = tmp_path / "model"
    path.touch()
    with cli.ModelSession() as session:
        with session.job():
            with pytest.raises(RuntimeError, match="model_session_unavailable"):
                with session.job():
                    pytest.fail()
            session.get("face", path, lambda p: p.open("rb"))
            other = tmp_path / "other"
            other.touch()
            with pytest.raises(sampling.SamplingError, match="model_changed"):
                session.get("face", other, lambda p: p.open("rb"))
    with pytest.raises(RuntimeError, match="model_session_unavailable"):
        with session.job():
            pytest.fail()

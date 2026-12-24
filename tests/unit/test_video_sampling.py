import json
import sys
import weakref
from unittest.mock import Mock

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2", reason="برای اجرای تست های ویدیو requirements-video.txt را نصب کنید")
from app.video_analytics import container_frames, sampling  # noqa: E402
from app.video_analytics.__main__ import main  # noqa: E402


@pytest.mark.parametrize("suffix,codec", [("mp4", "mp4v"), ("webm", "VP80")])
@pytest.mark.parametrize("fps", [2, 3, 5])
def test_recording_formats_and_timeline(tmp_path, suffix, codec, fps):
    source = tmp_path / f"synthetic.{suffix}"
    writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*codec), 25, (96, 64))
    try:
        assert writer.isOpened()
        for index in range(75):
            writer.write(np.full((64, 96, 3), 3 * index, np.uint8))
    finally:
        writer.release()

    times = []
    sizes = []
    previous_images = []

    def consume(batch):
        assert all(ref() is None for ref in previous_images)
        previous_images[:] = [weakref.ref(item.bgr) for item in batch]
        sizes.append(len(batch))
        for item in batch:
            assert item.bgr.shape == (64, 96, 3)
            assert abs(float(item.bgr.mean()) - 3 * item.frame_index) < 10
            assert item.timestamp_ms == pytest.approx(item.frame_index * 40)
            assert item.timeline_ms == pytest.approx(1250 + item.timestamp_ms)
            times.append(item.timestamp_ms)

    result = sampling.sample_video(source, consume, fps=fps, offset_ms=1250)
    assert result.frames_read == 75
    assert result.frames_sampled == len(times) == 3 * fps
    assert all(0 <= timestamp - index * 1000 / fps < 40 for index, timestamp in enumerate(times))
    assert result.batches == len(sizes)
    assert max(sizes) == 4
    assert result.peak_batch_bytes == 4 * 64 * 96 * 3
    assert all(ref() is None for ref in previous_images)


@pytest.fixture
def capture(tmp_path, monkeypatch):
    source = tmp_path / "synthetic.mp4"
    source.touch()
    stream = Mock()
    stream.open.return_value = True
    stream.retrieve.side_effect = lambda: (True, np.zeros((2, 4, 3), np.uint8))
    monkeypatch.setattr(cv2, "VideoCapture", lambda: stream)

    def configure(timestamps, expected=None):
        clock = dict(time_base_num=1, time_base_den=1000, file_start_us=0, stream_start_pts=0)
        monkeypatch.setattr(sampling, "presentation_index", lambda *_: (clock, timestamps))
        stream.grab.side_effect = [True] * len(timestamps) + [False]
        stream.get.side_effect = [4, 2, *timestamps]
        monkeypatch.setattr(
            container_frames, "container_frames", lambda _: len(timestamps) if expected is None else expected
        )
        return source, stream

    return configure


@pytest.mark.parametrize("width,height", [(1922, 1080), (1080, 1922), (1600, 1200)])
def test_oversize_rejected_before_decode(capture, width, height):
    source, stream = capture([0])
    stream.get.side_effect = [width, height]
    with pytest.raises(sampling.SamplingError, match="unsupported_video_dimensions"):
        sampling.sample_video(source, lambda _: pytest.fail("unexpected analysis"))
    stream.grab.assert_not_called()
    stream.release.assert_called_once()


@pytest.mark.parametrize("width,height", [(1920, 1080), (1080, 1920)])
def test_maximum_frame_uses_single_frame_batches(capture, width, height):
    source, stream = capture([0, 500])
    stream.get.side_effect = [width, height, 0, 500]
    stream.retrieve.side_effect = lambda: (True, np.zeros((height, width, 3), np.uint8))
    sizes = []
    result = sampling.sample_video(source, lambda frames: sizes.append(len(frames)))
    assert sizes == [1, 1] and result.peak_batch_bytes == width * height * 3


def test_variable_rate_skips_empty_slots_and_limits_bytes(capture, monkeypatch):
    source, stream = capture([0, 40, 390, 400, 450, 2040, 2050, 3450])
    monkeypatch.setattr(sampling, "MAX_BATCH_BYTES", 48)
    batches = []
    stats = sampling.sample_video(source, batches.append, fps=2.5, batch_size=32)
    assert [[sample.timestamp_ms for sample in batch] for batch in batches] == [[0, 400], [2040, 3450]]
    assert all(sample.timeline_ms is None for batch in batches for sample in batch)
    assert stream.retrieve.call_count == 4
    assert stats == sampling.SamplingStats(8, 4, 2, 48)
    stream.release.assert_called_once()


@pytest.mark.parametrize(
    "expected,code",
    [
        (4, "video_incomplete"),
        (0, "video_end_unverified"),
        (float("nan"), "video_end_unverified"),
        (1, "video_end_unverified"),
    ],
)
def test_early_or_unverifiable_end_is_not_success(capture, expected, code):
    source, stream = capture([0, 500], expected=expected)
    batches = []
    with pytest.raises(sampling.SamplingError, match=code):
        sampling.sample_video(source, batches.append, batch_size=1)
    assert [b[0].timestamp_ms for b in batches] == [0, 500]
    stream.release.assert_called_once()


@pytest.mark.parametrize("operation", ["grab", "retrieve"])
def test_decoder_exception_has_explicit_code(capture, operation):
    source, stream = capture([0])
    getattr(stream, operation).side_effect = cv2.error("decoder")
    with pytest.raises(sampling.SamplingError, match="video_decode_failed"):
        sampling.sample_video(source, Mock())
    stream.release.assert_called_once()


def test_partial_stream_does_not_emit_success_summary(capture, monkeypatch, capsys):
    source, stream = capture([0, 500], expected=8)
    monkeypatch.setattr(sys, "argv", ["video", str(source), "--batch-size", "1"])
    assert main() == 1
    output = capsys.readouterr()
    assert json.loads(output.err) == {"error": "video_incomplete"}
    assert [json.loads(line)["samples"][0]["timestamp_ms"] for line in output.out.splitlines()] == [0, 500]
    stream.release.assert_called_once()


def test_truncated_mp4_fails_instead_of_reporting_success(tmp_path):
    source = tmp_path / "short.mp4"
    writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*"mp4v"), 10, (96, 64))
    try:
        assert writer.isOpened()
        rng = np.random.default_rng(42)
        for _ in range(20):
            writer.write(rng.integers(0, 256, (64, 96, 3), dtype=np.uint8))
    finally:
        writer.release()
    # جدول تعداد فریم ها باقی می ماند ولی قسمت دوم داده تصویری خراب است.
    data = source.read_bytes()
    start = data.index(b"mdat") + 4
    end = data.index(b"moov") - 4
    assert end > start
    middle = (start + end) // 2
    source.write_bytes(data[:middle] + bytes(end - middle) + data[end:])
    with pytest.raises(sampling.SamplingError, match="video_incomplete|video_decode_failed"):
        sampling.sample_video(source, Mock())


@pytest.mark.parametrize(
    "options",
    [
        {"fps": 1.99},
        {"fps": 5.01},
        {"fps": float("nan")},
        {"batch_size": 0},
        {"batch_size": 33},
        {"batch_size": 1.5},
        {"offset_ms": -1},
        {"offset_ms": float("inf")},
    ],
)
def test_invalid_configuration_does_not_open_video(capture, options):
    source, stream = capture([0])
    with pytest.raises(ValueError):
        sampling.sample_video(source, Mock(), **options)
    stream.open.assert_not_called()


@pytest.mark.parametrize("timestamps", [[0, 0], [100, 50], [-1], [float("nan")], [float("inf")]])
def test_unusable_timestamps_are_not_invented(capture, timestamps):
    source, stream = capture(timestamps)
    with pytest.raises(sampling.SamplingError, match="invalid_video_timestamps"):
        sampling.sample_video(source, Mock())
    stream.release.assert_called_once()


@pytest.mark.parametrize("failure", ["open", "empty", "dimensions", "decode", "consumer"])
def test_release_on_failure(capture, failure):
    source, stream = capture([] if failure == "empty" else [0, 500])
    consume = Mock()
    if failure == "open":
        stream.open.return_value = False
    elif failure == "dimensions":
        stream.get.side_effect = [8192, 4320]
    elif failure == "decode":
        stream.retrieve.side_effect = [(False, None)]
    elif failure == "consumer":
        consume.side_effect = InterruptedError
    expected = InterruptedError if failure == "consumer" else sampling.SamplingError
    with pytest.raises(expected):
        sampling.sample_video(source, consume, batch_size=1)
    stream.release.assert_called_once()

"""نمونه گیری از ترک ویدیویی محلی و مجاز، بر اساس زمان نمایش هر فریم."""

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from app.media_pts import position, probe

MAX_BATCH_BYTES = 8 * 1024 * 1024


class SamplingError(RuntimeError):
    """خطای خواندن ویدیو با کد ثابت و بدون اطلاعات فایل."""


@dataclass(frozen=True, slots=True)
class Sample:
    frame_index: int
    timestamp_ms: float
    timeline_ms: float | None
    bgr: np.ndarray = field(repr=False, compare=False)
    shared_rgb: np.ndarray | None = field(default=None, repr=False, compare=False)
    presentation: dict | None = None

    def as_rgb(self):
        return self.shared_rgb if self.shared_rgb is not None else cv2.cvtColor(self.bgr, cv2.COLOR_BGR2RGB)


@dataclass(frozen=True, slots=True)
class SamplingStats:
    frames_read: int
    frames_sampled: int
    batches: int
    peak_batch_bytes: int


def presentation_index(source, expected):
    try:
        clock, ticks = probe(source)
    except (OSError, ValueError, OverflowError, ArithmeticError, KeyError) as exc:
        raise SamplingError("video_pts_unavailable") from exc
    if len(ticks) != expected:
        raise SamplingError("video_incomplete")
    # ترتیب بسته ها در حضور B-frame با ترتیب نمایش متفاوت است.
    ordered = np.frombuffer(ticks, dtype=np.int64)
    ordered.sort()
    if np.any(ordered[1:] <= ordered[:-1]):
        raise SamplingError("invalid_video_timestamps")
    return clock, ordered


def sample_video(
    source: Path,
    consume: Callable[[tuple[Sample, ...]], None],
    *,
    fps: float = 3,
    batch_size: int = 4,
    offset_ms: float | None = None,
) -> SamplingStats:
    """مصرف کننده هر دسته را همان لحظه پردازش کند و ارجاع به تصاویر را نگه ندارد.

    زمان محلی برحسب میلی ثانیه است. فقط با مبدأ تأییدشده، زمان مشترک جلسه هم محاسبه می شود.
    """
    if not math.isfinite(fps) or not 2 <= fps <= 5:
        raise ValueError("invalid_sampling_fps")
    if type(batch_size) is not int or not 1 <= batch_size <= 32:
        raise ValueError("invalid_batch_size")
    if offset_ms is not None and (not math.isfinite(offset_ms) or offset_ms < 0):
        raise ValueError("invalid_timeline_offset")
    if source.suffix.lower() not in {".mp4", ".webm"} or not source.is_file():
        raise SamplingError("invalid_video_source")

    capture = cv2.VideoCapture()
    batch: list[Sample] = []
    frames_read = sampled = batches = peak_bytes = batch_bytes = 0
    last_slot = -1
    previous_ms = -1.0
    try:
        if not capture.open(str(source.resolve()), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1]):
            raise SamplingError("video_open_failed")
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if min(width, height) <= 0 or min(width, height) > 1080 or max(width, height) > 1920:
            raise SamplingError("unsupported_video_dimensions")
        frame_bytes = width * height * 3
        limit = min(batch_size, MAX_BATCH_BYTES // frame_bytes)

        from .container_frames import container_frames

        # تعداد اعلامی OpenCV برای نرخ متغیر و فایل چندترکی تخمینی است.
        expected = container_frames(source)
        clock, ticks = presentation_index(source, expected)
        while True:
            try:
                if not capture.grab():
                    break
            except cv2.error as exc:
                raise SamplingError("video_decode_failed") from exc
            index = frames_read
            frames_read += 1
            decoded = capture.get(cv2.CAP_PROP_POS_MSEC)
            if not math.isfinite(decoded) or decoded < 0 or index >= len(ticks):
                raise SamplingError("invalid_video_timestamps")
            pts = int(ticks[index])
            unit = 1000 * clock["time_base_num"] / clock["time_base_den"]
            timestamp_ms = (pts - int(ticks[0])) * unit
            start = clock["stream_start_pts"]
            if start is None or abs(decoded - (pts - start) * unit) > 0.01 * unit:
                raise SamplingError("video_decode_failed")
            if not math.isfinite(timestamp_ms) or timestamp_ms < 0 or timestamp_ms <= previous_ms:
                raise SamplingError("invalid_video_timestamps")
            previous_ms = timestamp_ms

            # اولین فریم هر بازه را می گیریم. برای فاصله های خالی تصویر تکراری نمی سازیم.
            slot = math.floor(timestamp_ms * fps / 1000 + 1e-9)
            if slot == last_slot:
                continue
            last_slot = slot
            try:
                ok, image = capture.retrieve()
            except cv2.error as exc:
                raise SamplingError("video_decode_failed") from exc
            if not ok or image is None or image.shape != (height, width, 3) or image.nbytes != frame_bytes:
                raise SamplingError("video_decode_failed")
            timeline_ms = None if offset_ms is None else offset_ms + timestamp_ms
            media_ms, seek_ms = position(clock, pts)
            presentation = dict(clock, pts=pts, first_pts=int(ticks[0]), media_ms=media_ms, seek_ms=seek_ms)
            batch.append(Sample(index, timestamp_ms, timeline_ms, image, presentation=presentation))
            del image
            sampled += 1
            batch_bytes += frame_bytes
            peak_bytes = max(peak_bytes, batch_bytes)
            if len(batch) == limit:
                consume(tuple(batch))
                batch.clear()
                batch_bytes = 0
                batches += 1

        if not frames_read:
            if expected > 0:
                raise SamplingError("video_decode_failed")
            raise SamplingError("empty_video")
        # توقف خواندن به تنهایی پایان سالم فایل را ثابت نمی کند.
        if not math.isfinite(expected) or expected <= 0 or not float(expected).is_integer():
            raise SamplingError("video_end_unverified")
        if frames_read != expected:
            raise SamplingError("video_incomplete" if frames_read < expected else "video_end_unverified")
        if batch:
            consume(tuple(batch))
            batches += 1
        return SamplingStats(frames_read, sampled, batches, peak_bytes)
    finally:
        batch.clear()
        capture.release()

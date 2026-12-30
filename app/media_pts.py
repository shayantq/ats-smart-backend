"""زمان ارائه در فایل و زمان نسبی جستجوی FFmpeg، مستقل از ساعت جلسه."""

from __future__ import annotations

from array import array
from decimal import Decimal
import subprocess
from threading import Timer
from typing import TypedDict, Literal, overload


class Clock(TypedDict):
    time_base_num: int
    time_base_den: int
    file_start_us: int | None


class AudioClock(Clock):
    first_pts: int
    continuous: bool
    sample_rate: int
    sample_count: int


class VideoClock(Clock):
    stream_start_pts: int | None


def _rows(path, audio):
    # برای تصویر فقط بسته ها خوانده می شوند. صوت پس از حذف تاخیر کدک بررسی می شود.
    entries = "frame=pts,nb_samples" if audio else "packet=pts"
    command = [
        "ffprobe",
        "-v",
        "error",
        "-threads",
        "1",
        "-protocol_whitelist",
        "file,pipe",
        "-format_whitelist",
        "wav,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,ogg,mp3,flac,aac",
        "-select_streams",
        "a:0" if audio else "v:0",
        "-show_entries",
        entries + ":stream=time_base,sample_rate,start_pts:format=start_time",
        "-of",
        "compact=p=0:nk=0",
        str(path.resolve()),
    ]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL) as proc:
        timer = Timer(120, proc.kill)
        timer.start()
        try:
            if proc.stdout is None:
                raise ValueError("missing_pts_stream")
            for line in proc.stdout:
                if len(line) > 4096:
                    raise ValueError("invalid_pts")
                yield dict(v.split("=", 1) for v in line.decode("ascii").strip().split("|") if "=" in v)
            if proc.wait():
                raise ValueError("pts_probe_failed")
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


@overload
def probe(path, *, audio: Literal[True]) -> tuple[AudioClock, array[int]]: ...


@overload
def probe(path, *, audio: Literal[False] = False) -> tuple[VideoClock, array[int]]: ...


def probe(path, *, audio: bool = False) -> tuple[AudioClock | VideoClock, array[int]]:
    stamps = array("q")
    starts = array("q")
    samples = 0
    metadata = {}
    rows = _rows(path, audio)
    try:
        for row in rows:
            if "pts" in row:
                if len(stamps) >= 1000000:
                    raise ValueError("pts_limit")
                stamps.append(int(row["pts"]))
                if audio:
                    starts.append(samples)
                    samples += int(row["nb_samples"])
            else:
                metadata.update(row)
    finally:
        rows.close()
    num, den = map(int, metadata.get("time_base", "0/1").split("/"))
    if not stamps or min(num, den) <= 0:
        raise ValueError("missing_pts")
    origin = metadata.get("start_time", "N/A")
    clock = Clock(
        time_base_num=num, time_base_den=den, file_start_us=None if origin == "N/A" else int(Decimal(origin) * 1000000)
    )
    if audio:
        rate = int(metadata["sample_rate"])
        # زمان هر بلوک باید با تعداد نمونه های پیشین، تا خطای گرد کردن یک تیک، سازگار باشد.
        if rate <= 0:
            raise ValueError("invalid_sample_rate")
        continuous = all(
            (not i or t > stamps[i - 1]) and abs((t - stamps[0]) * num * rate - starts[i] * den) <= num * rate
            for i, t in enumerate(stamps)
        )
        return (
            AudioClock(**clock, first_pts=stamps[0], sample_rate=rate, sample_count=samples, continuous=continuous),
            stamps,
        )
    else:
        start = metadata.get("start_pts", "N/A")
        return VideoClock(**clock, stream_start_pts=None if start == "N/A" else int(start)), stamps


def position(clock, pts):
    # زمان ارائه اصلی با زمان نسبی جستجو در فایل یکی نیست.
    media_ms = pts * clock["time_base_num"] * 1000 / clock["time_base_den"]
    start = clock["file_start_us"]
    seek = None if start is None else media_ms - start / 1000
    return media_ms, None if seek is None or seek < -0.00051 else max(0, seek)

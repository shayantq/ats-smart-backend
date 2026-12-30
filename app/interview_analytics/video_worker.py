"""اجرای مستقل موتور ویدیو با ورودی محلی و خروجی محدود به اندازه گیری ها."""

import asyncio
import json
import math
import os
import sys
from contextlib import suppress

FPS = 2
MAX_SAMPLES = 7200 * FPS


def validate_batches(batches, remaining):
    count = 0
    last = -1
    for batch in batches[:-1]:
        if set(batch) != {"samples"} or not isinstance(batch["samples"], list):
            raise ValueError("invalid_video_batch")
        for sample in batch["samples"]:
            stamp = sample["timestamp_ms"]
            quality = sample["visual_quality"]
            if (
                type(stamp) not in (int, float)
                or not math.isfinite(stamp)
                or not last < stamp <= 7200000
                or sample.get("timeline_ms") is not None
                or quality["status"] not in {"available", "insufficient_visual_data"}
                or not isinstance(quality["modules"], dict)
            ):
                raise ValueError("invalid_video_measurement")
            count += 1
            last = stamp
    if not batches or set(batches[-1]) != {"summary"}:
        raise ValueError("video_incomplete")
    summary = batches[-1]["summary"]
    if not 0 < count <= remaining or count != summary["frames_sampled"] or not summary.get("visual_quality"):
        raise ValueError("video_incomplete")
    return count, round(last + 1000 / FPS)


async def analyze(path, remaining):
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "LD_LIBRARY_PATH") if k in os.environ}
    env.update(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", OPENCV_FFMPEG_THREADS="1")
    child = await asyncio.create_subprocess_exec(
        os.getenv("INTERVIEW_VIDEO_PYTHON", sys.executable),
        "-m",
        "app.video_analytics",
        str(path),
        "--fps",
        str(FPS),
        "--batch-size",
        "2",
        "--face-model",
        os.getenv("INTERVIEW_FACE_MODEL", "/models/face_landmarker.task"),
        "--pose-model",
        os.getenv("INTERVIEW_POSE_MODEL", "/models/pose_landmarker_lite.task"),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=env,
    )
    batches = []
    received = 0
    try:
        if child.stdout is None:
            raise RuntimeError("missing_video_stream")
        async for line in child.stdout:
            batch = json.loads(line)
            received += len(batch.get("samples", []))
            if received > remaining or len(batches) > remaining:
                raise ValueError("video_output_limit")
            batches.append(batch)
        if await child.wait():
            raise RuntimeError("video_failed")
        return batches
    finally:
        if child.returncode is None:
            with suppress(ProcessLookupError):
                child.kill()
            await child.communicate()

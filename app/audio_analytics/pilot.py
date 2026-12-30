"""اجرای آزمایشی یک مصاحبهٔ مشخص، بدون آغاز مصرف عمومی صف صوت."""

import argparse
import asyncio
from contextlib import suppress
import hashlib
import json
import logging
from pathlib import Path
import secrets
import shutil
import tempfile
import time
from uuid import UUID, uuid4

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from .authorization import authorized
from .results import Result
from .settings import AudioSettings
from .storage import ObjectStore, Rejected, object_key
from . import worker

LOGGER = logging.getLogger(__name__)


async def new_recording(client, interview_id: UUID, after_ms: int):
    if after_ms <= 0:
        raise Rejected("invalid_pilot_boundary")
    events = await client.xrevrange(worker.STREAM, min=f"{after_ms + 1}-0", max="+", count=256)
    if len(events) == 256:
        raise Rejected("pilot_event_search_limit")
    matches = [
        (message_id, event)
        for message_id, event in events
        if event.get("event_type") == "INTERVIEW_RECORDING_READY" and event.get("interview_id") == str(interview_id)
    ]
    if len(matches) > 1:
        raise Rejected("ambiguous_pilot_recording")
    return matches[0] if matches else None


def metrics(result: Result) -> dict:
    windows = [window for track in result.tracks for window in track.windows]
    return {
        "duration_sec": sum(track.duration_sec for track in result.tracks),
        "word_count": sum(track.speech.word_count for track in result.tracks),
        "track_count": len(result.tracks),
        "quality_windows": len(windows),
        "accepted_windows": sum(window.quality == "ok" for window in windows),
        "low_audio_quality_windows": sum(window.quality == "low_audio_quality" for window in windows),
        "recording_wpm": [track.speech.recording_wpm for track in result.tracks],
        "good_quality_wpm": [track.speech.wpm_good_quality_windows for track in result.tracks],
        "coverage_fraction": [track.speech.coverage_fraction for track in result.tracks],
        "long_pause_count": sum(len(track.speech.long_pauses) for track in result.tracks),
        "transcription_mode": result.transcription_mode,
        "invalid_word_timestamp_count": sum(track.invalid_word_timestamp_count for track in result.tracks),
        "initial_invalid_word_timestamp_counts": [
            track.initial_invalid_word_timestamp_count for track in result.tracks
        ],
        "recovered_noise_reference_windows": sum(
            window.snr_method == "nonzero_nonspeech_power_estimate" for window in windows
        ),
        "turn_taking_status": result.turn_taking.status,
        "turn_taking_latency": result.turn_taking_latency.model_dump() if result.turn_taking_latency else None,
        "timings": result.timings,
    }


async def preflight(client, engine, store, settings: AudioSettings, smoke_file: Path | None) -> dict:
    LOGGER.info("pilot_preflight stage=model")
    model_hash = await asyncio.to_thread(worker.model_fingerprint, Path(settings.AUDIO_MODEL_PATH))
    await asyncio.to_thread(worker.runtime_identity)
    LOGGER.info("pilot_preflight stage=database")
    async with engine.connect() as connection:
        await asyncio.wait_for(connection.execute(text("SELECT 1")), timeout=5)
    LOGGER.info("pilot_preflight stage=redis")
    await client.ping()
    LOGGER.info("pilot_preflight stage=storage")
    await worker.storage_io(store.check_private)
    # مسیر آزمایش متعلق به هیچ مصاحبهٔ واقعی نیست.
    key = f"interviews/{uuid4().hex}/{uuid4().hex}/audio-pilot/analytics/{uuid4().hex}.json"
    content = b'{"audio_pilot_canary":true}'
    with tempfile.TemporaryDirectory(prefix="ats-audio-canary-") as temporary:
        destination = Path(temporary) / "canary.json"
        try:
            await worker.storage_io(store.write_result, key, content)
            digest = await worker.storage_io(store.download, key, destination, len(content), len(content))
            if digest != hashlib.sha256(content).hexdigest():
                raise Rejected("canary_content_mismatch")
        finally:
            await worker.storage_io(store.delete_result, key)
    report = {
        "status": "ready",
        "model_sha256": model_hash,
        "storage_roundtrip": True,
        "threads": settings.AUDIO_THREADS,
    }
    if smoke_file is not None:
        LOGGER.info("pilot_preflight stage=synthetic_smoke")
        report["synthetic_smoke"] = await smoke(settings, smoke_file)
    seconds, microseconds = await client.time()
    report["after_ms"] = seconds * 1000 + microseconds // 1000
    return report


async def smoke(settings: AudioSettings, source: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="ats-audio-smoke-") as temporary:
        # موتور فایل WAV واسط را کنار ورودی می‌نویسد؛ فایل fixture فقط‌خواندنی است.
        local_source = Path(temporary) / "synthetic.wav"
        shutil.copyfile(source, local_source)
        spec = {
            "manifest": {
                "version": 1,
                "tenant_id": str(uuid4()),
                "interview_id": str(uuid4()),
                "consent_version": "interview-recording-ai-v1",
                "consent_accepted_at": "2026-01-01T00:00:00+00:00",
                "tracks": [{"kind": "audio", "key": "synthetic.wav", "bytes": local_source.stat().st_size}],
            },
            "files": {"synthetic.wav": str(local_source)},
            "model_path": settings.AUDIO_MODEL_PATH,
            "threads": settings.AUDIO_THREADS,
            "denoise": settings.AUDIO_DENOISE,
            "min_snr_db": settings.AUDIO_MIN_SNR_DB,
            "asr_mode": settings.AUDIO_ASR_MODE,
            "batch_size": settings.AUDIO_BATCH_SIZE,
        }

        async def synthetic_consent():
            return None

        started = time.monotonic()
        result = await worker.engine_process(spec, Path(temporary), 120, asyncio.Event(), synthetic_consent)
        return {"total_sec": time.monotonic() - started, **metrics(Result.model_validate(result))}


async def run_selected(client, engine, store, settings: AudioSettings, interview_id: UUID, after_ms: int) -> dict:
    item = await new_recording(client, interview_id, after_ms)
    if item is None:
        return {"status": "recording_pending"}
    message_id, event = item
    token = secrets.token_hex(16)
    if not await client.set(worker.LEASE, token, nx=True, px=worker.LEASE_MS):
        raise Rejected("audio_worker_busy")
    lost = asyncio.Event()
    heartbeat = asyncio.create_task(worker.renew(client, token, lost))
    try:
        model_hash = await asyncio.to_thread(worker.model_fingerprint, Path(settings.AUDIO_MODEL_PATH))
        started = time.monotonic()
        async with asyncio.timeout(settings.AUDIO_JOB_TIMEOUT_SEC):
            reference = await worker.process(
                client, engine, store, settings, message_id, event, token, lost, model_hash, acknowledge=False
            )
        elapsed = time.monotonic() - started
        async with authorized(engine, event) as row:
            tenant_id = UUID(event["tenant_id"])
            prefix = f"interviews/{tenant_id.hex}/{interview_id.hex}/{row['room_id']}/analytics/"
            if not isinstance(reference, str):
                raise ValueError("missing_audio_result")
            key = object_key(reference, settings.INTERVIEW_RECORDING_S3_BUCKET, prefix)
        with tempfile.TemporaryDirectory(prefix="ats-audio-pilot-result-") as temporary:
            destination = Path(temporary) / "result.json"
            await worker.storage_io(store.download, key, destination, 16 * 1024 * 1024)
            result = Result.model_validate_json(destination.read_bytes())
        async with authorized(engine, event):
            if result.tenant_id != tenant_id or result.interview_id != interview_id:
                raise Rejected("pilot_result_identity_mismatch")
            return {"status": "completed", "total_sec": elapsed, **metrics(result)}
    finally:
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat
        with suppress(Exception):
            await client.eval(worker.RELEASE, 1, worker.LEASE, token)


async def execute(args):
    # فعال‌سازی فقط در پردازش صریح این فرمان انجام می‌شود.
    settings = AudioSettings(AUDIO_ANALYTICS_ENABLED=True)
    if settings.AUDIO_THREADS != 1:
        raise Rejected("pilot_requires_single_thread")
    client = redis.from_url(settings.REDIS_URL, decode_responses=True, socket_timeout=5, socket_connect_timeout=3)
    engine = create_async_engine(settings.DATABASE_URL, pool_size=1, max_overflow=0, pool_pre_ping=True)
    try:
        store = ObjectStore(settings)
        if args.action == "preflight":
            return await preflight(client, engine, store, settings, args.smoke_file)
        return await run_selected(client, engine, store, settings, args.interview_id, args.after_ms)
    finally:
        await client.aclose()
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="آزمایش محدود تحلیل صوت")
    actions = parser.add_subparsers(dest="action", required=True)
    checks = actions.add_parser("preflight")
    checks.add_argument("--smoke-file", type=Path)
    run = actions.add_parser("run")
    run.add_argument("--interview-id", type=UUID, required=True)
    run.add_argument("--after-ms", type=int, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        report = asyncio.run(execute(args))
    except Exception as error:
        LOGGER.error("audio_pilot_failed class=%s", type(error).__name__)
        raise SystemExit(1) from None
    print(json.dumps(report, allow_nan=False))
    if report["status"] == "recording_pending":
        raise SystemExit(3)


if __name__ == "__main__":
    main()

"""Default-off, single-job Redis Streams consumer for descriptive audio analytics."""

import asyncio
import inspect
from contextlib import suppress
from functools import lru_cache
import hashlib
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from pydantic import ValidationError
import redis.asyncio as redis
from redis.exceptions import ResponseError
from sqlalchemy.ext.asyncio import create_async_engine

from .authorization import RecordingCommitPending, authorized, validate_manifest
from .contracts import VERSION, Manifest
from .references import PublishedObservation, recording_digest, result_index_key
from .results import Result
from .settings import AudioSettings
from .storage import ObjectStore, Rejected, object_key

STREAM = "interview-recordings"
GROUP = "audio-descriptive"
LEASE = "audio-analytics:single-job"
LEASE_MS = 30000
LOGGER = logging.getLogger(__name__)
RENEW = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
return redis.call('PEXPIRE', KEYS[1], ARGV[2])
"""
RELEASE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
return redis.call('DEL', KEYS[1])
"""
COMPLETE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return -1 end
local previous = redis.call('GET', KEYS[2])
if previous and previous ~= ARGV[6] then return -2 end
if not previous then
 redis.call('XADD', KEYS[3], '*', 'event_type', 'AUDIO_ANALYTICS_READY',
  'tenant_id', ARGV[4], 'interview_id', ARGV[5], 'result_ref', ARGV[6],
  'algorithm_version', ARGV[7], 'job_id', ARGV[8], 'recording_digest', ARGV[11] or '')
 redis.call('SET', KEYS[2], ARGV[6])
 if KEYS[5] and ARGV[10] then redis.call('SET', KEYS[5], ARGV[10]) end
elseif KEYS[5] and ARGV[10] then
 redis.call('SET', KEYS[5], ARGV[10], 'NX')
end
if ARGV[9] ~= 'publish_only' then
 redis.call('XACK', KEYS[4], ARGV[2], ARGV[3])
end
return 1
"""
FAIL = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return -1 end
redis.call('XADD', KEYS[2], '*', 'event_type', 'AUDIO_ANALYTICS_FAILED',
 'source_id', ARGV[3], 'code', ARGV[4])
redis.call('XACK', KEYS[3], ARGV[2], ARGV[3])
return 1
"""


def model_fingerprint(path: Path) -> str:
    required = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
    if not path.is_dir() or not all((path / name).is_file() for name in required):
        raise Rejected("model_unavailable")
    digest = hashlib.sha256()
    files = sorted(p for p in path.rglob("*") if p.is_file() and ".cache" not in p.parts)
    if any(p.is_symlink() for p in files):
        raise Rejected("model_symlink_not_supported")
    for file in files:
        digest.update(file.relative_to(path).as_posix().encode())
        digest.update(b"\0")
        with file.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                digest.update(block)
        digest.update(b"\0")
    return digest.hexdigest()


def job_identity(manifest_hash: str, hashes: dict, model_hash: str, options: dict) -> str:
    content = json.dumps(
        {
            "builder": VERSION,
            "presentation_clock": 1,
            "manifest": manifest_hash,
            "audio": hashes,
            "model": model_hash,
            "options": options,
            "runtime_sha256": runtime_identity(),
        },
        sort_keys=True,
        allow_nan=False,
    )
    return hashlib.sha256(content.encode()).hexdigest()


@lru_cache(maxsize=1)
def runtime_identity() -> str:
    versions = {
        name: importlib.metadata.version(name)
        for name in (
            "faster-whisper",
            "ctranslate2",
            "librosa",
            "praat-parselmouth",
            "numpy",
            "scipy",
            "numba",
            "onnxruntime",
            "av",
            "tokenizers",
        )
    }
    binary = subprocess.run(
        ["ffmpeg", "-version"],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=5,
    )
    return hashlib.sha256(json.dumps(versions, sort_keys=True).encode() + binary.stdout).hexdigest()


async def renew(client, token: str, lost: asyncio.Event, lease=LEASE):
    try:
        while True:
            await asyncio.sleep(5)
            if not await client.eval(RENEW, 1, lease, token, LEASE_MS):
                lost.set()
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        lost.set()


async def storage_io(function, *args):
    """Keep cleanup behind in-flight file I/O when cancellation occurs."""
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with suppress(Exception):
            await task
        raise


def host_memory_allows(minimum_mib: int) -> bool:
    if not minimum_mib:
        return True
    try:
        with Path("/proc/meminfo").open(encoding="ascii") as meminfo:
            for line in meminfo:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) >= minimum_mib * 1024
    except (OSError, ValueError, IndexError):
        return False
    return False


async def await_recording_commit(engine, event):
    for attempt in range(8):
        try:
            async with authorized(engine, event) as row:
                return row
        except RecordingCommitPending:
            if attempt == 7:
                raise
            await asyncio.sleep(0.25)


async def engine_process(
    spec: dict,
    directory: Path,
    timeout: int,
    lost: asyncio.Event,
    check_consent,
    audit_sink: list | None = None,
    speech_sink: list | None = None,
):
    spec_path = directory / "spec.json"
    spec_path.write_text(json.dumps(spec, allow_nan=False), encoding="utf-8")
    inherited = {
        key: value
        for key, value in os.environ.items()
        if key.upper()
        in {
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "HOME",
            "USERPROFILE",
            "VIRTUAL_ENV",
            "LANG",
            "LC_ALL",
            "LOCALAPPDATA",
            "NUMBA_CACHE_DIR",
            "PYTHONDONTWRITEBYTECODE",
        }
    }
    env = dict(
        inherited,
        OMP_NUM_THREADS=str(spec["threads"]),
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        NUMBA_NUM_THREADS="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.audio_analytics.engine",
        str(spec_path),
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=os.name != "nt",
    )
    started = time.monotonic()
    try:
        while proc.returncode is None:
            if lost.is_set():
                raise Rejected("worker_lease_lost")
            if time.monotonic() - started > timeout:
                raise TimeoutError("audio_job_timeout")
            await check_consent()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except asyncio.TimeoutError:
                pass
        if proc.returncode != 0:
            raise RuntimeError("audio_engine_failed")
        result_path = directory / "result.json"
        if not result_path.is_file() or result_path.stat().st_size > 16 * 1024 * 1024:
            raise Rejected("invalid_result")
        result = Result.model_validate_json(result_path.read_bytes()).model_dump(mode="json")
        if audit_sink is not None:
            audit_path = directory / "evaluation-audit.json"
            if not audit_path.is_file() or audit_path.stat().st_size > 32 * 1024 * 1024:
                raise Rejected("invalid_evaluation_audit")
            audit_sink.extend(json.loads(audit_path.read_bytes()))
        if speech_sink is not None:
            speech_path = directory / "speech-audit.json"
            if not speech_path.is_file() or speech_path.stat().st_size > 8 * 1024 * 1024:
                raise Rejected("invalid_speech_audit")
            speech_sink.extend(json.loads(speech_path.read_bytes()))
        return result
    finally:
        if proc.returncode is None:
            if os.name == "nt":
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/PID",
                    str(proc.pid),
                    "/T",
                    "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await killer.wait()
                if proc.returncode is None:
                    with suppress(ProcessLookupError):
                        proc.kill()
            else:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()


async def process(client, engine, store, settings, message_id, event, token, lost, model_hash, *, acknowledge=True):
    started = time.perf_counter()
    if event.get("event_type") != "INTERVIEW_RECORDING_READY":
        raise Rejected("unsupported_event")
    row = await await_recording_commit(engine, event)
    if row is None:
        raise Rejected("missing_recording")
    LOGGER.info("audio_job_started")
    bucket = settings.INTERVIEW_RECORDING_S3_BUCKET
    # The database reference, rather than a message-supplied arbitrary URL, owns the input.
    prefix = (
        f"interviews/{event['tenant_id'].replace('-', '')}/{event['interview_id'].replace('-', '')}/{row['room_id']}/"
    )
    manifest_key = object_key(row["recording_url"], bucket, prefix)
    with tempfile.TemporaryDirectory(prefix="ats-audio-") as directory_name:
        directory = Path(directory_name)
        await storage_io(store.check_private)
        download_started = time.perf_counter()
        manifest_path = directory / "manifest.json"
        manifest_hash = await storage_io(store.download, manifest_key, manifest_path, 2 * 1024 * 1024)
        manifest = Manifest.model_validate_json(manifest_path.read_bytes())
        prefix = validate_manifest(event, row, manifest, bucket)
        if not any(t.kind == "audio" for t in manifest.tracks):
            # گزارش تصویری مصرف‌کنندهٔ مستقلی دارد. نتیجهٔ صوتی ساختگی تولید نمی‌کنیم.
            if acknowledge:
                await client.eval(
                    "if redis.call('GET',KEYS[1]) == ARGV[1] then "
                    "return redis.call('XACK',KEYS[2],ARGV[2],ARGV[3]) end return 0",
                    2,
                    LEASE,
                    STREAM,
                    token,
                    GROUP,
                    message_id,
                )
            return None
        files, hashes = {}, {}
        for index, track in enumerate(manifest.tracks):
            if track.kind != "audio":
                continue
            async with authorized(engine, event) as current:
                validate_manifest(event, current, manifest, bucket)
            local = directory / f"source-{index}.media"
            hashes[track.key] = await storage_io(store.download, track.key, local, 256 * 1024 * 1024, track.bytes)
            if manifest.synchronization:
                segment = manifest.synchronization.segments[index]
                bound = current["media_state"]["tracks"][segment.track_id]
                if bound.get("composite_id") and hashes[track.key] != bound.get("sha256"):
                    raise Rejected("changed_composite_audio")
            files[track.key] = str(local)
        download_sec = time.perf_counter() - download_started
        options = {
            "threads": settings.AUDIO_THREADS,
            "denoise": settings.AUDIO_DENOISE,
            "min_snr_db": settings.AUDIO_MIN_SNR_DB,
            "asr_mode": settings.AUDIO_ASR_MODE,
            "batch_size": settings.AUDIO_BATCH_SIZE,
        }
        job_id = job_identity(manifest_hash, hashes, model_hash, options)
        result_key = prefix + f"analytics/{job_id}/{secrets.token_hex(8)}.json"
        reference = f"s3://{bucket}/{result_key}"
        dedupe = f"audio-analytics:complete:{job_id}"

        async def consent_check():
            if not host_memory_allows(settings.AUDIO_ABORT_HOST_AVAILABLE_MIB):
                raise RuntimeError("audio_host_memory_pressure")
            async with authorized(engine, event) as current:
                validate_manifest(event, current, manifest, bucket)

        published_reference = await client.get(dedupe)
        if not published_reference:
            spec = {
                "manifest": manifest.model_dump(mode="json"),
                "files": files,
                "model_path": str(Path(settings.AUDIO_MODEL_PATH).resolve()),
                **options,
            }
            result = await engine_process(spec, directory, settings.AUDIO_JOB_TIMEOUT_SEC, lost, consent_check)
            result["asr_model_sha256"] = model_hash
            result["runtime_sha256"] = runtime_identity()
            result["job_id"] = job_id
            result["timings"]["download_sec"] = download_sec
            for stage in (
                "model_load_sec",
                "decode_sec",
                "vad_sec",
                "transcription_sec",
                "features_sec",
                "engine_total_sec",
                "download_sec",
            ):
                if stage in result["timings"]:
                    LOGGER.info("audio_stage stage=%s duration_ms=%d", stage, int(result["timings"][stage] * 1000))
        else:
            result = None
            reference = published_reference
            LOGGER.info("audio_result_reused")
        if lost.is_set():
            raise Rejected("worker_lease_lost")
        if result is not None:
            async with authorized(engine, event) as current:
                validate_manifest(event, current, manifest, bucket)
                result["timings"]["worker_before_upload_sec"] = time.perf_counter() - started
                encoded = json.dumps(result, allow_nan=False, separators=(",", ":")).encode()
            upload_started = time.perf_counter()
            await storage_io(store.write_result, result_key, encoded)
            LOGGER.info(
                "audio_stage stage=upload_sec duration_ms=%d", int((time.perf_counter() - upload_started) * 1000)
            )
        # Object transfer never holds interview or user row locks.
        try:
            async with authorized(engine, event, lock=True) as current:
                validate_manifest(event, current, manifest, bucket)
                digest = recording_digest(current["recording_url"], current["consent_accepted_at"])
                pointer = PublishedObservation(
                    tenant_id=manifest.tenant_id,
                    interview_id=manifest.interview_id,
                    recording_digest=digest,
                    result_ref=reference,
                    job_id=job_id,
                    algorithm_version=VERSION,
                )
                success = await client.eval(
                    COMPLETE,
                    5,
                    LEASE,
                    dedupe,
                    "audio-analytics-results",
                    STREAM,
                    result_index_key(manifest.tenant_id, manifest.interview_id, digest),
                    token,
                    GROUP,
                    message_id,
                    event["tenant_id"],
                    event["interview_id"],
                    reference,
                    VERSION,
                    job_id,
                    "ack" if acknowledge else "publish_only",
                    pointer.model_dump_json(),
                    digest,
                )
                if success != 1:
                    raise Rejected("worker_lease_lost")
        except Rejected:
            if result is not None:
                await storage_io(store.delete_result, result_key)
            raise
        LOGGER.info("audio_completed total_ms=%d", int((time.perf_counter() - started) * 1000))
        return reference


async def run(settings: AudioSettings):
    if not settings.AUDIO_ANALYTICS_ENABLED:
        return
    if not shutil.which("ffmpeg"):
        raise Rejected("ffmpeg_unavailable")
    model_hash = await asyncio.to_thread(model_fingerprint, Path(settings.AUDIO_MODEL_PATH))
    client = redis.from_url(settings.REDIS_URL, decode_responses=True, socket_timeout=5, socket_connect_timeout=3)
    engine = create_async_engine(settings.DATABASE_URL, pool_size=1, max_overflow=0, pool_pre_ping=True)
    consumer = secrets.token_hex(12)
    try:
        try:
            # راه‌اندازی اول از مرز فعلی آغاز می‌شود. گروه موجود موقع restart دست‌نخورده می‌ماند.
            await client.xgroup_create(STREAM, GROUP, id="$", mkstream=True)
        except ResponseError as error:
            if "BUSYGROUP" not in str(error):
                raise
        LOGGER.info("audio_worker_ready")
        while True:
            if not host_memory_allows(settings.AUDIO_MIN_HOST_AVAILABLE_MIB):
                await asyncio.sleep(5)
                continue
            token = secrets.token_hex(16)
            if not await client.set(LEASE, token, nx=True, px=LEASE_MS):
                await asyncio.sleep(1)
                continue
            lost = asyncio.Event()
            heartbeat = asyncio.create_task(renew(client, token, lost))
            try:
                claimed = await client.xautoclaim(STREAM, GROUP, consumer, 30000, count=1)
                messages = claimed[1]
                if not messages:
                    batch = await client.xreadgroup(GROUP, consumer, {STREAM: ">"}, count=1, block=1000)
                    messages = batch[0][1] if batch else []
                if not messages:
                    continue
                message_id, event = messages[0]
                attempts = await client.xpending_range(STREAM, GROUP, message_id, message_id, 1)
                count = attempts[0]["times_delivered"] if attempts else 1
                try:
                    async with asyncio.timeout(settings.AUDIO_JOB_TIMEOUT_SEC):
                        await process(
                            client, engine, ObjectStore(settings), settings, message_id, event, token, lost, model_hash
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    permanent = isinstance(error, (Rejected, ValidationError))
                    code = "recording_rejected" if permanent else "processing_failed"
                    if permanent or count >= settings.AUDIO_MAX_ATTEMPTS:
                        pending = client.eval(
                            FAIL, 3, LEASE, "audio-analytics-failed", STREAM, token, GROUP, message_id, code
                        )
                        if not inspect.isawaitable(pending):
                            raise TypeError("async_redis_required")
                        await pending
                    LOGGER.warning("audio_attempt_failed permanent=%d attempt=%d", permanent, count)
            finally:
                heartbeat.cancel()
                try:
                    await asyncio.gather(heartbeat, return_exceptions=True)
                finally:
                    with suppress(Exception):
                        pending = client.eval(RELEASE, 1, LEASE, token)
                        if not inspect.isawaitable(pending):
                            raise TypeError("async_redis_required")
                        await pending
    finally:
        await client.aclose()
        await engine.dispose()


def main():
    try:
        asyncio.run(run(AudioSettings()))
    except KeyboardInterrupt:
        pass
    except Exception:
        LOGGER.error("audio_worker_stopped")
        raise SystemExit(1) from None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    main()

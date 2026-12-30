"""مصرف مستقل رویداد ضبط و نهایی کردن گزارش پس از بررسی دوباره رضایت."""

import asyncio
import inspect
from contextlib import suppress
import logging
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from uuid import UUID

from redis.exceptions import ResponseError, RedisError

from app.audio_analytics.authorization import authorized, validate_manifest, RecordingCommitPending
from app.audio_analytics.contracts import Manifest
from app.audio_analytics.references import recording_digest
from app.audio_analytics.storage import ObjectStore, Rejected, object_key
from app.audio_analytics.worker import STREAM, LEASE_MS, RELEASE, renew, storage_io
from app.core.config import settings
from app.core.redis_client import get_redis_client
from app.core.tenancy import TenantContext, use_tenant_context
from app.interview_media.analysis import load_audio_result
from app.models import InterviewAnalytics
from . import notifications, playback, video_worker
from .fusion import FusionConfig
from .recording import fuse_recording
from .report import VERSION, build_report

GROUP = "interview-descriptive-v1"
LEASE = GROUP + ":single-job"
LOG = logging.getLogger(__name__)


async def mark(ids: tuple[UUID, UUID], digest, failure=None):
    async with notifications.AsyncSessionLocal.begin() as db:
        interview, report = await notifications.locked_report(db, *ids, digest)
        if report is None:
            report = InterviewAnalytics(tenant_id=ids[0], interview_id=ids[1], analysis_version=VERSION)
            db.add(report)
        elif report.status in {"completed", "failed"} or report.created_at < interview.consent_accepted_at:
            return False
        status = "failed" if failure else "processing"
        if report.status == status:
            return True
        report.status = status
        report.failure_code = failure
        await db.flush()
        await db.refresh(report, ["updated_at"])
        message = notifications.status_event(ids[0], report) if report.analysis_version == VERSION else None
    if message:
        await notifications.publish(ids[0], message)
    return True


async def current(event, manifest=None):
    async with authorized(notifications.AsyncSessionLocal, event) as row:
        if manifest:
            validate_manifest(event, row, manifest, settings.INTERVIEW_RECORDING_S3_BUCKET)
        return row


async def monitored_video(event, manifest, path, remaining):
    task = asyncio.create_task(video_worker.analyze(path, remaining))
    try:
        async with asyncio.timeout(1800):
            while not task.done():
                done, _ = await asyncio.wait([task], timeout=15)
                if not done:
                    await current(event, manifest)
            return task.result()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def videos(event, manifest, store, directory, final_attempt):
    outputs = {}
    hashes = {}
    remaining = video_worker.MAX_SAMPLES
    extent = 0
    incomplete = False
    for i, track in enumerate(manifest.tracks):
        if track.kind != "video" or track.role != "candidate":
            continue
        await current(event, manifest)
        suffix = ".mp4" if track.key.endswith(".mp4") else ".webm"
        path = directory / f"{i}{suffix}"
        try:
            digest = await storage_io(store.download, track.key, path, track.bytes, track.bytes)
            row = await current(event, manifest)
            if manifest.synchronization:
                segment = manifest.synchronization.segments[i]
                bound = row["media_state"]["tracks"][segment.track_id]
                if bound.get("composite_id") and digest != bound.get("sha256"):
                    raise Rejected("changed_composite_video")
            batches = await monitored_video(event, manifest, path, remaining)
            count, end = video_worker.validate_batches(batches, remaining)
            if manifest.synchronization and manifest.synchronization.origin_ns is not None:
                hashes[str(i)] = await storage_io(playback.blocks, path)
            outputs[i] = batches
            remaining -= count
            extent = max(extent, end)
        except Rejected:
            raise
        except Exception:
            if not final_attempt:
                raise
            incomplete = True
        finally:
            path.unlink(missing_ok=True)
    return outputs, extent, incomplete, hashes


def assemble(manifest, digest, audio, video, extent, incomplete):
    sync = manifest.synchronization
    if sync and sync.origin_ns is not None:
        duration = max(round((s.media.anchors[-1].shared_ns - sync.origin_ns) / 1000000) for s in sync.segments)
    else:
        # بدون ساعت مشترک فقط طول محور نمایشی را از بزرگ ترین بازه مشاهده شده می گیریم.
        duration = max([extent] + [round(t.duration_sec * 1000) for t in audio.tracks] if audio else [extent])
    fusion = fuse_recording(
        manifest=manifest,
        duration_ms=duration,
        audio=audio.model_dump(mode="json") if audio else None,
        video_by_index=video,
        config=FusionConfig(video_fps=video_worker.FPS),
    )
    modules = fusion["module_quality"]
    unaligned = modules["synchronization"]["status"] != "synchronized"
    if unaligned:
        modules["limitations"].append("duration_is_observation_span")
    if incomplete:
        modules["limitations"].append("video_processing_incomplete")
    if not audio:
        modules["limitations"].append("audio_result_missing")
    report = build_report(fusion, recording_ref=digest)
    if unaligned:
        report["summary"]["text"] = "ساعت مشترک تایید نشده است. بازه نمایش مدت قطعی ضبط نیست. برچسب همزمان تولید نشد."
    return report


async def process(client, store, event, ids: tuple[UUID, UUID], digest, wait_audio, final_attempt):
    row = await current(event)
    bucket = settings.INTERVIEW_RECORDING_S3_BUCKET
    prefix = f"interviews/{ids[0].hex}/{ids[1].hex}/{row['room_id']}/"
    key = object_key(row["recording_url"], bucket, prefix)
    expects_audio = any(t.get("kind") == "audio" for t in row["media_state"]["tracks"].values())
    try:
        audio = await load_audio_result(client, *ids, row) if expects_audio else None
    except RedisError:
        raise
    except Exception:
        if not final_attempt:
            raise
        audio = None
    if expects_audio and audio is None and wait_audio and not final_attempt:
        return False

    with TemporaryDirectory(prefix="ats-fusion-") as tmp:
        directory = Path(tmp)
        path = directory / "manifest.json"
        await storage_io(store.check_private)
        await storage_io(store.download, key, path, 2 * 1024 * 1024)
        manifest = Manifest.model_validate_json(path.read_bytes())
        validate_manifest(event, row, manifest, bucket)
        expected = {
            i: t.offset_sec for i, t in enumerate(manifest.tracks) if t.kind == "audio" and t.role == "candidate"
        }
        if audio and (
            len(audio.tracks) != len(expected)
            or {t.track_index: t.timeline_offset_sec for t in audio.tracks} != expected
        ):
            raise ValueError("invalid_audio_binding")
        video, extent, incomplete, hashes = await videos(event, manifest, store, directory, final_attempt)
    if not video and not audio:
        raise ValueError("no_measurements")
    verified = await current(event, manifest)
    report = await asyncio.to_thread(assemble, manifest, digest, audio, video, extent, incomplete)
    if hashes and report["summary"]["synchronization"] == "synchronized":
        report["module_quality"]["playback"] = playback.bind(verified["media_state"], digest, hashes)
    await notifications.finalize_report(
        *ids, dict(report), expected_digest=digest, expected_media=verified["media_state"]
    )
    return True


async def handle(client, store, message_id, event):
    if event.get("event_type") != "INTERVIEW_RECORDING_READY":
        return True
    try:
        ids = UUID(event["tenant_id"]), UUID(event["interview_id"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return True
    with use_tenant_context(TenantContext("tenant", tenant_id=ids[0])):
        try:
            row = await current(event)
        except RecordingCommitPending:
            return False
        except Rejected:
            return True
        digest = recording_digest(row["recording_url"], row["consent_accepted_at"])
        if not await mark(ids, digest):
            return True
        # انتظار برای صوت از شمارنده خطای پردازش جداست و با راه اندازی مجدد از بین نمی رود.
        retry_key = f"{GROUP}:errors:{ids[0]}:{ids[1]}:{digest}"
        errors = int(await client.get(retry_key) or 0)
        now = (await client.time())[0]
        wait_key = f"{GROUP}:start:{message_id}"
        await client.set(wait_key, now, nx=True, ex=86400)
        started = int(await client.get(wait_key) or now)
        try:
            return await process(client, store, event, ids, digest, now - started < 720, errors >= 2)
        except RedisError:
            raise
        except Exception:
            try:
                await current(event)
            except Rejected:
                return True
            if errors >= 2:
                await mark(ids, digest, "analytics_processing_failed")
                LOG.warning("analytics_processing_failed")
                return True
            await client.set(retry_key, errors + 1, ex=86400)
            LOG.warning("analytics_retry_pending")
            return False


async def consume(client, store, consumer, cursor="0-0"):
    claimed = await client.xautoclaim(STREAM, GROUP, consumer, 60000, start_id=cursor, count=1)
    messages = claimed[1]
    if not messages:
        batch = await client.xreadgroup(GROUP, consumer, {STREAM: ">"}, count=1, block=1000)
        messages = batch[0][1] if batch else []
    for mid, event in messages:
        if await handle(client, store, mid, event):
            await client.xack(STREAM, GROUP, mid)
    return claimed[0]


async def run():
    client = get_redis_client()
    store = ObjectStore(settings)
    consumer = secrets.token_hex(12)
    cursor = "0-0"
    while True:
        try:
            try:
                await client.xgroup_create(STREAM, GROUP, id="$", mkstream=True)
            except ResponseError as exc:
                if "BUSYGROUP" not in str(exc):
                    raise
            while True:
                token = secrets.token_hex(16)
                if not await client.set(LEASE, token, nx=True, px=LEASE_MS):
                    await asyncio.sleep(2)
                    continue
                lost = asyncio.Event()
                heartbeat = asyncio.create_task(renew(client, token, lost, LEASE))
                job = asyncio.create_task(consume(client, store, consumer, cursor))
                try:
                    done, _ = await asyncio.wait([heartbeat, job], return_when=asyncio.FIRST_COMPLETED)
                    if job in done:
                        cursor = await job
                finally:
                    job.cancel()
                    heartbeat.cancel()
                    await asyncio.gather(job, heartbeat, return_exceptions=True)
                    with suppress(RedisError):
                        pending = client.eval(RELEASE, 1, LEASE, token)
                        if not inspect.isawaitable(pending):
                            raise TypeError("async_redis_required")
                        await pending
        except Exception:
            LOG.warning("analytics_consumer_unavailable")
            await asyncio.sleep(5)


if __name__ == "__main__" and os.getenv("INTERVIEW_ANALYTICS_ENABLED") == "1":
    asyncio.run(run())

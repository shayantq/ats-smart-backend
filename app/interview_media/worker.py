"""هماهنگ‌کننده مستقل ضبط ترک کارجو و انتشار رویداد فایل‌های تأییدشده."""

import asyncio
import inspect
import logging

from livekit import api
from sqlalchemy import select

from app.audio_analytics.timing import recording_sync
from app.core.config import settings
from app.core.redis_client import get_redis_client
from app.core.tenancy import SYSTEM_CONTEXT, use_tenant_context
from app.db.session import AsyncSessionLocal
from app.interview_media import composite
from app.interview_media.provider import LiveKitProvider, video_configured
from app.interview_media.rooms import close_room, has_consent, participant_identity, state_copy, utc_now
from app.interview_media.storage import RecordingStorage
from app.models import Application, Candidate, Interview, User

logger = logging.getLogger(__name__)
_finalizer = asyncio.Semaphore(1)
ACTIVE = {api.EgressStatus.EGRESS_STARTING, api.EgressStatus.EGRESS_ACTIVE, api.EgressStatus.EGRESS_ENDING}
PUBLISH = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
redis.call('XADD', KEYS[2], '*', 'event_type', 'INTERVIEW_RECORDING_READY',
 'event_id', ARGV[1], 'tenant_id', ARGV[2], 'interview_id', ARGV[3], 'recording_url', ARGV[4])
redis.call('SET', KEYS[1], '1')
return 1
"""


def verified_tracks(tracks):
    return (
        bool(tracks)
        and (
            {track["kind"] for track in tracks.values()} == {"audio", "video"}
            or all(
                t.get("composite_id") and t.get("media_clock") and t.get("sha256") and t["kind"] in {"audio", "video"}
                for t in tracks.values()
            )
        )
        and all(track.get("status") == "verified" for track in tracks.values())
    )


def file_timing(result):
    # زمان فایل Egress برای عیب یابی است و به مبدا پخش تبدیل نمی‌شود.
    def positive(name):
        value = getattr(result, name, None)
        return value if type(value) is int and value > 0 else None

    return {name: positive(name) for name in ("started_at", "ended_at", "duration")}


def build_manifest(interview, media):
    tracks = media["tracks"]
    sync = recording_sync(tracks)
    media["synchronization"] = sync.model_dump(mode="json")
    items = []
    for i, track in enumerate(tracks.values()):
        ns = sync.offset_ns(i)
        track["offset_sec"] = None if ns is None else ns / 1_000_000_000
        items.append({key: track[key] for key in ("kind", "key", "bytes", "offset_sec")})
    return {
        "version": 2,
        "tenant_id": str(interview.tenant_id),
        "interview_id": str(interview.id),
        "consent_version": interview.consent_version,
        "consent_accepted_at": interview.consent_accepted_at.isoformat(),
        "tracks": items,
        "synchronization": media["synchronization"],
    }


async def _composite(db, provider, storage, interview, media, participants, identity, candidate_id, consent, egresses):
    jobs = media.setdefault("composites", [])
    prefix = f"interviews/{interview.tenant_id.hex}/{interview.id.hex}/{interview.room_id}/"
    pair = (
        composite.candidate_pair(participants, identity, allow_single=True)
        if consent and not interview.room_ended_at
        else None
    )
    # برای انتشار با تأخیر ترک دوم یا تعویض سریع دستگاه یک نوبت صبر می‌کنیم.
    waiting = pair and not all(pair) and media.get("partial_pair") != pair
    media["partial_pair"] = pair if pair and not all(pair) else None
    await composite.advance(
        provider, interview.room_id, jobs, pair, egresses, consent, room_missing=participants is None
    )
    busy = any(j["status"] in composite.BUSY for j in jobs)
    if pair and not waiting and not busy and len(jobs) < composite.MAX_PARTS:
        await storage.check_bucket()
        job = composite.new_job(prefix, pair)
        jobs.append(job)
        interview.media_state = media
        await db.commit()
        await db.refresh(interview, with_for_update=True)
        if interview.media_state != media:
            return False
        active = (
            await db.execute(select(User.is_active & (User.role == "Candidate")).where(User.id == candidate_id))
        ).scalar_one()
        if not active or not has_consent(interview, candidate_id) or interview.room_ended_at:
            job["status"] = "discarded"
        else:
            try:
                info = await provider.start_composite(interview.room_id, *pair, job["key"])
                job["egress_id"] = info.egress_id
                await composite.advance(provider, interview.room_id, jobs, pair, [info], True)
            except Exception:
                job["status"] = "uncertain"
    if not interview.room_ended_at or any(j["status"] in composite.BUSY for j in jobs):
        if interview.room_ended_at and (
            not consent or any(j["status"] in {"starting", "uncertain", "recording"} for j in jobs)
        ):
            await provider.delete_room(interview.room_id)
        if len(jobs) >= composite.MAX_PARTS and not busy:
            media["error"] = "recording_segment_limit"
        interview.media_state = media
        await db.commit()
        return False

    if consent and not media.get("tracks") and any(j["status"] == "complete" for j in jobs):
        # پردازش رسانه خارج از قفل مصاحبه و با کنترل دوبارهٔ رضایت پیش از انتشار.
        interview.media_state = media
        identifier = interview.id.hex
        await db.commit()
        snapshot = state_copy(interview)
        async with _finalizer:
            tracks = await composite.prepare(storage, jobs, prefix, identifier)
        await db.refresh(interview, with_for_update=True)
        active = (
            await db.execute(select(User.is_active & (User.role == "Candidate")).where(User.id == candidate_id))
        ).scalar_one()
        if (
            not active
            or not has_consent(interview, candidate_id)
            or interview.media_state != snapshot
            or interview.media_status not in {"closing", "ready"}
        ):
            return False
        media["tracks"] = tracks
    return True


async def reconcile(interview_id):
    provider = LiveKitProvider()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(Interview, Candidate.user_id, User.is_active & (User.role == "Candidate"))
                .join(
                    Application,
                    (Application.id == Interview.application_id) & (Application.tenant_id == Interview.tenant_id),
                )
                .join(Candidate, Candidate.id == Application.candidate_id)
                .join(User, User.id == Candidate.user_id)
                .where(Interview.id == interview_id)
                .with_for_update(of=Interview)
            )
        ).one_or_none()
        if row is None:
            return
        interview, candidate_id, active = row
        if not interview.room_id or interview.media_status not in {"active", "closing", "ready"}:
            return
        media = state_copy(interview)
        tracks = media.setdefault("tracks", {})
        consent = active and has_consent(interview, candidate_id)
        participants = await provider.participants(interview.room_id)
        if participants is None:
            close_room(interview)
        identity = participant_identity("candidate", candidate_id)
        media["participants"] = [
            role
            for role, expected in (
                ("candidate", identity),
                ("interviewer", participant_identity("interviewer", interview.interviewer_id)),
            )
            if any(p.identity == expected for p in (participants or []))
        ]
        egresses = await provider.list_egress(interview.room_id)
        storage = RecordingStorage() if consent else None
        if "composites" in media or (not tracks and settings.INTERVIEW_COMPOSITE_ENABLED):
            if not await _composite(
                db, provider, storage, interview, media, participants, identity, candidate_id, consent, egresses
            ):
                return
            tracks = media["tracks"]
        else:
            if storage is not None and not interview.room_ended_at:
                await storage.check_bucket()
                for participant in participants or []:
                    if participant.identity != identity:
                        continue
                    for track in participant.tracks:
                        if track.source == api.TrackSource.MICROPHONE and track.type == api.TrackType.AUDIO:
                            kind = "audio"
                        elif track.source == api.TrackSource.CAMERA and track.type == api.TrackType.VIDEO:
                            kind = "video"
                        else:
                            continue
                        if track.sid not in tracks:
                            tracks[track.sid] = {
                                "kind": kind,
                                "status": "pending",
                                "path": (
                                    f"interviews/{interview.tenant_id.hex}/{interview.id.hex}/"
                                    f"{interview.room_id}/{track.sid}"
                                ),
                            }
            # قصد آغاز پیش از RPC ثبت می‌شود تا پاسخ نامطمئن به ضبط تکراری منجر نشود.
            pending = [sid for sid, track in tracks.items() if track["status"] == "pending"]
            for sid in pending:
                if tracks[sid]["status"] != "pending":
                    continue
                if not consent or interview.room_ended_at:
                    tracks[sid]["status"] = "cancelled"
                    continue
                tracks[sid]["status"] = "starting"
                interview.media_state = media
                await db.commit()
                # پس از آزادشدن قفل، رضایت و پایان جلسه دوباره از دیتابیس خوانده می‌شوند.
                await db.refresh(interview, with_for_update=True)
                media = state_copy(interview)
                tracks = media.setdefault("tracks", {})
                active = (
                    await db.execute(select(User.is_active & (User.role == "Candidate")).where(User.id == candidate_id))
                ).scalar_one()
                if not active or not has_consent(interview, candidate_id) or interview.room_ended_at:
                    tracks[sid]["status"] = "cancelled"
                    continue
                try:
                    info = await provider.start_track(interview.room_id, sid, tracks[sid]["path"])
                    tracks[sid]["egress_id"] = info.egress_id
                    egresses.append(info)
                except Exception:
                    tracks[sid]["status"] = "uncertain"
                    media["error"] = "recording_start_uncertain"
            consent = active and has_consent(interview, candidate_id)
            for sid, track in tracks.items():
                matches = [
                    item
                    for item in egresses
                    if item.track.track_id == sid
                    and item.track.file.filepath == track["path"]
                    and item.room_name == interview.room_id
                ]
                if len(matches) != 1:
                    continue
                info = matches[0]
                track["egress_id"] = info.egress_id
                if info.status in ACTIVE:
                    track["status"] = "recording"
                    if not consent or interview.room_ended_at:
                        await provider.stop_egress(info.egress_id)
                        track["status"] = "ending"
                elif info.status == api.EgressStatus.EGRESS_COMPLETE:
                    if not consent or storage is None:
                        track["status"] = "cancelled"
                        continue
                    if len(info.file_results) != 1:
                        track["status"] = "failed"
                        continue
                    key = info.file_results[0].filename
                    extensions = (".ogg",) if track["kind"] == "audio" else (".mp4", ".webm")
                    if key not in {track["path"] + extension for extension in extensions}:
                        track["status"] = "failed"
                        continue
                    track["bytes"] = await storage.verify_object(key)
                    track["file_timing"] = file_timing(info.file_results[0])
                    track["key"] = key
                    track["status"] = "verified"
                else:
                    track["status"] = "failed"
        if interview.room_ended_at:
            await provider.delete_room(interview.room_id)
            if not consent or storage is None:
                if not any(t["status"] in {"recording", "ending", "uncertain", "starting"} for t in tracks.values()):
                    interview.media_status = "ended"
            elif verified_tracks(tracks):
                key = f"interviews/{interview.tenant_id.hex}/{interview.id.hex}/{interview.room_id}/manifest.json"
                interview.recording_url = await storage.save_manifest(
                    key,
                    build_manifest(interview, media),
                )
                interview.recording_ready_at = interview.recording_ready_at or utc_now()
                interview.media_status = "ready"
                if interview.recording_published_at is None:
                    redis = get_redis_client()
                    event_id = f"interview-recording:{interview.tenant_id}:{interview.id}:{interview.room_id}"
                    pending = redis.eval(
                        PUBLISH,
                        2,
                        f"{event_id}:published",
                        "interview-recordings",
                        event_id,
                        str(interview.tenant_id),
                        str(interview.id),
                        interview.recording_url,
                    )
                    if not inspect.isawaitable(pending):
                        raise TypeError("async_redis_required")
                    await pending
                    interview.recording_published_at = utc_now()
                interview.media_status = "recorded"
            elif not any(t["status"] in {"recording", "ending", "starting", "uncertain"} for t in tracks.values()):
                interview.media_status = "incomplete"
        if not any(track["status"] == "uncertain" for track in tracks.values()):
            media.pop("error", None)
        interview.media_state = media
        await db.commit()


async def _poll(interview_id):
    try:
        await reconcile(interview_id)
    except Exception as error:
        logger.warning("interview_media_retry error_class=%s", type(error).__name__)


async def main():
    if not video_configured():
        raise RuntimeError("video_unavailable")
    with use_tenant_context(SYSTEM_CONTEXT):
        running = {}
        while True:
            async with AsyncSessionLocal() as db:
                ids = (
                    (
                        await db.execute(
                            select(Interview.id).where(Interview.media_status.in_(["active", "closing", "ready"]))
                        )
                    )
                    .scalars()
                    .all()
                )
            # استخراج صوت یک جلسه نباید بررسی لغو رضایت جلسهٔ دیگر را متوقف کند.
            running = {key: task for key, task in running.items() if not task.done()}
            for interview_id in ids:
                if interview_id not in running:
                    running[interview_id] = asyncio.create_task(_poll(interview_id))
            await asyncio.sleep(settings.INTERVIEW_MEDIA_POLL_SECONDS)


if __name__ == "__main__":
    asyncio.run(main())

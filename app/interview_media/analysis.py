"""خواندن اندازه‌گیری یک ضبط با کنترل دوبارهٔ مجوز سازمان و رضایت کارجو."""

import asyncio
import re
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import aliased

from app.audio_analytics.references import PublishedObservation, recording_digest, result_index_key
from app.audio_analytics.results import Result
from app.audio_analytics.storage import Rejected, object_key
from app.core.config import settings
from app.core.redis_client import get_redis_client
from app.interview_media.provider import MediaUnavailable
from app.interview_media.storage import RecordingStorage
from app.models import Application, Candidate, Interview, User
from app.schemas.interview_audio import AudioAnalysisReady, AudioAnalysisUnavailable, InterviewAudioTrack
from app.schemas.interview_rooms import CONSENT_VERSION

PRIVATE_HEADERS = {"Cache-Control": "no-store"}


def recording_query(interview_id: UUID, tenant_id: UUID, viewer_id: UUID, viewer_role: str):
    candidate_user = aliased(User)
    current_viewer = (
        select(User.id)
        .where(
            User.id == viewer_id,
            User.tenant_id == tenant_id,
            User.role == viewer_role,
            User.is_active.is_(True),
        )
        .exists()
    )
    query = (
        select(
            Interview.room_id,
            Interview.room_ended_at,
            Interview.media_status,
            Interview.recording_url,
            Interview.consent_accepted_at,
            Interview.consent_withdrawn_at,
            Interview.consent_version,
            Interview.consent_user_id,
            candidate_user.id.label("candidate_user_id"),
            candidate_user.is_active.label("candidate_active"),
            candidate_user.role.label("candidate_role"),
        )
        .join(
            Application, (Application.id == Interview.application_id) & (Application.tenant_id == Interview.tenant_id)
        )
        .join(Candidate, Candidate.id == Application.candidate_id)
        .join(candidate_user, candidate_user.id == Candidate.user_id)
        .where(Interview.id == interview_id, Interview.tenant_id == tenant_id, current_viewer)
    )
    if viewer_role == "Interviewer":
        query = query.where(Interview.interviewer_id == viewer_id)
    return query


async def recording_scope(db, interview_id: UUID, tenant_id: UUID, viewer_id: UUID, viewer_role: str):
    query = recording_query(interview_id, tenant_id, viewer_id, viewer_role)
    row = (await db.execute(query)).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "مصاحبه یافت نشد.", headers=PRIVATE_HEADERS)
    return row


def unavailable(row) -> AudioAnalysisUnavailable | None:
    if not row["room_id"]:
        return AudioAnalysisUnavailable(status="no_recording")
    if (
        row["consent_accepted_at"] is None
        or row["consent_withdrawn_at"] is not None
        or row["consent_version"] != CONSENT_VERSION
        or row["consent_user_id"] != row["candidate_user_id"]
        or not row["candidate_active"]
        or row["candidate_role"] != "Candidate"
    ):
        return AudioAnalysisUnavailable(status="consent_required")
    if row["media_status"] == "closing":
        return AudioAnalysisUnavailable(status="finalizing")
    if not row["room_ended_at"] or not row["recording_url"] or row["media_status"] not in {"ready", "recorded"}:
        return AudioAnalysisUnavailable(status="no_recording")
    return None


async def load_audio_result(client, tenant_id, interview_id, row):
    digest = recording_digest(row["recording_url"], row["consent_accepted_at"])
    raw = await asyncio.wait_for(client.get(result_index_key(tenant_id, interview_id, digest)), timeout=2)
    if raw is None:
        return None
    if len(raw) > 4096:
        raise Rejected("invalid_audio_result_index")
    pointer = PublishedObservation.model_validate_json(raw)
    if (pointer.tenant_id, pointer.interview_id, pointer.recording_digest) != (tenant_id, interview_id, digest):
        raise Rejected("audio_result_index_mismatch")
    prefix = f"interviews/{tenant_id.hex}/{interview_id.hex}/{row['room_id']}/analytics/{pointer.job_id}/"
    key = object_key(pointer.result_ref, settings.INTERVIEW_RECORDING_S3_BUCKET, prefix)
    if re.fullmatch(r"[a-f0-9]{16}\.json", key.removeprefix(prefix)) is None:
        raise Rejected("invalid_audio_result_key")
    result = Result.model_validate_json(await RecordingStorage().read_observation(key))
    if (result.tenant_id, result.interview_id, result.job_id, result.version) != (
        tenant_id,
        interview_id,
        pointer.job_id,
        pointer.algorithm_version,
    ):
        raise Rejected("audio_result_identity_mismatch")
    return result


async def read_interview_analysis(db, interview_id: UUID, actor: User):
    if actor.role not in {"Admin", "HR_Manager"} or actor.tenant_id is None:
        raise HTTPException(403, "دسترسی به تحلیل صوت مجاز نیست.", headers=PRIVATE_HEADERS)
    tenant_id, viewer_id, viewer_role = actor.tenant_id, actor.id, actor.role
    scope = (db, interview_id, tenant_id, viewer_id, viewer_role)
    row = await recording_scope(*scope)
    if missing := unavailable(row):
        return missing
    # اتصال دیتابیس در زمان خواندن Redis و ذخیره‌سازی درگیر نمی‌ماند.
    await db.rollback()
    digest = recording_digest(row["recording_url"], row["consent_accepted_at"])
    try:
        result = await load_audio_result(get_redis_client(), tenant_id, interview_id, row)
        if result is None:
            return AudioAnalysisUnavailable(status="not_processed")
    except (TimeoutError, RedisError, BotoCoreError, ClientError, MediaUnavailable, ValidationError, Rejected):
        raise HTTPException(503, "خواندن تحلیل صوت فعلاً ممکن نیست.", headers=PRIVATE_HEADERS) from None

    current = await recording_scope(*scope)
    if missing := unavailable(current):
        return missing
    if (
        current["room_id"] != row["room_id"]
        or recording_digest(current["recording_url"], current["consent_accepted_at"]) != digest
    ):
        return AudioAnalysisUnavailable(status="not_processed")
    return AudioAnalysisReady(
        tracks=[
            InterviewAudioTrack(
                track_index=track.track_index,
                duration_sec=track.duration_sec,
                speech=track.speech,
                windows=track.windows,
            )
            for track in result.tracks
        ],
        turn_taking=result.turn_taking,
        turn_taking_latency=result.turn_taking_latency,
    )

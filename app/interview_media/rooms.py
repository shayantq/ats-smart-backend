"""اتصال مجوز مصاحبه به اتاق و هویت واقعی شرکت‌کنندگان."""

import copy
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import select

from app.core.config import settings
from app.interview_media.provider import video_configured
from app.models import Application, Candidate, Interview, User
from app.schemas.interview_rooms import CONSENT_VERSION, RoomState


@dataclass(frozen=True)
class RoomBinding:
    interview: Interview
    candidate_user_id: UUID
    role: Literal["candidate", "interviewer"]
    actor_id: UUID

    @property
    def identity(self) -> str:
        return participant_identity(self.role, self.actor_id)


def participant_identity(role: str, user_id: UUID) -> str:
    return f"{role}-{user_id.hex}"


def room_link(interview_id: UUID) -> str:
    return f"{settings.FRONTEND_ORIGIN.rstrip('/')}/interview-room/{interview_id}"


def initialize_room(interview: Interview) -> None:
    if not interview.room_id:
        interview.room_id = f"ats-{interview.tenant_id.hex}-{interview.id.hex}-{secrets.token_hex(8)}"
    interview.meeting_link = room_link(interview.id)


async def bind_room(db, interview_id: UUID, actor: User, *, lock: bool = False) -> RoomBinding:
    """فراخوان در system_scope است؛ دسترسی با مالک واقعی درخواست و سازمان دوباره کنترل می‌شود."""
    actual = (
        await db.execute(
            select(User).where(User.id == actor.id, User.is_active.is_(True)).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if actual is None or actual.role != actor.role or actual.tenant_id != actor.tenant_id:
        raise HTTPException(403, "دسترسی به اتاق مجاز نیست.")
    query = (
        select(Interview, Candidate.user_id)
        .join(
            Application, (Application.id == Interview.application_id) & (Application.tenant_id == Interview.tenant_id)
        )
        .join(Candidate, Candidate.id == Application.candidate_id)
        .where(Interview.id == interview_id)
        .execution_options(populate_existing=True)
    )
    if actual.role == "Candidate":
        role = "candidate"
        query = query.where(Candidate.user_id == actual.id)
    elif actual.role in {"Admin", "HR_Manager", "Interviewer"} and actual.tenant_id is not None:
        role = "interviewer"
        query = query.where(Interview.tenant_id == actual.tenant_id, Interview.interviewer_id == actual.id)
    else:
        raise HTTPException(403, "دسترسی به اتاق مجاز نیست.")
    if lock:
        query = query.with_for_update(of=Interview)
    result = (await db.execute(query)).one_or_none()
    if result is None:
        raise HTTPException(404, "اتاق مصاحبه یافت نشد.")
    return RoomBinding(result[0], result[1], role, actual.id)


def state_copy(interview: Interview) -> dict:
    return copy.deepcopy(interview.media_state or {})


def has_consent(interview: Interview, candidate_user_id: UUID) -> bool:
    return bool(
        interview.consent_accepted_at
        and interview.consent_user_id == candidate_user_id
        and interview.consent_version == CONSENT_VERSION
        and interview.consent_withdrawn_at is None
    )


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def can_join(interview: Interview) -> bool:
    return video_configured() and interview.room_ended_at is None and interview.status == "Pending"


def close_room(interview: Interview) -> None:
    if interview.room_ended_at is None:
        interview.room_ended_at = utc_now()
        interview.media_status = "closing" if interview.room_opened_at else "ended"


def snapshot(binding: RoomBinding) -> RoomState:
    interview = binding.interview
    media = interview.media_state or {}
    tracks = media.get("composites") or (media.get("tracks") or {}).values()
    if has_consent(interview, binding.candidate_user_id):
        consent = "accepted"
    elif interview.consent_withdrawn_at:
        consent = "withdrawn" if interview.consent_accepted_at else "declined"
    else:
        consent = "pending"
    if consent != "accepted" and any(track["status"] in {"starting", "recording", "ending"} for track in tracks):
        recording = "stopping"
    elif interview.media_status in {"ready", "recorded"}:
        recording = "ready"
    elif media.get("error") or interview.media_status == "incomplete":
        recording = "unavailable"
    elif interview.room_ended_at and consent == "accepted":
        recording = "finalizing" if interview.media_status == "closing" else "idle"
    elif consent == "accepted" and any(track["status"] == "recording" for track in tracks):
        recording = "recording"
    elif consent == "accepted" and interview.room_opened_at:
        recording = "starting"
    else:
        recording = "idle"
    return RoomState(
        interview_id=interview.id,
        role=binding.role,
        media_status=interview.media_status,
        can_join=can_join(interview),
        consent_status=consent,
        consent_accepted_at=interview.consent_accepted_at,
        recording_status=recording,
        participants=[role for role in media.get("participants", []) if role in {"candidate", "interviewer"}],
    )


def room_channel(tenant_id: UUID, interview_id: UUID) -> str:
    return f"interview-room:{tenant_id}:{interview_id}"

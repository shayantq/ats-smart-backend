"""ثبت نهایی مستقل و اعلان حداقلی گزارش برای داشبورد منابع انسانی."""

import asyncio
from collections import deque
from contextlib import suppress
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import logging
from typing import Literal
from uuid import UUID, uuid5, NAMESPACE_URL

from fastapi import WebSocket, WebSocketDisconnect
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import select, func

from app.core.config import settings
from app.audio_analytics.references import recording_digest
from app.core.deps import get_current_user
from app.core.redis_client import get_redis_client
from app.core.tenancy import TenantContext, context_from_token, use_tenant_context
from app.db.session import AsyncSessionLocal
from app.interview_media.analysis import recording_query, unavailable
from app.interview_media.rooms import has_consent
from app.interview_analytics.report import VERSION, ReportVersion
from app.models import Application, Candidate, Interview, InterviewAnalytics, User
from app.schemas.interview_analytics import public_report

logger = logging.getLogger(__name__)
ROLES = ("Admin", "HR_Manager")


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access_token: str = Field(min_length=1, max_length=16000)
    status_updates: bool = False


class Ready(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    event_type: Literal["INTERVIEW_ANALYTICS_READY"] = "INTERVIEW_ANALYTICS_READY"
    version: Literal[1] = 1
    interview_id: UUID
    analysis_version: ReportVersion
    completed_at: datetime


class Status(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    event_type: Literal["INTERVIEW_ANALYTICS_STATUS"] = "INTERVIEW_ANALYTICS_STATUS"
    version: Literal[1] = 1
    interview_id: UUID
    analysis_version: ReportVersion
    status: Literal["processing", "failed"]
    updated_at: datetime


notice = TypeAdapter(Ready | Status)


def channel(tenant):
    return f"interview-analytics:v1:{tenant}"


def event(tenant, row):
    stamp = row.completed_at.astimezone(timezone.utc)
    key = f"{channel(tenant)}:{row.interview_id}:{row.analysis_version}:{stamp.isoformat()}"
    return Ready(
        event_id=uuid5(NAMESPACE_URL, key),
        interview_id=row.interview_id,
        analysis_version=row.analysis_version,
        completed_at=stamp,
    )


def status_event(tenant, row):
    stamp = row.updated_at.astimezone(timezone.utc)
    key = f"{channel(tenant)}:{row.interview_id}:{row.analysis_version}:{row.status}:{stamp.isoformat()}"
    return Status(
        event_id=uuid5(NAMESPACE_URL, key),
        interview_id=row.interview_id,
        analysis_version=row.analysis_version,
        status=row.status,
        updated_at=stamp,
    )


async def publish(tenant, message):
    try:
        await asyncio.wait_for(get_redis_client().publish(channel(tenant), message.model_dump_json()), 3)
    except Exception:
        logger.warning("analytics_notification_unavailable")


async def locked_report(db, tenant_id, interview_id, expected_digest=None):
    query = (
        select(Interview, Candidate.user_id)
        .join(Application, (Application.id == Interview.application_id) & (Application.tenant_id == tenant_id))
        .join(Candidate, Candidate.id == Application.candidate_id)
        .join(User, User.id == Candidate.user_id)
        .where(
            Interview.id == interview_id,
            Interview.tenant_id == tenant_id,
            User.is_active.is_(True),
            User.role == "Candidate",
        )
        .with_for_update(of=Interview)
    )
    pair = (await db.execute(query)).one_or_none()
    if not pair or not has_consent(*pair):
        raise ValueError("recording_not_authorized")
    interview = pair[0]
    if not (
        interview.room_id
        and interview.room_ended_at
        and interview.recording_url
        and interview.media_status in ("ready", "recorded")
    ):
        raise ValueError("recording_not_ready")
    row = await db.scalar(
        select(InterviewAnalytics)
        .where(InterviewAnalytics.interview_id == interview_id, InterviewAnalytics.tenant_id == tenant_id)
        .with_for_update()
    )
    if (
        expected_digest is not None
        and recording_digest(interview.recording_url, interview.consent_accepted_at) != expected_digest
    ):
        raise ValueError("recording_changed")
    return interview, row


async def finalize_report(
    tenant_id: UUID, interview_id: UUID, payload: dict, *, expected_digest=None, expected_media=None
):
    """فراخوان داخلی پردازشگر؛ مالک تراکنش است و با قفل مصاحبه تکرار را کنترل می‌کند."""
    if set(payload) != {
        "analysis_version",
        "timeline",
        "tags",
        "summary",
        "evidence",
        "quality_confidence",
        "module_quality",
    }:
        raise ValueError("invalid_report_fields")
    with use_tenant_context(TenantContext("tenant", tenant_id=tenant_id)):
        async with AsyncSessionLocal.begin() as db:
            interview, row = await locked_report(db, tenant_id, interview_id, expected_digest)
            if expected_media is not None and interview.media_state != expected_media:
                raise ValueError("recording_changed")
            if row is None:
                row = InterviewAnalytics(tenant_id=tenant_id, interview_id=interview_id)
                db.add(row)
            elif row.status == "completed":
                return None
            elif row.status == "failed" or row.created_at < interview.consent_accepted_at:
                raise ValueError("invalid_report_state")
            for key, value in payload.items():
                setattr(row, key, value)
            row.status = "completed"
            row.completed_at = await db.scalar(select(func.clock_timestamp()))
            if public_report(row).status != "completed":
                raise ValueError("invalid_report")
            ready = event(tenant_id, row)
    # خروج موفق از begin یعنی commit تمام شده است. شکست اعلان نباید نتیجه را باطل کند.
    await publish(tenant_id, ready)
    return ready


async def actor_for(token, tenant, db):
    user = await get_current_user(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token), db)
    if user.role not in ROLES or user.tenant_id != tenant or not tenant:
        raise ValueError("forbidden")
    active = await db.scalar(
        select(User.id).where(
            User.id == user.id, User.tenant_id == tenant, User.role == user.role, User.is_active.is_(True)
        )
    )
    if not active:
        raise ValueError("forbidden")
    return user


async def deliver(socket, token, tenant, seen, hint=None):
    if hint and hint.event_id in seen:
        return
    if isinstance(hint, Status):
        async with AsyncSessionLocal() as db:
            viewer = await actor_for(token, tenant, db)
            model = InterviewAnalytics
            query = (
                recording_query(hint.interview_id, tenant, viewer.id, viewer.role)
                .join(model, (model.interview_id == Interview.id) & (model.tenant_id == Interview.tenant_id))
                .add_columns(model)
                .where(
                    model.status == hint.status,
                    model.analysis_version == VERSION,
                    model.created_at >= Interview.consent_accepted_at,
                )
            )
            row = (await db.execute(query)).mappings().one_or_none()
            if not row or unavailable(row) or status_event(tenant, row[model.__name__]) != hint:
                return
        await asyncio.wait_for(socket.send_json(hint.model_dump(mode="json")), 5)
        seen.append(hint.event_id)
        return
    async with AsyncSessionLocal() as db:
        await actor_for(token, tenant, db)
        # پایگاه داده مرجع است؛ پیام ردیس فقط یک اشاره برای دریافت مجدد است.
        model = InterviewAnalytics
        query = select(model.interview_id, model.completed_at, model.analysis_version).where(
            model.tenant_id == tenant, model.status == "completed", model.analysis_version == VERSION
        )
        if hint:
            query = query.where(model.interview_id == hint.interview_id)
        else:
            query = (
                query.where(model.completed_at >= func.now() - timedelta(hours=1))
                .order_by(model.completed_at.desc(), model.interview_id)
                .limit(50)
            )
        rows = (await db.execute(query)).all()
    for row in reversed(rows):
        ready = event(tenant, row)
        if ready.event_id in seen or (hint and ready != hint):
            continue
        async with AsyncSessionLocal() as db:
            viewer = await actor_for(token, tenant, db)
            check = (
                recording_query(ready.interview_id, tenant, viewer.id, viewer.role)
                .join(model, (model.interview_id == Interview.id) & (model.tenant_id == Interview.tenant_id))
                .where(
                    model.completed_at == ready.completed_at,
                    model.status == "completed",
                    model.analysis_version == ready.analysis_version,
                    model.created_at >= Interview.consent_accepted_at,
                )
            )
            scope = (await db.execute(check)).mappings().one_or_none()
            if not scope or unavailable(scope):
                continue
        await asyncio.wait_for(socket.send_json(ready.model_dump(mode="json")), 5)
        seen.append(ready.event_id)


@asynccontextmanager
async def subscription(tenant):
    async with get_redis_client().pubsub() as pub:
        await pub.subscribe(channel(tenant))
        try:
            yield pub
        finally:
            with suppress(Exception):
                await asyncio.wait_for(pub.unsubscribe(channel(tenant)), 2)


async def analytics_events(socket: WebSocket):
    if socket.headers.get("origin") != settings.FRONTEND_ORIGIN.rstrip("/") or socket.query_params:
        await socket.close(code=1008)
        return
    await socket.accept()
    listener = None
    try:
        raw = await asyncio.wait_for(socket.receive_text(), 10)
        if len(raw) > 18000:
            raise ValueError()
        login = Login.model_validate_json(raw)
        token = login.access_token
        context = context_from_token(token)
        tenant = context.tenant_id
        with use_tenant_context(context):
            async with AsyncSessionLocal() as db:
                await actor_for(token, tenant, db)
            seen = deque(maxlen=256)
            async with subscription(tenant) as pub:
                listener = asyncio.create_task(socket.receive())
                if login.status_updates:
                    await socket.send_json({"event_type": "INTERVIEW_ANALYTICS_CONNECTED", "version": 1})
                else:
                    await deliver(socket, token, tenant, seen)
                while not listener.done():
                    read = asyncio.create_task(pub.get_message(ignore_subscribe_messages=True, timeout=15))
                    try:
                        await asyncio.wait((listener, read), return_when=asyncio.FIRST_COMPLETED)
                        if listener.done():
                            break
                        msg = read.result()
                    finally:
                        if not read.done():
                            read.cancel()
                            with suppress(asyncio.CancelledError):
                                await read
                    if not msg and login.status_updates:
                        async with AsyncSessionLocal() as db:
                            await actor_for(token, tenant, db)
                        continue
                    try:
                        hint = notice.validate_json(msg["data"]) if msg else None
                    except ValidationError:
                        continue
                    if isinstance(hint, Status) and not login.status_updates:
                        continue
                    await deliver(socket, token, tenant, seen, hint)
    except WebSocketDisconnect:
        pass
    except Exception:
        with suppress(RuntimeError, WebSocketDisconnect):
            await socket.close(code=1008)
    finally:
        if listener:
            listener.cancel()
            with suppress(asyncio.CancelledError, WebSocketDisconnect):
                await listener

"""کنترل اتاق مصاحبه و رضایت صریح کارجو با احراز هویت سازمانی."""

import asyncio
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import and_, func, or_, select

from app.core.config import settings
from app.core.deps import get_current_user
from app.core.redis_client import get_redis_client
from app.core.tenancy import context_from_token, system_scope, use_tenant_context
from app.db.session import AsyncSessionLocal, get_db
from app.interview_media.provider import (
    LiveKitProvider,
    receive_webhook,
    room_token,
    verify_room_token,
    video_configured,
)
from app.interview_media.rooms import (
    bind_room,
    can_join,
    close_room,
    initialize_room,
    room_channel,
    snapshot,
    state_copy,
    utc_now,
)
from app.models import Application, Candidate, Interview, Job, User
from app.schemas.interview_rooms import (
    InterviewConsent,
    MyInterviewRoom,
    RoomJoinResponse,
    RoomSocketAuthentication,
    RoomState,
)

router = APIRouter(tags=["Interview rooms"])


def require_video():
    if not video_configured():
        raise HTTPException(503, "سرویس مصاحبه تصویری آماده نیست.")


async def notify(interview):
    try:
        redis = get_redis_client()
        await redis.publish(room_channel(interview.tenant_id, interview.id), "changed")
    except Exception:
        # بازخوانی دوره‌ای وضعیت، قطع موقت کانال اعلان را پوشش می‌دهد.
        pass


@router.get("/", response_model=list[MyInterviewRoom])
async def my_rooms(actor=Depends(get_current_user), db=Depends(get_db)):
    require_video()
    if actor.role != "Candidate":
        raise HTTPException(403, "این فهرست مخصوص کارجو است.")
    async with system_scope(db):
        rows = (
            await db.execute(
                select(Interview, Job.title)
                .join(
                    Application,
                    (Application.id == Interview.application_id) & (Application.tenant_id == Interview.tenant_id),
                )
                .join(Job, (Job.id == Application.job_id) & (Job.tenant_id == Interview.tenant_id))
                .join(Candidate, Candidate.id == Application.candidate_id)
                .join(User, User.id == Candidate.user_id)
                .where(User.id == actor.id, User.is_active.is_(True), User.role == "Candidate")
                .order_by(Interview.scheduled_at.desc(), Interview.id)
                .limit(100)
            )
        ).all()
        from app.interview_media.rooms import room_link

        return [
            MyInterviewRoom(
                interview_id=i.id,
                scheduled_at=i.scheduled_at,
                job_title=title,
                room_link=room_link(i.id),
                media_status=i.media_status,
            )
            for i, title in rows
        ]


@router.get("/interviewers")
async def available_interviewers(actor=Depends(get_current_user), db=Depends(get_db)):
    require_video()
    if actor.role not in {"Admin", "HR_Manager"} or actor.tenant_id is None:
        raise HTTPException(403, "دسترسی به فهرست مصاحبه‌کنندگان مجاز نیست.")
    rows = (
        await db.execute(
            select(User.id, User.email)
            .where(
                User.tenant_id == actor.tenant_id,
                User.is_active.is_(True),
                or_(
                    User.role.in_(["HR_Manager", "Interviewer"]),
                    and_(User.role == "Admin", User.id == actor.id),
                ),
            )
            .order_by(User.email)
        )
    ).all()
    return [{"id": user_id, "email": email} for user_id, email in rows]


@router.get("/{interview_id}", response_model=RoomState)
async def get_room(interview_id: UUID, actor=Depends(get_current_user), db=Depends(get_db)):
    require_video()
    async with system_scope(db):
        return snapshot(await bind_room(db, interview_id, actor))


@router.post("/{interview_id}/join", response_model=RoomJoinResponse)
async def join_room(interview_id: UUID, actor=Depends(get_current_user), db=Depends(get_db)):
    require_video()
    async with system_scope(db):
        binding = await bind_room(db, interview_id, actor, lock=True)
        interview = binding.interview
        if not can_join(interview):
            raise HTTPException(409, "این مصاحبه پایان یافته است.")
        initialize_room(interview)
        if not interview.room_id:
            raise HTTPException(409, "اتاق مصاحبه آماده نیست.")
        if interview.room_opened_at is None:
            # کنترل ظرفیت میان همه Podها به قفل تراکنشی دیتابیس متکی است.
            await db.execute(select(func.pg_advisory_xact_lock(71642025)))
            active_rooms = (
                await db.execute(
                    select(func.count())
                    .select_from(Interview)
                    .where(Interview.media_status.in_(["active", "closing", "ready"]), Interview.id != interview.id)
                )
            ).scalar_one()
            if active_rooms >= settings.INTERVIEW_MAX_ACTIVE_ROOMS:
                raise HTTPException(
                    503, "ظرفیت اتاق مصاحبه فعلاً پر است. کمی بعد دوباره تلاش کنید.", headers={"Retry-After": "30"}
                )
            try:
                remote = await LiveKitProvider().create_room(interview.room_id)
            except Exception:
                raise HTTPException(503, "اتصال به سرویس مصاحبه برقرار نشد.") from None
            media = state_copy(interview)
            media["room_sid"] = remote.sid
            interview.media_state = media
            interview.room_opened_at = utc_now()
            interview.media_status = "active"
        token = room_token(interview.room_id, binding.identity, str(interview.tenant_id), str(interview.id))
        result = RoomJoinResponse(
            server_url=settings.INTERVIEW_LIVEKIT_PUBLIC_URL,
            token=token,
            room_id=interview.room_id,
            state=snapshot(binding),
        )
        await db.commit()
    await notify(interview)
    return result


@router.post("/{interview_id}/consent", response_model=RoomState)
async def record_consent(
    interview_id: UUID, payload: InterviewConsent, actor=Depends(get_current_user), db=Depends(get_db)
):
    require_video()
    async with system_scope(db):
        binding = await bind_room(db, interview_id, actor, lock=True)
        interview = binding.interview
        if binding.role != "candidate":
            raise HTTPException(403, "ثبت رضایت فقط توسط خود کارجو مجاز است.")
        if interview.room_ended_at:
            raise HTTPException(409, "مصاحبه پایان یافته است.")
        accepted = payload.recording and payload.ai_analysis
        if accepted:
            if interview.consent_withdrawn_at:
                raise HTTPException(409, "رضایت این جلسه قبلاً رد یا لغو شده است.")
            if interview.consent_accepted_at is None:
                interview.consent_accepted_at = utc_now()
                interview.consent_user_id = actor.id
                interview.consent_version = payload.version
        elif interview.consent_withdrawn_at is None:
            interview.consent_withdrawn_at = utc_now()
        # ثبت تراکنش پیش از هر عملیات ضبط انجام می‌شود.
        await db.commit()
        result = snapshot(binding)
    await notify(interview)
    return result


@router.post("/{interview_id}/end", response_model=RoomState)
async def end_room(interview_id: UUID, actor=Depends(get_current_user), db=Depends(get_db)):
    require_video()
    async with system_scope(db):
        binding = await bind_room(db, interview_id, actor, lock=True)
        if binding.role != "interviewer":
            raise HTTPException(403, "پایان جلسه در اختیار مصاحبه‌کننده است.")
        close_room(binding.interview)
        await db.commit()
        result = snapshot(binding)
    await notify(binding.interview)
    return result


@router.post("/webhook/livekit")
async def webhook(request: Request, db=Depends(get_db)):
    require_video()
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 1024 * 1024:
            raise HTTPException(413, "پیام بیش از حد بزرگ است.")
    try:
        event = receive_webhook(bytes(body), request.headers.get("authorization", ""))
    except Exception:
        raise HTTPException(401, "امضای پیام معتبر نیست.") from None
    async with system_scope(db):
        interview = (
            await db.execute(select(Interview).where(Interview.room_id == event.room.name).with_for_update())
        ).scalar_one_or_none()
        if interview is None:
            return {"accepted": True}
        if (interview.media_state or {}).get("room_sid") != event.room.sid:
            raise HTTPException(409, "شناسه جلسه معتبر نیست.")
        if event.event == "room_finished":
            close_room(interview)
            await db.commit()
    await notify(interview)
    return {"accepted": True}


@router.websocket("/{interview_id}/events")
async def room_events(socket: WebSocket, interview_id: UUID):
    if not video_configured() or socket.headers.get("origin") != settings.FRONTEND_ORIGIN.rstrip("/"):
        await socket.close(code=1008)
        return
    await socket.accept()
    pubsub = None
    try:
        data = await asyncio.wait_for(socket.receive_text(), 10)
        if len(data) > 18000:
            raise ValueError()
        auth = RoomSocketAuthentication.model_validate(json.loads(data))
        with use_tenant_context(context_from_token(auth.access_token)):

            async def current_snapshot(verify_media=False):
                async with AsyncSessionLocal() as db:
                    actor = await get_current_user(
                        HTTPAuthorizationCredentials(scheme="Bearer", credentials=auth.access_token), db
                    )
                    async with system_scope(db):
                        binding = await bind_room(db, interview_id, actor)
                        interview = binding.interview
                        if verify_media and (
                            not interview.room_id
                            or not verify_room_token(
                                auth.room_token,
                                interview.room_id,
                                binding.identity,
                                str(interview.tenant_id),
                                str(interview.id),
                            )
                        ):
                            raise ValueError()
                        return room_channel(interview.tenant_id, interview.id), snapshot(binding)

            channel, state = await current_snapshot(verify_media=True)
            redis = get_redis_client()
            pubsub = redis.pubsub()
            await pubsub.subscribe(channel)
            await socket.send_json(state.model_dump(mode="json"))
            while True:
                await pubsub.get_message(ignore_subscribe_messages=True, timeout=5)
                _, state = await current_snapshot()
                await socket.send_json(state.model_dump(mode="json"))
                if state.media_status in {"ended", "recorded", "incomplete"}:
                    break
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except Exception:
        await socket.close(code=1008)
    finally:
        if pubsub is not None:
            await pubsub.aclose()

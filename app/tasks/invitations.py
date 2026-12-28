import asyncio
import html
from uuid import UUID
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import text

from app.core.config import settings
from app.core.email_service import send_email
from app.core.invitations import eligible, one, signed
from app.db.session import AsyncSessionLocal, worker_session_factory
from app.tasks.mentions import dispatch_batch

CLAIM = text(
    """WITH batch AS (
    SELECT id FROM job_invitations WHERE state='queued' AND due_at<=now()
    ORDER BY due_at,id LIMIT 32 FOR UPDATE SKIP LOCKED)
    UPDATE job_invitations i SET due_at=now()+interval '5 minutes'
    FROM batch WHERE i.id=batch.id RETURNING i.tenant_id,i.actor AS user_id,i.id AS event_id,i.due_at"""
)
RETRY = text(
    """UPDATE job_invitations SET due_at=now()+interval '30 seconds'
    WHERE id=:event_id AND state='queued' AND due_at=:due_at"""
)


async def dispatch_invitations(sessions=AsyncSessionLocal):
    async with sessions.begin() as db:
        await db.execute(
            text(
                """UPDATE job_invitations SET state='uncertain'
            WHERE state='sending' AND due_at<=now()"""
            )
        )
    return await dispatch_batch(sessions, CLAIM, RETRY, run, "job_invitation")


async def deliver(sessions, t, actor, i):
    args = dict(i=i, t=t, u=actor)
    async with sessions.begin() as db:
        row = await one(
            db,
            """SELECT *,expires_at>clock_timestamp() AS valid FROM job_invitations
            WHERE tenant_id=:t AND actor=:u AND id=:i AND state='queued' FOR UPDATE""",
            **args,
        )
        if not row:
            return
        privileged = await one(
            db,
            """SELECT id FROM users WHERE id=:u AND tenant_id=:t AND is_active
            AND role IN ('Admin','HR_Manager')""",
            u=actor,
            t=t,
        )
        try:
            job, (name, email, _) = await eligible(db, row)
            if not row.valid or not privileged or not email:
                raise HTTPException(409)
        except HTTPException:
            await db.execute(text("UPDATE job_invitations SET state='invalid',due_at=NULL WHERE id=:i"), args)
            return
        origin = settings.FRONTEND_ORIGIN.rstrip("/")
        parsed = urlsplit(origin)
        local = settings.ENVIRONMENT != "production" and parsed.hostname in ("localhost", "127.0.0.1")
        if (
            not parsed.hostname
            or parsed.username
            or parsed.query
            or parsed.fragment
            or parsed.path
            or not (parsed.scheme == "https" or (local and parsed.scheme == "http"))
        ):
            raise RuntimeError("unsafe_invitation_origin")
        link = origin + "/#job-invite=" + signed(row)
        message = f"{name} عزیز، {job.organization} از شما دعوت می‌کند برای «{job.title}» درخواست دهید."
        info = "برای پاسخ یا توقف دعوت‌ها با ایمیل دریافت‌کننده وارد شوید. اعتبار پیوند از زمان صدور ۷۲ ساعت است."
        await db.execute(
            text(
                """UPDATE job_invitations SET state='sending',due_at=now()+interval '5 minutes'
            WHERE id=:i"""
            ),
            args,
        )
    # SMTP may accept before a timeout. Never replay a claimed send.
    try:
        await asyncio.to_thread(
            send_email,
            to_email=email,
            subject="دعوت به همکاری",
            text_body=f"{message}\n{info}\n{link}",
            html_body=f'<div dir="rtl"><p>{html.escape(message)}</p><p>{info}</p>'
            f'<a href="{html.escape(link)}">بررسی دعوت شغلی</a></div>',
        )
        state = "sent"
    except Exception:
        state = "uncertain"
    async with sessions.begin() as db:
        await db.execute(
            text(
                """UPDATE job_invitations SET state=:state,due_at=NULL
            WHERE tenant_id=:t AND id=:i AND state='sending'"""
            ),
            dict(args, state=state),
        )


def run(tenant: str, actor: str, event: str):
    async def work():
        async with worker_session_factory() as sessions:
            await deliver(sessions, UUID(tenant), UUID(actor), UUID(event))

    asyncio.run(work())

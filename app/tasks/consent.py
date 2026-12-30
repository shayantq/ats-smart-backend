"""هر عضویت یک کار پایدار دارد. Redis فقط شناسه و اجارهٔ موقت را حمل می‌کند."""

import asyncio
import json
import secrets
from datetime import timedelta
from html import escape
from urllib.parse import urlsplit
from typing import TypedDict
from uuid import UUID, uuid4

from redis.exceptions import RedisError
from sqlalchemy import text

from app.core.config import settings
from app.core.email_service import send_email
from app.core.pool_consent import ACTIVE, close, digest, event, execute, locked, schedule, state
from app.core.pool_retention import cleanup, delete_object, review
from app.core.queue import QUEUE_NOTIFICATIONS, get_task_queue
from app.core.tenancy import get_tenant_context
from app.db.session import AsyncSessionLocal, worker_session_factory
from app.tasks.mentions import dispatch_batch

CLAIM = text(
    """
    WITH batch AS (SELECT member_id FROM pool_consent_work WHERE due_at<=now()
      ORDER BY due_at,member_id LIMIT 32 FOR UPDATE SKIP LOCKED)
    UPDATE pool_consent_work w SET lease=gen_random_uuid(),due_at=now()+interval '5 minutes'
    FROM batch WHERE w.member_id=batch.member_id
    RETURNING w.tenant_id,w.member_id AS user_id,w.lease AS event_id,w.due_at
"""
)
RETRY = text(
    """UPDATE pool_consent_work SET due_at=now()+interval '30 seconds',lease=NULL
    WHERE tenant_id=:tenant_id AND member_id=:user_id AND lease=:event_id AND due_at=:due_at"""
)


# Keep at most two batches ahead of the worker in normal operation. This is
# backpressure, not a distributed lock: concurrent relays may each add a batch.
CONSENT_HIGH_WATER = 64


async def dispatch_consents(sessions=AsyncSessionLocal):
    try:
        waiting = await asyncio.to_thread(lambda: get_task_queue(QUEUE_NOTIFICATIONS).count)
    except RedisError:
        # Preserve the durable retry path when Redis cannot be reached.
        waiting = 0
    if waiting >= CONSENT_HIGH_WATER:
        return 0
    return await dispatch_batch(sessions, CLAIM, RETRY, process_consent, "pool_consent")


class Mail(TypedDict):
    to_email: str
    subject: str
    html_body: str
    text_body: str


def message(r, token, leave, end) -> Mail:
    origin = settings.FRONTEND_ORIGIN.rstrip("/")
    parts = urlsplit(origin)
    if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("https_required")
    root = origin + "/talent-consent/#"
    policy = r["policy"]
    title = "تمدید رضایت" if r["consent_state"] in ACTIVE else "دعوت به استخر استعداد"
    lines = [
        title + " در " + r["organization"],
        "هدف نگهداری اطلاعات شما در استخر استعداد",
        policy["purpose"],
        "مدت پس از تأیید به روز " + str(policy["duration_days"]),
        ("پایان رضایت فعلی " if r["consent_state"] in ACTIVE else "پایان دعوت ") + end.isoformat(),
        "بدون تأیید شما رضایت ثبت یا تمدید نمی‌شود. باز کردن پیوند به‌تنهایی تغییری ایجاد نمی‌کند.",
    ]
    actions = [("بررسی و تأیید", root + token), ("لغو رضایت و خروج از این استخر", root + leave)]
    html = '<div lang="fa" dir="rtl">' + "".join(f"<p>{escape(line)}</p>" for line in lines)
    html += "".join(f'<p><a href="{escape(link)}">{label}</a></p>' for label, link in actions) + "</div>"
    return Mail(
        to_email=r["email"],
        subject=title,
        html_body=html,
        text_body="\n".join(lines + [label + " " + link for label, link in actions]),
    )


async def prepare(db, r):
    policy = r["policy"]
    now = r["now"]
    status = r["consent_state"]
    if status in ("expired", "withdrawn", "manual_review") and r["erase_after"]:
        return await cleanup(db, r)
    if status == "legacy" or (status == "manual_review" and r["reason"] != "missing_policy"):
        return await review(db, r, "legacy")
    if r["removed_at"] or r["archived_at"] or not r["eligible"]:
        return await close(db, r, "removed")
    if status in ACTIVE and r["consent_expires_at"] <= now:
        return await close(db, r, "expired")
    if not policy:
        if status in ACTIVE:
            await schedule(db, r, min(r["consent_expires_at"], now + timedelta(days=1)), "missing_policy")
            return
        return await review(db, r, "missing_policy")
    if status in ACTIVE:
        end = r["consent_expires_at"]
        start = end - timedelta(days=policy["lead_days"])
        if start > now:
            await schedule(db, r, start)
            return
        if status == "granted":
            await state(db, r, "expiring")
            await event(db, r, "expiring")
    else:
        end = r["deadline"] or r["added_at"] + timedelta(days=policy["invitation_days"])
        if now >= end:
            r["deadline"] = end
            return await close(db, r, "expired")
        if status != "pending":
            await state(db, r, "pending")
            await event(db, r, "pending")
    # تغییر اجاره قبل از خروج از تراکنش، اجرای موازی همان پیام را بی‌اثر می‌کند.
    sending = uuid4()
    token, leave = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    await execute(
        db,
        r,
        """UPDATE pool_consent_work SET lease=:sending,deadline=:end,
        due_at=least(:end,now()+interval '5 minutes') WHERE tenant_id=:t AND member_id=:m""",
        sending=sending,
        end=end,
    )
    await event(db, r, "email_scheduled", renewal=status in ACTIVE)
    return sending, token, leave, end


async def process(sessions, tenant, member, lease):
    if not get_tenant_context().is_system:
        raise RuntimeError("system_only")
    async with sessions.begin() as db:
        await db.execute(text("SET LOCAL lock_timeout='5s'"))
        storage = (
            (
                await db.execute(
                    text(
                        """SELECT *,NULL AS candidate_id,clock_timestamp() AS now FROM pool_consent_work
            WHERE tenant_id=:tenant AND member_id=:member AND lease=:lease AND storage_key IS NOT NULL FOR UPDATE"""
                    ),
                    dict(tenant=tenant, member=member, lease=lease),
                )
            )
            .mappings()
            .one_or_none()
        )
        if storage:
            await delete_object(db, storage)
            return
        r = await locked(db, tenant, member)
        if not r or r["lease"] != lease or not lease:
            return
        result = await prepare(db, r)
        if not result:
            return
    sending, token, leave, end = result
    try:
        await asyncio.to_thread(send_email, **message(r, token, leave, end))
        delivered = True
    except Exception:
        delivered = False
    async with sessions.begin() as db:
        current = await locked(db, tenant, member)
        await event(db, r, "email_delivered" if delivered else "email_failed")
        if not current or current["lease"] != sending:
            return
        now = current["now"]
        if delivered:
            # تعویض هر دو پیوند فقط پس از پذیرش SMTP و بازبینی اجاره در همان تراکنش.
            delay = timedelta(days=r["policy"]["reminder_days"])
            await execute(
                db,
                r,
                """UPDATE pool_consent_work SET failures=0,exit_hash=:key,exit_until=:end,
                token_hash=:token,token_until=:end,address_hash=:address,offer=CAST(:policy AS jsonb),
                exit_address=:address WHERE tenant_id=:t AND member_id=:m""",
                token=digest(token),
                policy=json.dumps(r["policy"]),
                key=digest(leave),
                end=end,
                address=digest(r["email"]),
            )
        else:
            delay = timedelta(minutes=min(360, 2 ** min(9, r["failures"])))
            await execute(
                db,
                r,
                """UPDATE pool_consent_work SET failures=failures+1
                WHERE tenant_id=:t AND member_id=:m""",
            )
        await schedule(db, r, min(end, now + delay))


def process_consent(tenant: str, member: str, lease: str):
    async def run():
        async with worker_session_factory() as sessions:
            await process(sessions, UUID(tenant), UUID(member), UUID(lease))

    asyncio.run(run())

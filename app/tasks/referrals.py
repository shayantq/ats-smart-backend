"""Only opaque IDs leave the private SQL outbox for RQ."""

import asyncio
import html
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import text

from app.core.config import settings
from app.core.crypto import decrypt_text
from app.core.email_service import send_email
from app.core.invitations import one
from app.core.referrals import available, signature
from app.db.session import AsyncSessionLocal, worker_session_factory
from app.tasks.mentions import dispatch_batch


CLAIM = text(
    """WITH batch AS (SELECT id FROM referral_requests WHERE state='pending' AND delivery='queued'
   AND expires_at>now() AND due_at<=now() ORDER BY due_at,id LIMIT 32 FOR UPDATE SKIP LOCKED)
   UPDATE referral_requests r SET due_at=now()+interval '5 minutes' FROM batch WHERE batch.id=r.id
   RETURNING tenant_id,actor AS user_id,r.id AS event_id,due_at"""
)
RETRY = text(
    """UPDATE referral_requests SET due_at=now()+interval '30 seconds'
  WHERE id=:event_id AND state='pending' AND delivery='queued' AND due_at=:due_at"""
)


async def dispatch_referrals(sessions=AsyncSessionLocal):
    async with sessions.begin() as db:
        await db.execute(
            text(
                """DELETE FROM referral_visits WHERE ctid IN (
          SELECT ctid FROM referral_visits WHERE valid_until < now()-interval '1 day'
          ORDER BY valid_until LIMIT 1000 FOR UPDATE SKIP LOCKED)"""
            )
        )
        await db.execute(
            text(
                """UPDATE referral_requests SET state='expired',resume=NULL,direct_details=NULL,email=NULL,address=NULL
            WHERE state='pending' AND expires_at<=now()"""
            )
        )
        await db.execute(
            text(
                """UPDATE referral_requests SET resume=NULL,direct_details=NULL
            WHERE (resume IS NOT NULL OR direct_details IS NOT NULL) AND state='accepted'
            AND (answered_at<=now()-interval '30 days' OR EXISTS(SELECT FROM users WHERE id=account
              AND (NOT is_active OR anonymized_at IS NOT NULL OR data_consent_at IS NULL)))"""
            )
        )
        await db.execute(
            text(
                """UPDATE referral_requests SET delivery='uncertain',due_at=NULL
             WHERE delivery='sending' AND due_at<=now() AND state='pending'"""
            )
        )
    return await dispatch_batch(sessions, CLAIM, RETRY, run, "referral_request")


async def deliver(sessions, t, u, i):
    args = dict(t=t, u=u, i=i)
    async with sessions.begin() as db:
        row = await one(
            db,
            """SELECT * FROM referral_requests WHERE tenant_id=:t AND actor=:u AND id=:i
          AND state='pending' AND delivery='queued' AND expires_at>now()""",
            **args,
        )
        if not row:
            return
        valid = await available(db, row)
        if not await one(
            db,
            """SELECT id FROM referral_requests WHERE tenant_id=:t AND actor=:u AND id=:i
          AND state='pending' AND delivery='queued' AND expires_at>clock_timestamp() FOR UPDATE""",
            **args,
        ):
            return
        if not valid:
            await db.execute(
                text(
                    """UPDATE referral_requests SET state='revoked',resume=NULL,
              direct_details=NULL,email=NULL,address=NULL
                  WHERE tenant_id=:t AND id=:i"""
                ),
                args,
            )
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
            raise RuntimeError("unsafe_referral_origin")
        link = origin + "/#ref-invite=" + signature(row)
        address = decrypt_text(row.email)
        if not address:
            raise RuntimeError("missing_address")
        message = "برای بررسی دعوت و اعلام تصمیم خود از پیوند زیر استفاده کنید. اعتبار دعوت از زمان صدور ۷۲ ساعت است."
        await db.execute(
            text(
                """UPDATE referral_requests SET delivery='sending',due_at=now()+interval '5 minutes'
          WHERE tenant_id=:t AND id=:i"""
            ),
            args,
        )
    try:
        await asyncio.to_thread(
            send_email,
            to_email=address,
            subject="بررسی دعوت در سامانه جذب",
            text_body=message + "\n" + link,
            html_body=f'<div dir="rtl">{message}<br><a href="{html.escape(link)}">بررسی دعوت</a></div>',
        )
        status = "sent"
    except Exception:
        status = "uncertain"
    async with sessions.begin() as db:
        await db.execute(
            text(
                """UPDATE referral_requests SET delivery=:status,due_at=NULL
          WHERE id=:i AND tenant_id=:t AND delivery='sending'"""
            ),
            dict(args, status=status),
        )


def run(tenant: str, actor: str, event: str):
    async def work():
        async with worker_session_factory() as sessions:
            await deliver(sessions, UUID(tenant), UUID(actor), UUID(event))

    asyncio.run(work())


CHECKS = text(
    """WITH batch AS (
 SELECT c.reward_id FROM referral_checks c JOIN referral_rewards r ON r.id=c.reward_id AND r.tenant_id=c.tenant_id
 WHERE r.state='pending' AND c.due_at<=now() AND r.due_at<=now()
 ORDER BY c.due_at,c.reward_id LIMIT 32 FOR UPDATE OF c SKIP LOCKED)
 UPDATE referral_checks c SET due_at=now()+interval '5 minutes' FROM batch
 WHERE batch.reward_id=c.reward_id RETURNING c.tenant_id,c.reward_id AS user_id,c.operation_id AS event_id,c.due_at"""
)
CHECK_RETRY = text(
    """UPDATE referral_checks SET due_at=now()+interval '30 seconds'
 WHERE tenant_id=:tenant_id AND reward_id=:user_id AND operation_id=:event_id AND due_at=:due_at"""
)


async def dispatch_probation(sessions=AsyncSessionLocal):
    return await dispatch_batch(sessions, CHECKS, CHECK_RETRY, run_probation, "referral_probation")


async def qualify(sessions, t, w, op):
    from app.core.referrals import audit

    async with sessions.begin() as db:
        args = dict(t=t, w=w, op=op)
        row = await one(
            db,
            """SELECT a.actor FROM referral_rewards r JOIN referral_checks c
          ON c.reward_id=r.id AND c.tenant_id=r.tenant_id
          JOIN referral_actions a ON a.tenant_id=c.tenant_id AND a.operation_id=c.operation_id AND a.reward_id=r.id
          JOIN referral_milestones m ON m.history_id=r.hire_event_id AND m.tenant_id=r.tenant_id
          JOIN referrals f ON f.id=r.referral_id AND f.tenant_id=r.tenant_id AND f.state='hired'
          JOIN applications p ON p.tenant_id=f.tenant_id AND p.id=f.application_id AND p.current_status='Hired'
          WHERE r.id=:w AND r.tenant_id=:t AND c.operation_id=:op AND r.state='pending'
          AND m.stage='hired' AND r.due_at<=clock_timestamp() AND a.action='confirm' AND a.created_at>=r.due_at
          FOR UPDATE OF r""",
            **args,
        )
        if not row:
            return
        args["u"] = row.actor
        valid = await db.scalar(
            text(
                """SELECT true FROM users WHERE id=:u AND tenant_id=:t AND is_active
             AND anonymized_at IS NULL AND role IN ('HR_Manager','Admin') FOR SHARE"""
            ),
            args,
        )
        if valid:
            await db.execute(
                text(
                    """UPDATE referral_rewards SET state='eligible',actor_id=:u,
              operation_id=gen_random_uuid() WHERE tenant_id=:t AND id=:w AND state='pending'"""
                ),
                args,
            )
        await db.execute(
            text("DELETE FROM referral_checks WHERE tenant_id=:t AND reward_id=:w AND operation_id=:op"), args
        )
        audit(db, t, row.actor, w, "eligible" if valid else "verification_revoked")


def run_probation(tenant: str, reward: str, event: str):
    async def work():
        async with worker_session_factory() as sessions:
            await qualify(sessions, UUID(tenant), UUID(reward), UUID(event))

    asyncio.run(work())


STAGES = {
    "eligible": "احراز شرایط پاداش",
    "approved": "تأیید پاداش",
    "paid": "ثبت پرداخت پاداش",
    "cancelled": "لغو پاداش",
    "applied": "ثبت درخواست",
    "interview": "مصاحبه",
    "offer": "پیشنهاد همکاری",
    "hired": "استخدام",
    "rejected": "پایان فرایند",
}
EARLIER = """NOT EXISTS(SELECT FROM referral_stream p JOIN referral_outbox b
 ON b.tenant_id=p.tenant_id AND b.event_id=p.event_id WHERE p.tenant_id=m.tenant_id
 AND p.referral_id=m.referral_id AND p.seq<m.seq AND b.channel=o.channel AND b.completed_at IS NULL)"""
PROGRESS = text(
    f"""WITH batch AS (
 SELECT o.id,r.employee_id FROM referral_outbox o JOIN referral_stream m
 ON m.event_id=o.event_id AND m.tenant_id=o.tenant_id
 JOIN referrals r ON r.id=m.referral_id AND r.tenant_id=m.tenant_id
 WHERE o.completed_at IS NULL AND o.outcome='queued' AND o.due_at<=now() AND {EARLIER}
 ORDER BY o.due_at,o.id LIMIT 32 FOR UPDATE OF o SKIP LOCKED)
 UPDATE referral_outbox o SET due_at=now()+interval '5 minutes'
 FROM batch WHERE o.id=batch.id RETURNING o.tenant_id,batch.employee_id AS user_id,o.id AS event_id,o.due_at"""
)
RESCHEDULE = text(
    """UPDATE referral_outbox SET due_at=now()+interval '30 seconds'
 WHERE tenant_id=:tenant_id AND id=:event_id AND due_at=:due_at AND outcome='queued'"""
)


async def dispatch_progress(sessions=AsyncSessionLocal):
    async with sessions.begin() as db:
        await db.execute(
            text(
                """UPDATE referral_outbox SET outcome='uncertain',completed_at=now()
          WHERE completed_at IS NULL AND outcome='sending' AND due_at<=now()"""
            )
        )
    return await dispatch_batch(sessions, PROGRESS, RESCHEDULE, run_progress, "referral_milestone")


async def progress(sessions, t, u, i):
    import smtplib

    args = dict(t=t, u=u, i=i)
    async with sessions.begin() as db:
        item = await one(
            db,
            f"""SELECT o.channel,o.attempts,m.stage,r.id,r.candidate_id,r.state,r.created_at
          FROM referral_outbox o JOIN referral_stream m ON m.tenant_id=o.tenant_id AND m.event_id=o.event_id
          JOIN referrals r ON r.tenant_id=m.tenant_id AND r.id=m.referral_id
          WHERE o.tenant_id=:t AND o.id=:i AND r.employee_id=:u AND o.outcome='queued'
            AND (o.retry_after IS NULL OR o.retry_after<=now())
            AND o.completed_at IS NULL AND {EARLIER} FOR UPDATE OF o""",
            **args,
        )
        if not item:
            return
        email = await db.scalar(
            text(
                """SELECT e.email FROM users e JOIN referral_grants g
            ON g.tenant_id=e.tenant_id AND g.user_id=e.id AND g.capability='employee'
            JOIN candidates c ON c.id=:c JOIN users a ON a.id=c.user_id
            WHERE e.id=:u AND e.tenant_id=:t AND e.is_active AND e.anonymized_at IS NULL
            AND a.data_consent_at IS NOT NULL AND a.is_active AND a.anonymized_at IS NULL
            AND g.revoked_at IS NULL AND g.created_at<=:at FOR SHARE OF g,e,a"""
            ),
            dict(args, c=item.candidate_id, at=item.created_at),
        )
        if not email or item.state == "void":
            await db.execute(
                text(
                    """UPDATE referral_outbox SET outcome='suppressed',completed_at=now()
                WHERE id=:i AND tenant_id=:t"""
                ),
                args,
            )
            return
        title = "به‌روزرسانی معرفی کارکنان"
        body = f"معرفی با شناسهٔ {str(item.id)[:8]} به مرحلهٔ «{STAGES[item.stage]}» رسید."
        if item.channel == "in_app":
            await db.execute(
                text(
                    """INSERT INTO notifications(id,user_id,title,content,is_read,category)
               VALUES(:i,:u,:title,:body,false,'referral')"""
                ),
                dict(args, title=title, body=body),
            )
            await db.execute(
                text(
                    """UPDATE referral_outbox SET outcome='sent',completed_at=now(),attempts=attempts+1
                WHERE id=:i AND tenant_id=:t"""
                ),
                args,
            )
            return
        args["lease"] = await db.scalar(
            text(
                """UPDATE referral_outbox SET outcome='sending',lease=gen_random_uuid(),
            attempts=attempts+1,due_at=clock_timestamp()+interval '5 minutes'
            WHERE id=:i AND tenant_id=:t RETURNING lease"""
            ),
            args,
        )
    try:
        await asyncio.to_thread(
            send_email,
            to_email=email,
            subject=title,
            text_body=body,
            html_body=f'<div dir="rtl">{html.escape(body)}</div>',
            message_id=f"<{i}@referrals.ats>",
        )
        result = "sent"
    except (smtplib.SMTPResponseException, smtplib.SMTPRecipientsRefused, ConnectionRefusedError) as error:
        if isinstance(error, smtplib.SMTPRecipientsRefused):
            code = error.recipients.get(email, (550,))[0]
        else:
            code = getattr(error, "smtp_code", 421)
        result = "queued" if 400 <= code < 500 and item.attempts < 4 else "failed"
    except Exception:
        result = "uncertain"
    async with sessions.begin() as db:
        await db.execute(
            text(
                """UPDATE referral_outbox SET outcome=:result,
          completed_at=CASE WHEN :result='queued' THEN NULL ELSE now() END,
          retry_after=now()+interval '30 seconds'*power(2,attempts-1),
          due_at=now()+interval '30 seconds'*power(2,attempts-1)
          WHERE id=:i AND tenant_id=:t AND outcome='sending' AND lease=:lease"""
            ),
            dict(args, result=result),
        )


def run_progress(tenant: str, actor: str, event: str):
    async def work():
        async with worker_session_factory() as sessions:
            await progress(sessions, UUID(tenant), UUID(actor), UUID(event))

    asyncio.run(work())

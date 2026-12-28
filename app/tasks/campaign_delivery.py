"""The SQL outbox owns retries. RQ only transports a revocable batch lease."""

import asyncio
import hashlib
import smtplib
import time
from uuid import UUID, uuid4

from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import text

from app.core import campaigns, invitations
from app.core.campaign_mail import message, origin
from app.core.config import settings
from app.core.email_service import send_email
from app.db.session import AsyncSessionLocal, worker_session_factory
from app.tasks.mentions import dispatch_batch

CLAIM = text(
    """WITH due AS (
    SELECT campaign_id FROM campaign_dispatch WHERE due_at<=now() AND available_at<=now()
    ORDER BY available_at,campaign_id LIMIT 32 FOR UPDATE SKIP LOCKED)
    UPDATE campaign_dispatch d SET lease=gen_random_uuid(),available_at=now()+interval '4 minutes'
    FROM due WHERE d.campaign_id=due.campaign_id RETURNING d.tenant_id,d.campaign_id AS user_id,d.lease AS event_id"""
)
RETRY = text(
    """UPDATE campaign_dispatch SET lease=NULL,available_at=now()+interval '15 seconds'
    WHERE lease=:event_id AND campaign_id=:user_id AND tenant_id=:tenant_id"""
)
SLOT = """
local t=redis.call('TIME')
local now=t[1]*1000000+t[2]
local next_at=tonumber(redis.call('GET',KEYS[1]) or '0')
if next_at>now then return next_at-now end
redis.call('SET',KEYS[1],string.format('%.0f',now+tonumber(ARGV[1])),'PX',math.ceil(ARGV[1]/1000)+1000)
return 0
"""


def validate_transport():
    origin(True)
    origin()
    if settings.ENVIRONMENT == "production":
        sender = settings.SMTP_FROM_EMAIL
        if sender.count("@") != 1 or sender.endswith(".local") or any(c in sender for c in "\r\n <>;,"):
            raise RuntimeError("invalid_campaign_sender")
        if not settings.SMTP_USE_TLS and (settings.SMTP_USERNAME or settings.SMTP_PASSWORD):
            raise RuntimeError("campaign_smtp_tls_required")


async def dispatch_campaigns(sessions=AsyncSessionLocal):
    if not settings.CAMPAIGN_DELIVERY:
        return 0
    validate_transport()
    async with sessions.begin() as db:
        await db.execute(
            text(
                """UPDATE campaign_recipients SET state='uncertain',failure='interrupted',
            updated_at=clock_timestamp() WHERE state='claimed' AND updated_at<now()-interval '4 minutes'"""
            )
        )
    return await dispatch_batch(sessions, CLAIM, RETRY, run, "campaign_delivery")


async def throttle(redis, deadline):
    provider = settings.CAMPAIGN_PROVIDER or settings.SMTP_HOST.lower()
    key = "campaign:smtp:" + hashlib.sha256(provider.encode()).hexdigest()
    while settings.CAMPAIGN_RATE > 0:
        delay = await redis.eval(SLOT, 1, key, max(1, round(1000000 / settings.CAMPAIGN_RATE)))
        if not delay:
            return True
        if time.monotonic() + delay / 1e6 > deadline:
            break
        await asyncio.sleep(delay / 1e6)
    return False


def outcome(exc):
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = [v[0] for v in exc.recipients.values()]
        return "retry" if codes and all(400 <= n < 500 for n in codes) else "failed"
    if isinstance(exc, smtplib.SMTPResponseException):
        if 400 <= exc.smtp_code < 500:
            return "retry"
        if 500 <= exc.smtp_code < 600:
            return "failed"
    if isinstance(exc, ConnectionRefusedError):
        return "retry"
    return "uncertain"


async def active(db, args):
    return await campaigns.row(
        db,
        """SELECT c.revision,c.state,c.approved_by,v.content FROM talent_campaigns c
        JOIN campaign_dispatch d ON d.campaign_id=c.id AND d.tenant_id=c.tenant_id AND d.revision=c.revision
        JOIN campaign_versions v ON v.campaign_id=c.id AND v.tenant_id=c.tenant_id AND v.version=c.version
        WHERE c.id=:c AND c.tenant_id=:t AND d.lease=:l AND d.due_at<=clock_timestamp()
        AND c.state IN ('scheduled','running') FOR UPDATE OF c""",
        **args,
    )


async def finish(db, args, state, failure=None):
    await db.execute(
        text(
            """UPDATE campaign_recipients SET state=:state,failure=:failure,
        accepted_at=CASE WHEN :state='sent' THEN clock_timestamp() ELSE accepted_at END,
        retry_at=CASE WHEN :state='pending' THEN clock_timestamp()+
            make_interval(secs=>least(3600,15*power(2,least(attempts,9)))) END,updated_at=clock_timestamp()
        WHERE tenant_id=:t AND campaign_id=:c AND id=:r AND attempt=:a AND state='claimed'"""
        ),
        dict(args, state=state, failure=failure),
    )


async def deliver(sessions, args):
    # Commit a fence before network I/O. A crash beyond it can only become uncertain.
    async with sessions.begin() as db:
        current = await active(db, args)
        if not current:
            return False
        if current["state"] == "scheduled":
            await db.execute(text("UPDATE talent_campaigns SET state='running',updated_at=now() WHERE id=:c"), args)
            await campaigns.audit(db, args["t"], None, args["c"], "running")
        rid = await db.scalar(
            text(
                """SELECT id FROM campaign_recipients WHERE tenant_id=:t AND campaign_id=:c
            AND state='pending' AND (retry_at IS NULL OR retry_at<=now()) ORDER BY retry_at NULLS FIRST,id
            LIMIT 1 FOR UPDATE SKIP LOCKED"""
            ),
            args,
        )
        if not rid:
            return False
        args = dict(args, r=rid, a=uuid4())
        await db.execute(
            text(
                """UPDATE campaign_recipients SET state='claimed',attempt=:a,attempts=attempts+1,
            updated_at=clock_timestamp() WHERE id=:r AND tenant_id=:t"""
            ),
            args,
        )
    async with sessions.begin() as db:
        current = await active(db, args)
        if not current:
            state = await db.scalar(
                text("SELECT state FROM talent_campaigns WHERE tenant_id=:t AND id=:c FOR UPDATE"), args
            )
            await finish(db, args, "cancelled" if state == "cancelled" else "pending")
            return False
        try:
            target = await campaigns.delivery_contract(db, args["t"], args["c"], current["revision"], rid)
        except HTTPException as error:
            if error.status_code not in (404, 409):
                raise
            target = None
        if not target or not await db.scalar(
            text(
                """SELECT 1 FROM users WHERE tenant_id=:t AND id=:u
                AND is_active AND role IN ('Admin','HR_Manager')"""
            ),
            dict(args, u=current["approved_by"]),
        ):
            await finish(db, args, "suppressed", "eligibility")
            return True
        job = current["content"]["audience"].get("job_id")
        grant = await campaigns.row(
            db,
            """SELECT g.address,g.tracking,r.attempts FROM campaign_recipients r
            JOIN campaign_permissions g ON g.id=r.permission_id AND g.tenant_id=r.tenant_id
            WHERE r.id=:r AND r.tenant_id=:t AND r.attempt=:a AND r.state='claimed'""",
            **args,
        )
        if not grant:
            return True
        invite = None
        if job and grant["tracking"]:
            invite = await db.scalar(
                text(
                    """SELECT id FROM job_invitations WHERE tenant_id=:t AND job_id=:j
                AND address=:key AND state='sent' AND expires_at>now() LIMIT 1"""
                ),
                dict(args, j=UUID(job), key=invitations.address_key(args["t"], target["email"])),
            )
        payload = message(target, args["a"], grant["address"], grant["tracking"], invite)
        await db.execute(
            text("UPDATE campaign_recipients SET invitation=:i,tracked=:track WHERE id=:r"),
            dict(args, i=invite, track=grant["tracking"]),
        )
        try:
            await asyncio.to_thread(
                send_email,
                to_email=payload["to_email"],
                subject=payload["subject"],
                html_body=payload["html_body"],
                text_body=payload["text_body"],
                message_id=payload["message_id"],
                unsubscribe=payload["unsubscribe"],
            )
        except Exception as exc:
            status = outcome(exc)
            if status == "retry":
                status = "pending" if grant["attempts"] < settings.CAMPAIGN_MAX_ATTEMPTS else "failed"
            await finish(db, args, status, type(exc).__name__)
        else:
            await finish(db, args, "sent")
    return True


async def batch(sessions, redis, t, c, lease):
    if not settings.CAMPAIGN_DELIVERY:
        return
    validate_transport()
    args = dict(t=t, c=c, l=uuid4())
    async with sessions.begin() as db:
        if not await db.scalar(
            text(
                """UPDATE campaign_dispatch SET lease=:l,available_at=now()+interval '4 minutes'
            WHERE tenant_id=:t AND campaign_id=:c AND lease=:old RETURNING 1"""
            ),
            dict(args, old=lease),
        ):
            return
    deadline = time.monotonic() + 100
    for _ in range(settings.CAMPAIGN_BATCH):
        if time.monotonic() > deadline or not await throttle(redis, deadline) or not await deliver(sessions, args):
            break
    async with sessions.begin() as db:
        if not await active(db, args):
            return
        if await db.scalar(
            text(
                """SELECT 1 FROM campaign_recipients WHERE tenant_id=:t AND campaign_id=:c
                AND state IN ('pending','claimed') LIMIT 1"""
            ),
            args,
        ):
            await db.execute(
                text(
                    """UPDATE campaign_dispatch SET lease=NULL,available_at=coalesce((
                SELECT min(coalesce(retry_at,now())) FROM campaign_recipients WHERE tenant_id=:t AND campaign_id=:c
                AND state='pending'),now()+interval '30 seconds') WHERE lease=:l"""
                ),
                args,
            )
        else:
            await db.execute(text("DELETE FROM campaign_dispatch WHERE lease=:l"), args)
            await db.execute(
                text(
                    """UPDATE talent_campaigns SET state='completed',revision=revision+1,
                updated_at=now() WHERE tenant_id=:t AND id=:c"""
                ),
                args,
            )
            await campaigns.audit(db, t, None, c, "completed")


def run(tenant: str, campaign: str, lease: str):
    async def work():
        async with (
            worker_session_factory(reuse_connection=True) as sessions,
            Redis.from_url(settings.REDIS_URL) as redis,
        ):
            await batch(sessions, redis, UUID(tenant), UUID(campaign), UUID(lease))

    asyncio.run(work())

"""تحویل پایدار منشن‌ها از تراکنش یادداشت به صف اعلان‌های موجود."""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from uuid import UUID

from sqlalchemy import text

from app.core.queue import enqueue_task
from app.core.tenancy import TenantContext, get_tenant_context, use_tenant_context
from app.db.session import AsyncSessionLocal, worker_session_factory

logger = logging.getLogger(__name__)

# تنها شناسه‌های مسیریابی از صندوق مشترک خوانده می‌شوند. هر پردازه سهم جداگانه می‌گیرد.
CLAIM = text(
    """
    WITH batch AS (
        SELECT mention_id FROM mention_outbox WHERE due_at <= now()
        ORDER BY due_at, mention_id LIMIT 32 FOR UPDATE SKIP LOCKED
    )
    UPDATE mention_outbox o SET due_at = now() + interval '5 minutes'
    FROM batch WHERE o.mention_id = batch.mention_id
    RETURNING o.mention_id AS event_id, o.tenant_id, o.user_id, o.due_at
"""
)


async def dispatch_once(sessions=AsyncSessionLocal) -> int:
    retry = text(
        """
        UPDATE mention_outbox SET due_at = now() + interval '30 seconds'
        WHERE mention_id=:event_id AND due_at=:due_at
    """
    )
    return await dispatch_batch(sessions, CLAIM, retry, deliver_mention, "candidate_mention")


async def dispatch_batch(sessions, claim, retry, handler, label: str) -> int:
    if not get_tenant_context().is_system:
        raise RuntimeError("system_dispatch_only")
    async with sessions.begin() as db:
        events = (await db.execute(claim)).mappings().all()

    async def publish(event):
        job = await enqueue_task(
            handler,
            str(event["tenant_id"]),
            str(event["user_id"]),
            str(event["event_id"]),
            description=label,
        )
        if job is None:
            async with sessions.begin() as db:
                await db.execute(retry, dict(event))

    for start in range(0, len(events), 4):
        await asyncio.gather(*(publish(e) for e in events[start : start + 4]))
    return len(events)


async def relay(dispatch=dispatch_once):
    while True:
        try:
            count = await dispatch()
        except Exception as error:
            logger.warning("dispatch_failed %s %s", dispatch.__name__, type(error).__name__)
            count = 0
        await asyncio.sleep(0.5 if count == 32 else 5)


@asynccontextmanager
async def mention_dispatcher():
    from app.tasks.consent import dispatch_consents
    from app.tasks.linkedin_import import dispatch_imports
    from app.tasks.recommendations import dispatch_recommendations
    from app.tasks.rediscovery import dispatch_matching

    from app.tasks.campaign_delivery import dispatch_campaigns
    from app.tasks.invitations import dispatch_invitations
    from app.tasks.referrals import dispatch_referrals, dispatch_progress, dispatch_probation

    handlers = (
        dispatch_once,
        dispatch_recommendations,
        dispatch_consents,
        dispatch_imports,
        dispatch_matching,
        dispatch_campaigns,
        dispatch_invitations,
        dispatch_referrals,
        dispatch_progress,
        dispatch_probation,
    )
    tasks = [asyncio.create_task(relay(fn)) for fn in handlers]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.gather(*tasks)


async def deliver(tenant: UUID, recipient: UUID, mention: UUID):
    # حذف رویداد و درج اعلان یک تراکنش‌اند. خطای پردازش رویداد را به صندوق برمی‌گرداند.
    with use_tenant_context(TenantContext("tenant", tenant, recipient)):
        async with worker_session_factory() as sessions, sessions.begin() as db:
            args = {"id": mention, "tenant": tenant, "recipient": recipient}
            claimed = await db.scalar(
                text(
                    """
                DELETE FROM mention_outbox WHERE mention_id=:id AND tenant_id=:tenant
                AND user_id=:recipient RETURNING mention_id
            """
                ),
                args,
            )
            if claimed is None:
                return
            # نقش و دسترسی فعلی گیرنده از RLS منشن و یادداشت خوانده می‌شود.
            await db.execute(
                text(
                    """
                INSERT INTO notifications(id,user_id,mention_id,category,title,content,is_read)
                SELECT gen_random_uuid(),m.user_id,m.id,'candidate_mention',:title,:body,false
                FROM candidate_note_mentions m
                JOIN candidate_notes n ON n.id=m.note_id AND n.tenant_id=m.tenant_id
                WHERE m.id=:id AND m.user_id=:recipient AND m.tenant_id=:tenant AND NOT n.is_private
                ON CONFLICT (mention_id) WHERE mention_id IS NOT NULL DO NOTHING
            """
                ),
                {
                    **args,
                    "title": "اشاره به شما در یادداشت داخلی",
                    "body": "یکی از همکاران در یادداشت مشترک یک کارجو به شما اشاره کرده است.",
                },
            )


def deliver_mention(tenant: str, recipient: str, mention: str):
    asyncio.run(deliver(UUID(tenant), UUID(recipient), UUID(mention)))

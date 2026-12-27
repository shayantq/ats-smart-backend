"""اعلان داخلی پیشنهادها با صف و سیاست تلاش مجدد مشترک CRM."""

import asyncio
from uuid import UUID

from sqlalchemy import text

from app.core.tenancy import TenantContext, use_tenant_context
from app.db.session import AsyncSessionLocal, worker_session_factory
from app.tasks.mentions import dispatch_batch

CLAIM = text(
    """
    WITH batch AS (
        SELECT id FROM recommendation_outbox WHERE due_at<=now()
        ORDER BY due_at,id LIMIT 32 FOR UPDATE SKIP LOCKED
    )
    UPDATE recommendation_outbox o SET due_at=now()+interval '5 minutes'
    FROM batch WHERE o.id=batch.id
    RETURNING o.id AS event_id,o.tenant_id,o.user_id,o.due_at
"""
)
RETRY = text(
    """UPDATE recommendation_outbox SET due_at=now()+interval '30 seconds'
              WHERE id=:event_id AND due_at=:due_at"""
)


async def dispatch_recommendations(sessions=AsyncSessionLocal):
    return await dispatch_batch(sessions, CLAIM, RETRY, deliver_recommendation, "talent_recommendation")


async def deliver(tenant: UUID, recipient: UUID, event_id: UUID):
    with use_tenant_context(TenantContext("tenant", tenant, recipient)):
        async with worker_session_factory() as sessions, sessions.begin() as db:
            # حذف رویداد و تحویل با یک دستور. نقش و وضعیت فعلی دوباره بررسی می‌شود.
            await db.execute(
                text(
                    """
                WITH claimed AS (
                    DELETE FROM recommendation_outbox WHERE id=:event AND tenant_id=:tenant
                        AND user_id=:recipient RETURNING recommendation_id,user_id,tenant_id
                )
                INSERT INTO notifications(id,user_id,recommendation_id,category,title,content,is_read)
                SELECT gen_random_uuid(),c.user_id,r.id,'talent_recommendation',:title,:body,false
                FROM claimed c JOIN talent_recommendations r
                    ON r.id=c.recommendation_id AND r.tenant_id=c.tenant_id
                WHERE r.status='pending'
                ON CONFLICT (recommendation_id,user_id) WHERE recommendation_id IS NOT NULL DO NOTHING
            """
                ),
                {
                    "event": event_id,
                    "tenant": tenant,
                    "recipient": recipient,
                    "title": "پیشنهاد جدید برای استخر استعداد",
                    "body": "یک پیشنهاد برای بررسی در فهرست پیشنهادهای استخر استعداد ثبت شد.",
                },
            )


def deliver_recommendation(tenant: str, recipient: str, event_id: str):
    asyncio.run(deliver(UUID(tenant), UUID(recipient), UUID(event_id)))

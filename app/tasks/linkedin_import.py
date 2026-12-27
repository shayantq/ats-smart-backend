"""صندوق کار پایدار و پردازش خارج از تراکنش، با کنترل شمارهٔ تلاش در زمان ثبت."""

import asyncio
import base64
import logging
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import text

from app.core.crypto import decrypt_text, encrypt_text
from app.core.linkedin_parser import parse, InvalidDocument
from app.core.sourcing import allowed
from app.core import candidate_identity as index
from app.core.candidate_merge import check
from app.core.tenancy import get_tenant_context
from app.db.session import AsyncSessionLocal, worker_session_factory
from app.tasks.mentions import dispatch_batch

logger = logging.getLogger(__name__)

CLAIM = text(
    """WITH batch AS (
    SELECT id FROM sourcing_imports WHERE due_at<=now() AND expires_at>now() AND attempts<3
    AND created_at>now()-interval '24 hours'
    ORDER BY due_at,id LIMIT 32 FOR UPDATE SKIP LOCKED)
    UPDATE sourcing_imports i SET due_at=now()+interval '5 minutes',
    state='queued',error_code=NULL
    FROM batch WHERE i.id=batch.id RETURNING i.id AS event_id,i.user_id,i.tenant_id,i.due_at"""
)
RETRY = text(
    """UPDATE sourcing_imports SET due_at=now()+interval '30 seconds'
    WHERE id=:event_id AND due_at=:due_at AND state IN ('queued','retrying')"""
)
CLEAN = text(
    """WITH expired AS (
    SELECT id FROM sourcing_imports WHERE fingerprint IS NOT NULL AND
    (expires_at<=now() OR (payload IS NOT NULL AND (created_at<=now()-interval '24 hours'
    OR (attempts>=3 AND due_at<=now())))) ORDER BY expires_at LIMIT 64 FOR UPDATE SKIP LOCKED
    )
    UPDATE sourcing_imports i SET state=CASE WHEN payload IS NULL THEN 'erased' ELSE 'failed' END,
    error_code=CASE WHEN payload IS NOT NULL THEN 'expired' END,payload=NULL,due_at=NULL,fingerprint=NULL
    FROM expired WHERE i.id=expired.id"""
)


async def dispatch_imports(sessions=AsyncSessionLocal):
    if not get_tenant_context().is_system:
        raise RuntimeError("system_dispatch_only")
    async with sessions.begin() as db:
        await db.execute(CLEAN)
    return await dispatch_batch(sessions, CLAIM, RETRY, run_import, "linkedin_import")


async def fail(db, args, reason):
    await db.execute(
        text(
            """UPDATE sourcing_imports SET state='failed',payload=NULL,due_at=NULL,
        fingerprint=NULL,error_code=:reason WHERE id=:id AND tenant_id=:t"""
        ),
        {**args, "reason": reason},
    )


async def process(sessions, tenant, user, job):
    if not get_tenant_context().is_system:
        raise RuntimeError("system_worker_only")
    args = dict(t=tenant, u=user, id=job)
    async with sessions.begin() as db:
        row = (
            (
                await db.execute(
                    text(
                        """UPDATE sourcing_imports SET state='processing',attempts=attempts+1,
            due_at=now()+interval '6 minutes',error_code=NULL WHERE id=:id AND tenant_id=:t AND user_id=:u
            AND state='queued' AND attempts<3 AND expires_at>now()
            AND created_at>now()-interval '24 hours'
            RETURNING payload,kind,pool_id,attempts"""
                    ),
                    args,
                )
            )
            .mappings()
            .one_or_none()
        )
        if not row:
            return
        args.update(p=row["pool_id"], attempt=row["attempts"])
        if not await allowed(db, args):
            return await fail(db, args, "unavailable")
    error = None
    result = None
    try:
        prefix = f"{tenant}:{row['pool_id']}:{job}:{row['kind']}:"
        raw = decrypt_text(row["payload"])
        if not raw or not raw.startswith(prefix):
            raise InvalidDocument()
        result = parse(row["kind"], base64.b64decode(raw[len(prefix) :], validate=True))
    except (InvalidDocument, ValidationError):
        error = "invalid_document"
    except Exception as exc:
        logger.warning("linkedin_processing_failed type=%s", type(exc).__name__)
        error = "processing_error"
    async with sessions.begin() as db:
        await index.lock(db, tenant)
        current = await db.scalar(
            text(
                """SELECT expires_at>clock_timestamp() FROM sourcing_imports
            WHERE id=:id AND tenant_id=:t AND user_id=:u AND state='processing' AND attempts=:attempt
            FOR UPDATE"""
            ),
            args,
        )
        if current is None:
            return
        if not current or not await allowed(db, args):
            return await fail(db, args, "unavailable")
        if error == "processing_error" and row["attempts"] < 3:
            await db.execute(
                text(
                    """UPDATE sourcing_imports SET state='retrying',error_code='processing_error',
                due_at=now()+interval '30 seconds'*attempts WHERE id=:id AND tenant_id=:t"""
                ),
                args,
            )
            return
        if error:
            return await fail(db, args, error)
        assert result is not None
        incoming = result.model_dump(mode="json")
        if await check(db, tenant, job, row["pool_id"], incoming):
            return
        owner = await db.scalar(
            text(
                """INSERT INTO sourced_candidates(tenant_id,pool_id,import_id,profile,indexed)
            VALUES(:t,:p,:id,:profile,true) RETURNING id"""
            ),
            {**args, "profile": encrypt_text(result.model_dump_json())},
        )
        await index.insert_keys(db, index.keys(tenant, owner, job, False, index.tokens(tenant, incoming), True))
        await db.execute(
            text(
                """UPDATE sourcing_imports SET payload=NULL,state='completed',due_at=NULL
            WHERE id=:id AND tenant_id=:t"""
            ),
            args,
        )


def run_import(tenant: str, user: str, job: str):
    async def work():
        async with worker_session_factory() as sessions:
            await process(sessions, UUID(tenant), UUID(user), UUID(job))

    asyncio.run(work())

"""ثبت اتمی کار و ورودی خصوصی. نقش عادی فقط فرادادهٔ وضعیت را می‌بیند."""

import base64
import hashlib
import json
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import text

from app.core.crypto import blind_index_token, decrypt_text, encrypt_text
from app.core import candidate_identity as index
from app.core.linkedin_parser import parse
from app.core.talent_pools import Actor, lock_pools, transaction
from app.core.tenancy import get_tenant_context, system_scope


def verify_actor(actor: Actor):
    ctx = get_tenant_context()
    if ctx.scope != "tenant" or ctx.tenant_id != actor.tenant or ctx.user_id != actor.user:
        raise HTTPException(403, "دسترسی سازمانی معتبر نیست.")


async def allowed(db, args):
    return await db.scalar(
        text(
            """SELECT true FROM users u JOIN talent_pools p ON p.tenant_id=u.tenant_id
        WHERE u.id=:u AND u.tenant_id=:t AND p.id=:p AND p.archived_at IS NULL AND u.is_active
        AND u.anonymized_at IS NULL AND u.role IN ('Admin','HR_Manager') FOR SHARE OF u,p"""
        ),
        args,
    )


async def submit(db, actor: Actor, pool: UUID, kind: str, data: bytes):
    from app.core.candidate_merge import check

    verify_actor(actor)
    digest = hashlib.sha256(data).hexdigest()
    args = dict(
        t=actor.tenant, u=actor.user, p=pool, k=kind, h=blind_index_token(f"{actor.tenant}:{pool}:{kind}:{digest}")
    )
    async with transaction(db):
        await lock_pools(db, actor, [pool])
        async with system_scope(db):
            if not await allowed(db, args):
                raise HTTPException(403, "دسترسی به استخر ممکن نیست.")
            await index.lock(db, actor.tenant)
            job = uuid4()
            raw = f"{actor.tenant}:{pool}:{job}:{kind}:" + base64.b64encode(data).decode("ascii")
            await db.execute(
                text(
                    """INSERT INTO sourcing_imports
                (id,tenant_id,user_id,pool_id,kind,fingerprint,payload,expires_at)
                VALUES(:id,:t,:u,:p,:k,:h,:payload,now()+make_interval(days=>coalesce(
                (SELECT invitation_days FROM pool_retention WHERE tenant_id=:t),1)))
                ON CONFLICT(tenant_id,pool_id,fingerprint) DO NOTHING"""
                ),
                {**args, "id": job, "payload": encrypt_text(raw)},
            )
            found = await db.scalar(
                text(
                    """SELECT id FROM sourcing_imports
                WHERE tenant_id=:t AND pool_id=:p AND fingerprint=:h FOR SHARE"""
                ),
                args,
            )
            if not found:
                raise HTTPException(409, "وضعیت ورود تغییر کرده است. دوباره تلاش کنید.")
            if found == job and kind in ("json", "api"):
                incoming = parse(kind, data, process_skills=False).model_dump(mode="json")
                await check(db, actor.tenant, job, pool, incoming)
        result = await status(db, actor, found)
        if kind in ("json", "api") and "conflict" in result:
            # فقط آنچه همین درخواست فرستاده است؛ نشانی و تلفن در پاسخ تکرار نمی‌شوند.
            supplied = json.loads(data)
            result["conflict"]["incoming"]["profile"] = {
                k: v for k, v in supplied.items() if k in ("full_name", "first_name", "last_name", "headline", "skills")
            }
        return result


SUMMARY = """SELECT i.id AS job_id,i.pool_id,i.kind,i.state,i.attempts,i.error_code,i.created_at,i.expires_at,
        s.id AS sourced_candidate_id, 'linkedin' AS source,jsonb_build_object('method',i.kind) AS source_metadata,
        s.consent_state,i.user_id=app_current_user_id() AND i.state IN ('queued','processing','retrying') AS can_cancel
        FROM sourcing_imports i LEFT JOIN sourced_candidates s ON s.import_id=i.id
        AND s.tenant_id=i.tenant_id AND s.pool_id=i.pool_id WHERE i.tenant_id=:t """


async def status(db, actor, job, *, details=True):
    from app.core.candidate_merge import describe, merged_status

    verify_actor(actor)
    row = (await db.execute(text(SUMMARY + "AND i.id=:id"), dict(t=actor.tenant, id=job))).mappings().one_or_none()
    if not row:
        raise HTTPException(404, "درخواست ورود پیدا نشد.")
    result = dict(row)
    if details and row["state"] == "completed":
        from app.core.candidate_merge import compact

        async with system_scope(db):
            args = dict(t=actor.tenant, u=actor.user, p=row["pool_id"], id=job)
            if await allowed(db, args):
                value = await db.scalar(
                    text(
                        """SELECT s.profile FROM sourced_candidates s
                JOIN sourcing_imports i ON i.id=s.import_id AND i.tenant_id=s.tenant_id
                WHERE s.tenant_id=:t AND s.import_id=:id AND i.state='completed'
                AND i.expires_at>clock_timestamp()"""
                    ),
                    args,
                )
                if value:
                    fields = compact(json.loads(decrypt_text(value) or "{}"))
                    result["preview"] = {
                        "fields": sorted(fields),
                        "counts": {k: len(v) for k, v in fields.items() if isinstance(v, list)},
                    }
    if details and row["state"] == "conflict":
        result["conflict"] = await describe(db, actor, job)
    if details and row["state"] == "merged":
        result["merge"] = await merged_status(db, actor, job)
    return result


async def erase(db, actor, job, *, pending_only=False):
    async with transaction(db):
        await status(db, actor, job, details=False)
        async with system_scope(db):
            await index.lock(db, actor.tenant)
            args = dict(t=actor.tenant, id=job, u=actor.user)
            if pending_only:
                state = await db.scalar(
                    text(
                        """SELECT state FROM sourcing_imports
                    WHERE tenant_id=:t AND id=:id AND user_id=:u FOR UPDATE"""
                    ),
                    args,
                )
                if state not in ("queued", "processing", "retrying", "erased"):
                    raise HTTPException(409, "کار پایان یافته یا متعلق به کاربر دیگری است.")
            await db.execute(
                text(
                    """UPDATE sourcing_imports SET state='erased',payload=NULL,due_at=NULL,
                fingerprint=NULL,error_code=NULL WHERE tenant_id=:t AND id=:id AND state<>'erased'"""
                ),
                args,
            )
            await db.execute(
                text(
                    """INSERT INTO audit(id,tenant_id,user_id,resource_id,action)
                VALUES(gen_random_uuid(),:t,:u,:id,'linkedin.import.remove_requested')"""
                ),
                args,
            )

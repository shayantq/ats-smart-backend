"""هر آگهی یک ردیف پایدار دارد. اجرای تکراری یا نسخهٔ منقضی نتیجه‌ای منتشر نمی‌کند."""

import asyncio
import json
from uuid import UUID

from sqlalchemy import text

from app.core.rediscovery import criteria, score_profile
from app.core.crypto import decrypt_text
from app.core.experience_analyzer import analyze_work_experience
from app.core.semantic_matching import facts, load_catalog, rerank
from app.core.tenancy import get_tenant_context
from app.db.session import AsyncSessionLocal, worker_session_factory
from app.tasks.mentions import dispatch_batch

CLAIM = text(
    """
    WITH batch AS (
        SELECT tenant_id,job_id FROM talent_matching_runs WHERE due_at<=now()
        ORDER BY due_at,job_id LIMIT 32 FOR UPDATE SKIP LOCKED)
    UPDATE talent_matching_runs r SET due_at=now()+interval '5 minutes'
    FROM batch b WHERE (r.tenant_id,r.job_id)=(b.tenant_id,b.job_id)
    RETURNING r.tenant_id,r.job_id AS user_id,r.revision AS event_id,r.due_at"""
)
RETRY = text(
    """
    UPDATE talent_matching_runs SET due_at=now()+interval '30 seconds'
    WHERE tenant_id=:tenant_id AND job_id=:user_id AND revision=:event_id AND due_at=:due_at"""
)
JOB = text(
    """
    SELECT j.title,j.skills_required,j.description,j.required_seniority
    FROM jobs j JOIN talent_matching_runs r ON (r.tenant_id,r.job_id)=(j.tenant_id,j.id)
    WHERE j.tenant_id=:t AND j.id=:j AND j.status='Active' AND r.revision=:v AND r.due_at IS NOT NULL"""
)
ELIGIBLE = """
    FROM matching_eligible e WHERE e.tenant_id=:t AND NOT EXISTS (
        SELECT FROM applications a WHERE a.tenant_id=:t AND a.job_id=:j AND a.candidate_id=e.candidate_id)
"""
PROFILES = text(
    "SELECT e.*,NULL::text AS profile "
    + ELIGIBLE
    + """
    UNION ALL SELECT tenant_id,id,id,NULL,NULL,profile FROM matching_sources WHERE tenant_id=:t"""
).execution_options(yield_per=256)
SAVE_SOURCE = text(
    """INSERT INTO job_talent_suggestions(tenant_id,job_id,revision,sourced_id,rank,score,evidence)
    SELECT :t,:j,:v,id,:rank,:score,CAST(:evidence AS jsonb) FROM matching_sources
    WHERE tenant_id=:t AND id=:c"""
)


def source_profile(ciphertext):
    return profile_fields(json.loads(decrypt_text(ciphertext) or "{}"))


def profile_fields(profile):
    work = analyze_work_experience(profile.get("experience") or [])
    return dict(
        skills=profile.get("skills"),
        skill_analysis=dict(
            skills=profile.get("recognized_skills"),
            experience_entries=work["entries"],
            total_experience_years=work["total_experience_years"],
        ),
    )


SAVE = text(
    """
    INSERT INTO job_talent_suggestions(tenant_id,job_id,revision,candidate_id,member_id,rank,score,evidence)
    SELECT :t,:j,:v,e.candidate_id,e.member_id,:rank,:score,CAST(:evidence AS jsonb)
    """
    + ELIGIBLE
    + " AND e.member_id=:m AND e.candidate_id=:c"
)


async def dispatch_matching(sessions=AsyncSessionLocal):
    return await dispatch_batch(sessions, CLAIM, RETRY, run_matching, "talent_matching")


async def recalculate(db, tenant, job):
    """جایگزینی اتمی نسخهٔ آگهی فعال در تراکنش داخلی."""
    if not get_tenant_context().is_system:
        raise PermissionError("system_only")
    args = dict(t=tenant, j=job)
    if not await db.scalar(
        text(
            """SELECT id FROM jobs WHERE tenant_id=:t AND id=:j
        AND status='Active' FOR UPDATE"""
        ),
        args,
    ):
        return None
    await db.execute(text("DELETE FROM talent_matching_runs WHERE tenant_id=:t AND job_id=:j"), args)
    return await db.scalar(
        text(
            """INSERT INTO talent_matching_runs(tenant_id,job_id)
        VALUES(:t,:j) RETURNING revision"""
        ),
        args,
    )


async def top_profiles(db, args, job):
    # تنها در حضور نقشهٔ معتبر، فهرست اولیهٔ بزرگ‌تر را بازرتبه‌بندی می‌کنیم.
    best = {}
    requirements = criteria(job)
    catalog = await load_catalog() if requirements[0] else None
    limit = 50 if catalog else 20
    applied = set(
        await db.scalars(
            text(
                """SELECT lower(trim(u.email)) FROM applications a
        JOIN candidates c ON c.id=a.candidate_id JOIN users u ON u.id=c.user_id
        WHERE a.tenant_id=:t AND a.job_id=:j"""
            ),
            args,
        )
    )
    rows = await db.stream(PROFILES, args)
    try:
        async for row in rows.mappings():
            sourced = row["profile"] is not None
            if sourced:
                data = json.loads(decrypt_text(row["profile"]) or "{}")
                address = data.get("email")
                if isinstance(address, str) and address.strip().lower() in applied:
                    continue
                profile = profile_fields(data)
            else:
                profile = row
            result = score_profile(requirements, profile)
            if result is None:
                continue
            score, evidence = result
            evidence["origin"] = "sourced" if sourced else "registered"
            person = row["candidate_id"]
            key = (-score, person, row["member_id"])
            if person not in best or key < best[person][0]:
                best[person] = key, evidence, profile if catalog else None
                if len(best) > limit:
                    del best[max(best, key=lambda p: best[p][0])]
    finally:
        await rows.close()
    if catalog:
        return rerank([(key, ev, facts(row)) for key, ev, row in best.values()], requirements, catalog)
    return sorted((key, ev) for key, ev, _ in best.values())


async def process(sessions, tenant, job_id, revision):
    if not get_tenant_context().is_system:
        raise PermissionError("system_only")
    args = dict(t=tenant, j=job_id, v=revision)
    async with sessions.begin() as db:
        if not await db.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"), dict(key="rediscovery:" + str(revision))
        ):
            return
        job = (await db.execute(JOB, args)).mappings().one_or_none()
        if job is None:
            return
        best = await top_profiles(db, args, job)
        # قفل نسخه فقط هنگام انتشار گرفته می‌شود تا ویرایش آگهی حین محاسبه منتظر نماند.
        if not await db.scalar(
            text(
                """UPDATE talent_matching_runs SET due_at=NULL,completed_at=clock_timestamp()
            WHERE tenant_id=:t AND job_id=:j AND revision=:v AND due_at IS NOT NULL RETURNING true"""
            ),
            args,
        ):
            return
        for rank, ((negative, candidate, member), evidence) in enumerate(best, 1):
            await db.execute(
                SAVE_SOURCE if evidence["origin"] == "sourced" else SAVE,
                dict(
                    args,
                    c=candidate,
                    m=member,
                    rank=rank,
                    score=-negative,
                    evidence=json.dumps(evidence, ensure_ascii=False),
                ),
            )


async def execute(tenant, job, revision):
    async with worker_session_factory() as sessions:
        try:
            await process(sessions, tenant, job, revision)
        except Exception:
            async with sessions.begin() as db:
                await db.execute(
                    text(
                        """UPDATE talent_matching_runs SET attempts=attempts+1,
                    due_at=now()+interval '1 minute'*power(2,least(attempts,6))
                    WHERE tenant_id=:t AND job_id=:j AND revision=:v AND due_at IS NOT NULL"""
                    ),
                    dict(t=tenant, j=job, v=revision),
                )
            raise RuntimeError("talent_matching_failed") from None


def run_matching(tenant: str, job: str, revision: str):
    asyncio.run(execute(UUID(tenant), UUID(job), UUID(revision)))

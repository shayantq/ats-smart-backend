from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from app.core import invitations as service
from app.core.deps import require_roles
from app.core.rediscovery import suggestions
from app.tasks.rediscovery import recalculate
from app.core.talent_pools import transaction
from app.core.tenancy import system_scope
from app.models import User
from app.routers.talent_pools import DB, Manager

router = APIRouter(tags=["دعوت شغلی"])


class Invite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_id: UUID | None = None
    sourced_id: UUID | None = None
    revision: UUID


STATUS = """SELECT id,candidate_id,sourced_id,revision,created_at,expires_at,
    CASE WHEN state IN ('accepted','rejected','blocked','failed') THEN state
        WHEN expires_at<=now() THEN 'expired'
        WHEN revision IS DISTINCT FROM :v THEN 'invalid' ELSE state END AS state
    FROM job_invitations WHERE tenant_id=:t AND job_id=:j """


@router.get("/jobs/{job_id}/suggested-talent/")
async def ranked(job_id: UUID, actor: Manager, db: DB):
    async with transaction(db):
        async with system_scope(db):
            job = await service.live_job(db, actor.tenant, job_id)
        if not job:
            raise HTTPException(404, "آگهی فعال پیدا نشد.")
        items = await suggestions(db, job_id)
        output = []
        # نشانی پرونده فقط در نشست محدود مدیر و برای همان عضویت رتبه‌بندی‌شده خوانده می‌شود.
        links = {}
        if items:
            rows = await db.execute(
                text(
                    """SELECT m.id, p.id AS pool_id, p.name
                    FROM talent_pool_members m JOIN talent_pools p
                      ON (m.tenant_id,m.pool_id)=(p.tenant_id,p.id)
                    WHERE m.tenant_id=:t AND m.id=ANY(CAST(:members AS uuid[]))
                      AND m.removed_at IS NULL AND p.archived_at IS NULL
                    UNION ALL
                    SELECT s.id,p.id,p.name FROM sourced_candidates s JOIN talent_pools p
                      ON (s.tenant_id,s.pool_id)=(p.tenant_id,p.id)
                    WHERE s.tenant_id=:t AND s.id=ANY(CAST(:sources AS uuid[])) AND p.archived_at IS NULL"""
                ),
                dict(
                    t=actor.tenant,
                    members=[i.member_id for i in items if i.member_id],
                    sources=[i.sourced_id for i in items if i.sourced_id],
                ),
            )
            links = {r.id: dict(id=r.id, pool_id=r.pool_id, name=r.name) for r in rows}
        async with system_scope(db):
            args = dict(t=actor.tenant, j=job_id, v=job.revision)
            history = (await db.execute(text(STATUS + " ORDER BY created_at DESC LIMIT 100"), args)).mappings().all()
            for item in items:
                target = await service.contact(db, actor.tenant, job_id, item)
                if not target:
                    continue
                last = next(
                    (x for x in history if (x.candidate_id, x.sourced_id) == (item.candidate_id, item.sourced_id)), None
                )
                output.append(
                    dict(
                        candidate_id=item.candidate_id,
                        sourced_id=item.sourced_id,
                        name=target[0],
                        rank=item.rank,
                        membership=links.get(item.sourced_id or item.member_id),
                        score=item.score,
                        transferable_skills=item.evidence.get("transferable_skills", []),
                        evidence=item.evidence,
                        invitation=last,
                        can_invite=bool(target[1] and (not last or last.state in ("invalid", "expired", "failed"))),
                    )
                )
        status = (
            "ready"
            if job.completed_at
            else "not_started" if not job.revision else "retrying" if job.attempts else "processing"
        )
        return dict(
            status=status, revision=job.revision, completed_at=job.completed_at, items=output, invitations=history
        )


@router.post("/jobs/{job_id}/suggested-talent/start/", status_code=202)
async def start(job_id: UUID, actor: Manager, db: DB):
    async with transaction(db), system_scope(db):
        locked = await service.one(
            db,
            "SELECT id FROM jobs WHERE tenant_id=:t AND id=:j AND status='Active' FOR UPDATE",
            t=actor.tenant,
            j=job_id,
        )
        if not locked:
            raise HTTPException(404, "آگهی فعال پیدا نشد.")
        job = await service.live_job(db, actor.tenant, job_id)
        if not job or job.revision:
            raise service.invalid()
        return dict(revision=await recalculate(db, actor.tenant, job_id))


@router.post("/jobs/{job_id}/invite-candidate/", status_code=202)
async def send(job_id: UUID, payload: Invite, actor: Manager, db: DB):
    if bool(payload.candidate_id) == bool(payload.sourced_id):
        raise HTTPException(422, "یک کارجو انتخاب کنید.")
    async with transaction(db), system_scope(db):
        return await service.invite(db, actor, job_id, payload)


@router.get("/jobs/{job_id}/invitations/{invitation_id}/")
async def status(job_id: UUID, invitation_id: UUID, actor: Manager, db: DB):
    async with transaction(db), system_scope(db):
        job = await service.live_job(db, actor.tenant, job_id)
        row = await service.one(
            db, STATUS + " AND id=:i", t=actor.tenant, j=job_id, v=job.revision if job else None, i=invitation_id
        )
        if not row:
            raise HTTPException(404, "دعوت پیدا نشد.")
        return dict(row._mapping)


@router.post("/job-invitations/{action}/")
async def decide(
    action: Literal["review", "accept", "reject", "block"],
    request: Request,
    response: Response,
    db: DB,
    user: Annotated[User, Depends(require_roles("Candidate"))],
):
    response.headers["Cache-Control"] = "private, no-store"
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 128 or not chunk.isascii():
            raise service.invalid()
        body.extend(chunk)
    async with transaction(db), system_scope(db):
        return await service.respond(db, user, body.decode("ascii"), action, request.headers.get("X-Referral-Code"))

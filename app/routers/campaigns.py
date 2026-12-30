from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text

from app.core import campaigns as service
from app.core.config import settings
from app.core.redis_client import get_redis_client
from app.core.talent_pools import transaction
from app.core.tenancy import system_scope
from app.genai.campaigns import generate
from app.routers.talent_pools import DB, Manager
from app.schemas.campaigns import Draft, Edit, Idea, Segment, Transition, render

router = APIRouter(prefix="/campaigns", tags=["کمپین‌های جذب"])


@router.post("/generate/")
async def compose(idea: Idea, actor: Manager):
    return await generate(idea, actor, get_redis_client())


@router.post("/audience/")
async def count_audience(data: Segment, actor: Manager, db: DB):
    async with transaction(db), system_scope(db):
        await service.context(db, actor.tenant, data)
        return await service.audience(db, actor.tenant, data)


@router.post("/preview/")
async def preview(data: Draft, actor: Manager, db: DB):
    async with transaction(db), system_scope(db):
        org, title = await service.context(db, actor.tenant, data.audience)
        counts = await service.audience(db, actor.tenant, data.audience)
        return dict(**render(data, "نام نمونه", org, title), audience=counts)


@router.post("/", status_code=201)
async def create(data: Draft, actor: Manager, db: DB):
    async with transaction(db), system_scope(db):
        return await service.save(db, actor, data)


@router.get("/")
async def listing(
    actor: Manager,
    db: DB,
    cursor: UUID | None = None,
    limit: int = Query(25, ge=1, le=100),
    search: str = Query("", max_length=160),
    status: str = Query("", max_length=32),
):
    condition = (
        """ AND (c.created_at,c.id)<(SELECT created_at,id FROM talent_campaigns
        WHERE tenant_id=:t AND id=:cursor)"""
        if cursor
        else ""
    )
    rows = (
        (
            await db.execute(
                text(
                    service.BASE
                    + condition
                    + """ AND (:status='' OR c.state=:status)
                 AND (:search='' OR strpos(lower(v.content->>'name'),lower(:search))>0
                 OR strpos(lower(v.content->>'subject'),lower(:search))>0)
                 ORDER BY c.created_at DESC,c.id DESC LIMIT :n"""
                ),
                dict(t=actor.tenant, cursor=cursor, n=limit + 1, status=status, search=search.strip()),
            )
        )
        .mappings()
        .all()
    )
    return dict(items=rows[:limit], next=rows[limit - 1]["id"] if len(rows) > limit else None)


@router.get("/sources/")
async def sources(actor: Manager, db: DB):
    async with system_scope(db):
        return (
            await db.scalars(
                text(
                    """SELECT source FROM talent_pool_members
            WHERE tenant_id=:t AND removed_at IS NULL
            UNION SELECT source FROM sourced_candidates WHERE tenant_id=:t AND indexed
            ORDER BY source"""
                ),
                dict(t=actor.tenant),
            )
        ).all()


@router.get("/{campaign}/")
async def detail(campaign: UUID, actor: Manager, db: DB):
    return await service.get(db, actor.tenant, campaign)


@router.get("/{campaign}/versions/")
async def versions(campaign: UUID, actor: Manager, db: DB):
    await service.get(db, actor.tenant, campaign)
    return (
        (
            await db.execute(
                text(
                    """SELECT version,content,created_at FROM campaign_versions
        WHERE tenant_id=:t AND campaign_id=:c ORDER BY version DESC"""
                ),
                dict(t=actor.tenant, c=campaign),
            )
        )
        .mappings()
        .all()
    )


@router.put("/{campaign}/")
async def edit(campaign: UUID, data: Edit, actor: Manager, db: DB):
    async with transaction(db), system_scope(db):
        return await service.save(db, actor, data, campaign)


@router.get("/{campaign}/statistics/")
async def statistics(campaign: UUID, actor: Manager, db: DB):
    current = await service.get(db, actor.tenant, campaign)
    async with system_scope(db):
        rows = (
            (
                await db.execute(
                    text(
                        """SELECT kind,state,count(*) AS total FROM campaign_recipients
            WHERE tenant_id=:t AND campaign_id=:c GROUP BY kind,state"""
                    ),
                    dict(t=actor.tenant, c=campaign),
                )
            )
            .mappings()
            .all()
        )
        args = dict(t=actor.tenant, c=campaign)
        metrics = await service.row(
            db,
            """SELECT count(r.accepted_at) AS accepted,count(r.delivered_at) AS delivered,
            count(r.invitation) FILTER(WHERE r.accepted_at IS NOT NULL OR a.id IS NOT NULL) AS invited,
            count(*) FILTER(WHERE r.state='pending' AND c.state='scheduled' AND c.scheduled_at>now()) AS scheduled,
            count(*) FILTER(WHERE r.state='pending') AS pending,
            count(*) FILTER(WHERE r.tracked AND r.accepted_at IS NOT NULL) AS trackable,
            count(a.id) AS applied,count(a.id) FILTER(WHERE a.current_status='Hired') AS hired
            FROM campaign_recipients r JOIN talent_campaigns c ON c.tenant_id=r.tenant_id AND c.id=r.campaign_id
            LEFT JOIN job_invitations i ON i.id=r.invitation AND i.tenant_id=r.tenant_id
            AND i.state='accepted' LEFT JOIN applications a ON a.id=i.application_id AND a.tenant_id=i.tenant_id
            AND a.source_metadata->>'campaign_recipient'=r.id::text
            WHERE r.tenant_id=:t AND r.campaign_id=:c""",
            **args,
        )
        trend = (
            (
                await db.execute(
                    text(
                        """SELECT kind,date(occurred_at AT TIME ZONE 'Asia/Tehran') AS day,
            count(*) AS total,count(DISTINCT recipient) AS people FROM campaign_events
            WHERE tenant_id=:t AND campaign_id=:c GROUP BY GROUPING SETS ((kind,day),(kind)) ORDER BY day DESC"""
                    ),
                    args,
                )
            )
            .mappings()
            .all()
        )
        return dict(
            state=current["state"],
            total=sum(x["total"] for x in rows),
            groups=rows,
            metrics=metrics,
            trend=trend,
            enabled=settings.CAMPAIGN_DELIVERY,
        )


@router.get("/{campaign}/recipients/")
async def recipients(
    campaign: UUID,
    actor: Manager,
    db: DB,
    cursor: UUID | None = None,
    limit: int = Query(25, ge=1, le=100),
    status: str = "",
    engagement: Literal["", "open", "click", "unsubscribe", "bounce", "delivered"] = "",
):
    await service.get(db, actor.tenant, campaign)
    async with system_scope(db):
        rows = (
            (
                await db.execute(
                    text(
                        """SELECT r.id,r.kind,r.source,r.state,r.updated_at,r.attempts,r.accepted_at,r.delivered_at,
          (SELECT jsonb_object_agg(kind,n) FROM (SELECT e.kind,count(*) n FROM campaign_events e
            WHERE e.tenant_id=:t AND e.campaign_id=:c AND e.recipient=r.id GROUP BY e.kind) counts) events
          FROM campaign_recipients r WHERE r.tenant_id=:t AND r.campaign_id=:c
          AND (CAST(:cursor AS uuid) IS NULL OR r.id>:cursor) AND (:status='' OR r.state=:status)
          AND (:event='' OR EXISTS(SELECT FROM campaign_events e WHERE e.tenant_id=:t AND e.campaign_id=:c
            AND e.recipient=r.id AND e.kind=:event)) ORDER BY r.id LIMIT :n"""
                    ),
                    dict(t=actor.tenant, c=campaign, cursor=cursor, n=limit + 1, status=status, event=engagement),
                )
            )
            .mappings()
            .all()
        )
        return dict(items=rows[:limit], next=rows[limit - 1]["id"] if len(rows) > limit else None)


@router.post("/{campaign}/{action}/")
async def act(
    campaign: UUID,
    action: Literal["approve", "schedule", "pause", "resume", "cancel"],
    data: Transition,
    actor: Manager,
    db: DB,
):
    if data.scheduled_at and action != "schedule":
        raise HTTPException(422, "زمان فقط هنگام زمان‌بندی قابل تغییر است.")
    async with transaction(db), system_scope(db):
        return await service.transition(db, actor, campaign, action, data)

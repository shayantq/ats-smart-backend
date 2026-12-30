"""مدیریت استخر استعداد و عضویت کارجویان."""

import hashlib
import hmac
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.pool_directory import counts, directory, MEMBERS
from sqlalchemy import text
from app.core.deps import require_roles
from app.core.pagination import CursorParams, paginate_by_cursor
from app.core.talent_pools import Actor, active, change_members, pool_row, transaction
from app.core.tenancy import get_tenant_context
from app.db.session import get_db
from app.models import TalentPool, TalentPoolMember as Member, User
from app.schemas.talent_pools import (
    BulkAdd,
    BulkMove,
    BulkRemove,
    ChangeResult,
    DirectoryPage,
    DirectoryQuery,
    Filters,
    MemberAdd,
    MemberFilters,
    MemberView,
    Page,
    PoolCreate,
    PoolFilters,
    PoolPatch,
    PoolView,
)

router = APIRouter(tags=["استخر استعداد"])
DB = Annotated[AsyncSession, Depends(get_db)]


async def manager(response: Response, user: User = Depends(require_roles("Admin", "HR_Manager"))) -> Actor:
    response.headers["Cache-Control"] = "private, no-store"
    context = get_tenant_context()
    if (
        context.scope != "tenant"
        or not context.tenant_id
        or context.tenant_id != user.tenant_id
        or context.user_id != user.id
        or not user.is_active
    ):
        raise HTTPException(403, "دسترسی سازمانی معتبر لازم است.")
    return Actor(context.tenant_id, user.id)


Manager = Annotated[Actor, Depends(manager)]


async def page(db: AsyncSession, actor: Actor, filters: Filters, query, sort, key, pool_id: UUID | None = None):
    # نشانگر مشترک پروژه را به سازمان، فهرست و فیلترهای پایدار همین درخواست متصل می‌کنیم.
    shape = filters.model_dump_json(exclude={"cursor", "limit", "direction"})
    prefix = f"talent-v2:{actor.tenant}:{actor.user}:{type(filters).__name__}:{pool_id}:{shape}:"

    def signed(value: str | None):
        if not value:
            return None
        signature = hmac.new(settings.SECRET_KEY.encode(), (prefix + value).encode(), hashlib.sha256).hexdigest()
        return f"{value}.{signature}"

    cursor = None
    if filters.cursor:
        cursor = filters.cursor.partition(".")[0]
        if not cursor or not filters.cursor.isascii() or not hmac.compare_digest(signed(cursor) or "", filters.cursor):
            raise HTTPException(400, "نشانگر صفحه نامعتبر است.")
    if filters.since:
        query = query.where(sort >= filters.since)
    if filters.until:
        query = query.where(sort < filters.until)
    result = await paginate_by_cursor(
        db, query, sort_column=sort, id_column=key, params=CursorParams(cursor, filters.direction, filters.limit)
    )
    return dict(
        items=result.items,
        next_cursor=signed(result.next_cursor),
        previous_cursor=signed(result.previous_cursor),
        has_next=result.has_next,
        has_previous=result.has_previous,
    )


@router.get("/", response_model=Page[PoolView])
async def list_pools(db: DB, actor: Manager, filters: Annotated[PoolFilters, Query()]):
    query = select(TalentPool).where(TalentPool.tenant_id == actor.tenant)
    if filters.status == "active":
        query = query.where(TalentPool.archived_at.is_(None))
    elif filters.status == "archived":
        query = query.where(TalentPool.archived_at.is_not(None))
    if filters.name:
        query = query.where(TalentPool.name.icontains(filters.name, autoescape=True))
    result = await page(db, actor, filters, query, TalentPool.created_at, TalentPool.id)
    result["items"] = await views(db, actor, result["items"])
    return result


async def views(db, actor, rows):
    totals = await counts(db, actor, [r.id for r in rows]) if rows else {}
    return [PoolView.model_validate(r).model_copy(update={"member_count": totals.get(r.id, 0)}) for r in rows]


@router.post("/{pool_id}/directory/", response_model=DirectoryPage)
async def search_members(pool_id: UUID, db: DB, actor: Manager, data: DirectoryQuery):
    active(await pool_row(db, actor, pool_id))
    return await directory(db, actor, pool_id, data)


@router.get("/{pool_id}/sources/", response_model=list[str])
async def pool_sources(pool_id: UUID, db: DB, actor: Manager):
    active(await pool_row(db, actor, pool_id))
    return (
        await db.scalars(
            text(f"SELECT DISTINCT source FROM ({MEMBERS}) d WHERE pool_id=:p ORDER BY source"),
            dict(t=actor.tenant, p=pool_id),
        )
    ).all()


@router.post("/", response_model=PoolView, status_code=201)
async def create_pool(db: DB, actor: Manager, data: PoolCreate):
    async with transaction(db):
        pool = TalentPool(**data.model_dump(), tenant_id=actor.tenant, created_by=actor.user)
        db.add(pool)
        await db.flush()
        return PoolView.model_validate(pool)


@router.get("/{pool_id}/", response_model=PoolView)
async def get_pool(pool_id: UUID, db: DB, actor: Manager):
    return (await views(db, actor, [await pool_row(db, actor, pool_id)]))[0]


@router.patch("/{pool_id}/", response_model=PoolView)
async def patch_pool(pool_id: UUID, db: DB, actor: Manager, data: PoolPatch):
    async with transaction(db):
        pool = await pool_row(db, actor, pool_id, lock=True)
        active(pool)
        for key, value in data.model_dump(exclude_unset=True).items():
            if getattr(pool, key) != value:
                setattr(pool, key, value)
        if db.is_modified(pool):
            await db.flush()
            await db.refresh(pool)
        return (await views(db, actor, [pool]))[0]


@router.delete("/{pool_id}/", status_code=204)
async def archive_pool(pool_id: UUID, db: DB, actor: Manager):
    """بایگانی بدون حذف تاریخچه. تکرار درخواست تغییری ایجاد نمی‌کند."""
    async with transaction(db):
        pool = await pool_row(db, actor, pool_id, lock=True)
        if pool.archived_at is None:
            pool.archived_at = await db.scalar(select(func.clock_timestamp()))


@router.get("/{pool_id}/members/", response_model=Page[MemberView])
async def list_members(pool_id: UUID, db: DB, actor: Manager, filters: Annotated[MemberFilters, Query()]):
    active(await pool_row(db, actor, pool_id))
    query = select(Member).where(
        Member.tenant_id == actor.tenant, Member.pool_id == pool_id, Member.removed_at.is_(None)
    )
    for field in ("candidate_id", "application_id", "added_by", "source"):
        value = getattr(filters, field)
        if value is not None:
            query = query.where(getattr(Member, field) == value)
    if filters.consent == "valid":
        query = query.where(
            Member.consent_state.in_(("granted", "expiring")), Member.consent_expires_at > func.statement_timestamp()
        )
    elif filters.consent == "pending":
        query = query.where(Member.consent_state == "pending")
    elif filters.consent == "expired":
        query = query.where(Member.consent_expires_at <= func.now())
    return await page(db, actor, filters, query, Member.added_at, Member.id, pool_id)


@router.post("/{pool_id}/members/", response_model=MemberView, status_code=201)
async def add_member(pool_id: UUID, db: DB, actor: Manager, data: MemberAdd):
    return await change_members(db, actor, pool_id, BulkAdd(operation="add", members=[data]), single=True)


@router.delete("/{pool_id}/members/{candidate_id}/", status_code=204)
async def remove_member(pool_id: UUID, candidate_id: UUID, db: DB, actor: Manager):
    await change_members(db, actor, pool_id, BulkRemove(operation="remove", candidate_ids=[candidate_id]), single=True)


@router.post("/{pool_id}/members/bulk/", response_model=ChangeResult)
async def bulk_members(
    pool_id: UUID,
    db: DB,
    actor: Manager,
    data: Annotated[BulkAdd | BulkRemove | BulkMove, Body(discriminator="operation")],
):
    """تغییر اتمی حداکثر ۲۰۰ عضویت. مبدأ انتقال همیشه استخر مسیر است."""
    return await change_members(db, actor, pool_id, data)

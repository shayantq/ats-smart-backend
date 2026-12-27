"""پیشنهاد استخر استعداد پس از رد شدن درخواست استخدام."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.talent_pools import apply_members, transaction
from app.models import TalentRecommendation as Recommendation, TalentThreshold, User
from app.routers.talent_pools import DB, Manager, page
from app.schemas.recommendations import (
    Enrollment,
    RecommendationFilters,
    RecommendationView,
    ThresholdInput,
    ThresholdView,
)
from app.schemas.talent_pools import BulkAdd, MemberAdd, MemberView, Page

router = APIRouter(tags=["پیشنهادهای استخر استعداد"])


@router.get("/threshold/", response_model=ThresholdView)
async def read_threshold(db: DB, actor: Manager):
    """بدون آستانه فقط مرحلهٔ مصاحبه ملاک است. امتیاز باید از آستانه بیشتر باشد."""
    value = await db.scalar(select(TalentThreshold.threshold).where(TalentThreshold.tenant_id == actor.tenant))
    return ThresholdView(threshold=value, stage_only=value is None)


@router.put("/threshold/", response_model=ThresholdView)
async def set_threshold(data: ThresholdInput, db: DB, actor: Manager):
    """مدیر سازمان با ارسال null شرط امتیاز را غیرفعال می‌کند."""
    async with transaction(db):
        admin = await db.scalar(
            select(User.id).where(
                User.id == actor.user, User.tenant_id == actor.tenant, User.role == "Admin", User.is_active.is_(True)
            )
        )
        if not admin:
            raise HTTPException(403, "فقط مدیر سازمان می‌تواند آستانه را تغییر دهد.")
        values = {"threshold": data.threshold, "updated_by": actor.user}
        stmt = insert(TalentThreshold).values(tenant_id=actor.tenant, **values)
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["tenant_id"],
                set_=values,
                where=TalentThreshold.threshold.is_distinct_from(data.threshold),
            )
        )
        return ThresholdView(threshold=data.threshold, stage_only=data.threshold is None)


@router.get("/", response_model=Page[RecommendationView])
async def list_recommendations(db: DB, actor: Manager, filters: Annotated[RecommendationFilters, Query()]):
    query = select(Recommendation).where(Recommendation.tenant_id == actor.tenant)
    if filters.status != "all":
        query = query.where(Recommendation.status == filters.status)
    if filters.application_id:
        query = query.where(Recommendation.application_id == filters.application_id)
    if filters.candidate_id:
        query = query.where(Recommendation.candidate_id == filters.candidate_id)
    return await page(db, actor, filters, query, Recommendation.created_at, Recommendation.id)


async def find(db: DB, actor: Manager, rec_id: UUID, *, lock: bool = False) -> Recommendation:
    query = select(Recommendation).where(Recommendation.id == rec_id, Recommendation.tenant_id == actor.tenant)
    if lock:
        query = query.with_for_update()
    rec = await db.scalar(query.execution_options(populate_existing=True))
    if rec is None:
        if lock:
            # سیاست UPDATE فقط پیشنهاد باز را قفل می‌کند.
            await find(db, actor, rec_id)
            raise HTTPException(409, "این پیشنهاد قبلاً تعیین تکلیف شده است.")
        raise HTTPException(404, "پیشنهاد پیدا نشد.")
    if lock and rec.status != "pending":
        raise HTTPException(409, "این پیشنهاد قبلاً تعیین تکلیف شده است.")
    return rec


@router.get("/{rec_id}/", response_model=RecommendationView)
async def detail(rec_id: UUID, db: DB, actor: Manager):
    return await find(db, actor, rec_id)


async def resolve(db: DB, actor: Manager, rec: Recommendation, membership_id: UUID | None = None):
    rec.status = "added" if membership_id else "dismissed"
    rec.resolved_by = actor.user
    rec.membership_id = membership_id
    rec.resolved_at = await db.scalar(select(func.clock_timestamp()))
    await db.flush()
    return RecommendationView.model_validate(rec)


@router.post("/{rec_id}/dismiss/", response_model=RecommendationView)
async def dismiss(rec_id: UUID, db: DB, actor: Manager):
    async with transaction(db):
        return await resolve(db, actor, await find(db, actor, rec_id, lock=True))


@router.post("/{rec_id}/add/", response_model=RecommendationView)
async def add_to_pool(rec_id: UUID, data: Enrollment, db: DB, actor: Manager):
    """انتخاب استخر فقط دعوت می‌سازد. ثبت رضایت به تأیید خود کارجو نیاز دارد."""
    async with transaction(db):
        rec = await find(db, actor, rec_id, lock=True)
        member = MemberAdd(
            candidate_id=rec.candidate_id,
            application_id=rec.application_id,
            source="silver_medalist",
            **data.model_dump(exclude={"pool_id"}),
        )
        result = await apply_members(db, actor, data.pool_id, BulkAdd(operation="add", members=[member]), single=True)
        if not isinstance(result, MemberView):
            raise RuntimeError("missing_membership")
        return await resolve(db, actor, rec, result.id)

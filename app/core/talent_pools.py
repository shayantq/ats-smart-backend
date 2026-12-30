"""تراکنش‌های استخر استعداد در همان نشست احراز هویت و با نقش محدود برنامه."""

from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, insert, select, text, tuple_, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy import get_tenant_context
from app.models import Application, Candidate, TalentPool, TalentPoolMember as Member, User
from app.schemas.talent_pools import BulkAdd, BulkMove, BulkRemove, ChangeResult, MemberAdd, MemberView


@dataclass(frozen=True)
class Actor:
    tenant: UUID
    user: UUID


@asynccontextmanager
async def transaction(db: AsyncSession):
    # احراز هویت ممکن است تراکنش نشست را از قبل آغاز کرده باشد.
    try:
        await db.execute(text("SET LOCAL lock_timeout = '5s'"))
        yield
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        code = getattr(exc.orig, "sqlstate", None)
        if code == "42501":
            raise HTTPException(403, "اجازهٔ این عملیات را ندارید.") from None
        if code in {"23505", "23503", "23514", "40001", "40P01", "55P03"}:
            raise HTTPException(409, "درخواست با وضعیت فعلی استخر یا عضویت سازگار نیست.") from None
        raise
    except Exception:
        await db.rollback()
        raise


async def pool_row(db: AsyncSession, actor: Actor, pool_id: UUID, *, lock: bool = False) -> TalentPool:
    query = select(TalentPool).where(TalentPool.tenant_id == actor.tenant, TalentPool.id == pool_id)
    if lock:
        query = query.with_for_update()
    pool = await db.scalar(query)
    if pool is None:
        raise HTTPException(404, "استخر استعداد پیدا نشد.")
    return pool


def active(pool: TalentPool):
    if pool.archived_at is not None:
        raise HTTPException(409, "استخر بایگانی شده است.")


async def lock_pools(db: AsyncSession, actor: Actor, ids: list[UUID]):
    # قفل مشترک مانع بایگانی در میانهٔ کار است و افزودن‌های مستقل را متوقف نمی‌کند.
    pools = (
        await db.scalars(
            select(TalentPool)
            .where(TalentPool.tenant_id == actor.tenant, TalentPool.id.in_(ids))
            .order_by(TalentPool.id)
            .with_for_update(read=True)
        )
    ).all()
    if len(pools) != len(ids):
        raise HTTPException(404, "استخر استعداد پیدا نشد.")
    for pool in pools:
        active(pool)


async def validate_applicants(db: AsyncSession, actor: Actor, members: list[MemberAdd]):
    pairs = [(m.candidate_id, m.application_id) for m in members]
    found = await db.scalars(
        select(Application.id)
        .join(Candidate, Candidate.id == Application.candidate_id)
        .join(User, User.id == Candidate.user_id)
        .where(
            Application.tenant_id == actor.tenant,
            tuple_(Application.candidate_id, Application.id).in_(pairs),
            User.role == "Candidate",
            User.is_active.is_(True),
            User.anonymized_at.is_(None),
        )
    )
    if len(found.all()) != len(pairs):
        raise HTTPException(404, "کارجو یا درخواست استخدام پیدا نشد.")
    start, now = (await db.execute(select(func.now(), func.clock_timestamp()))).one()
    if any(
        (m.consent_granted_at and m.consent_granted_at > start)
        or (m.consent_expires_at and m.consent_expires_at <= now)
        for m in members
    ):
        raise HTTPException(422, "بازهٔ ارسالی نامعتبر است. برای دعوت کارجو تاریخ رضایت لازم نیست.")


async def change_members(
    db: AsyncSession, actor: Actor, pool_id: UUID, change: BulkAdd | BulkRemove | BulkMove, *, single: bool = False
) -> ChangeResult | MemberView:
    async with transaction(db):
        return await apply_members(db, actor, pool_id, change, single=single)


async def apply_members(
    db: AsyncSession, actor: Actor, pool_id: UUID, change: BulkAdd | BulkRemove | BulkMove, *, single: bool = False
) -> ChangeResult | MemberView:
    """اجرای تغییرات در تراکنش فراخواننده، بدون ثبت نهایی مستقل."""
    context = get_tenant_context()
    if context.scope != "tenant" or context.tenant_id != actor.tenant or context.user_id != actor.user:
        raise HTTPException(403, "دسترسی سازمانی معتبر لازم است.")
    destination = change.destination_pool_id if isinstance(change, BulkMove) else None
    if destination == pool_id:
        raise HTTPException(422, "استخر مقصد و مبدأ باید متفاوت باشند.")
    pool_ids = [pool_id, destination] if destination else [pool_id]
    ids = sorted(change.candidate_ids)
    operation_id = uuid4()
    await lock_pools(db, actor, pool_ids)
    # ترتیب قفل‌ها برای انتقال در هر دو جهت یکسان است.
    rows = (
        await db.scalars(
            select(Member)
            .where(
                Member.tenant_id == actor.tenant,
                Member.pool_id.in_(pool_ids),
                Member.candidate_id.in_(ids),
                Member.removed_at.is_(None),
            )
            .order_by(Member.pool_id, Member.candidate_id)
            .with_for_update()
        )
    ).all()
    source = [m for m in rows if m.pool_id == pool_id]
    if isinstance(change, BulkAdd):
        additions = change.members
    else:
        if len(source) != len(ids):
            raise HTTPException(404, "یک یا چند عضویت پیدا نشد.")
        if change.membership_ids is not None and sorted(change.membership_ids) != sorted(m.id for m in source):
            raise HTTPException(409, "عضویت‌ها تغییر کرده‌اند. فهرست را دوباره بررسی کنید.")
        additions = (
            [
                MemberAdd(
                    candidate_id=m.candidate_id,
                    application_id=m.application_id,
                    source=m.source,
                )
                for m in source
                if m.candidate_id is not None and m.application_id is not None
            ]
            if destination
            else []
        )
    if additions:
        await validate_applicants(db, actor, additions)
        if any(m.pool_id == (destination or pool_id) for m in rows):
            raise HTTPException(409, "یک یا چند کارجو از قبل عضو این استخر هستند.")

    await db.execute(
        text("SELECT set_config('app.crm_operation_id',:id,true), set_config('app.crm_operation_kind',:kind,true)"),
        {"id": str(operation_id), "kind": ("" if single else "bulk_") + change.operation},
    )
    if source:
        ended = await db.scalars(
            update(Member)
            .where(
                Member.tenant_id == actor.tenant,
                Member.pool_id == pool_id,
                Member.id.in_([m.id for m in source]),
                Member.removed_at.is_(None),
            )
            .values(removed_at=func.clock_timestamp(), removed_by=actor.user)
            .returning(Member.id)
            .execution_options(synchronize_session=False)
        )
        if len(ended.all()) != len(ids):
            raise HTTPException(409, "عضویت‌ها تغییر کرده‌اند.")
    result: ChangeResult | MemberView = ChangeResult(
        operation=change.operation, affected=len(ids), operation_id=operation_id
    )
    if additions:
        # قید یکتای جزئی، رقابت دو درج بدون ردیف قبلی را پوشش می‌دهد.
        values = [
            dict(
                **m.model_dump(include={"candidate_id", "application_id", "source"}),
                tenant_id=actor.tenant,
                pool_id=destination or pool_id,
                added_by=actor.user,
            )
            for m in sorted(additions, key=lambda m: m.candidate_id)
        ]
        stmt = insert(Member).values(values)
        if single:
            result = MemberView.model_validate((await db.scalars(stmt.returning(Member))).one())
        else:
            await db.execute(stmt)
    # در نشست‌های دارای تراکنش بیرونی، پایان SAVEPOINT تنظیمات محلی را پاک نمی‌کند.
    await db.execute(
        text("SELECT set_config('app.crm_operation_id','',true), set_config('app.crm_operation_kind','',true)")
    )
    return result

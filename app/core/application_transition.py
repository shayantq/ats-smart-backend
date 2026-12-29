"""ثبت تاریخچه و تغییر وضعیت در همان تراکنش و پس از تأیید ماشین وضعیت."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.state_machine import ApplicationStatus, is_transition_allowed
from app.models import Application, StatusHistory


async def record_transition(db: AsyncSession, application: Application, actor: UUID, target: str) -> None:
    if not is_transition_allowed(application.current_status, target):
        await db.rollback()
        raise HTTPException(400, "Business Logic Violation")
    history = StatusHistory(
        tenant_id=application.tenant_id,
        application_id=application.id,
        changed_by=actor,
        old_status=application.current_status,
        new_status=target,
    )
    db.add(history)
    # تریگر فقط رویداد همین تراکنش و تغییر واقعی وضعیت را با هم می‌پذیرد.
    await db.flush()
    await db.execute(
        text("SELECT set_config('app.referral_history',:event,true),set_config('app.rejection_event',:reject,true)"),
        {"event": str(history.id), "reject": str(history.id) if target == ApplicationStatus.REJECTED.value else ""},
    )
    application.current_status = target
    await db.flush()
    await db.execute(
        text("SELECT set_config('app.referral_history','',true),set_config('app.rejection_event','',true)")
    )

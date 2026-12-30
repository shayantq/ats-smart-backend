"""بررسی قرارداد ذخیره‌سازی و جداسازی گزارش روی PostgreSQL واقعی."""

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.tenancy import TenantContext, apply_current_context, use_tenant_context
from app.models import Interview, InterviewAnalytics


@pytest.fixture
async def interview(db_session, make_application):
    application, _, job = await make_application()
    row = Interview(tenant_id=job.tenant_id, application_id=application.id, interviewer_id=job.created_by)
    db_session.add(row)
    await db_session.flush()
    return row


def report(interview, **kwargs):
    return InterviewAnalytics(interview_id=interview.id, tenant_id=interview.tenant_id, analysis_version="v1", **kwargs)


def complete():
    return dict(
        status="completed",
        completed_at=func.now(),
        timeline=[],
        tags=[],
        evidence=[],
        summary={},
        quality_confidence={"overall": None},
        module_quality={"video": {"available": False}},
    )


@pytest.mark.parametrize("confidence", [0, 82.5, 100])
async def test_report_round_trip(db_session, interview, confidence):
    data = complete()
    data.update(
        timeline=[{"timestamp_ms": 1500, "audio": {"rms_db": -31}, "video": None}],
        tags=[{"code": "insufficient_visual_data", "evidence_id": 1}],
        evidence=[{"id": 1, "start_ms": 1500, "end_ms": 2500}],
        quality_confidence={"overall": confidence},
    )
    row = report(interview, **data)
    db_session.add(row)
    await db_session.flush()
    await db_session.refresh(row)
    for key in ("timeline", "tags", "evidence", "summary", "quality_confidence", "module_quality"):
        assert getattr(row, key) == data[key]


async def test_report_lifecycle_and_cascade(db_session, interview):
    row = report(interview)
    db_session.add(row)
    await db_session.flush()
    assert row.status == "pending" and row.timeline is None
    row.status = "processing"
    await db_session.flush()
    row.status, row.failure_code = "failed", "source_missing"
    await db_session.flush()
    row.failure_code = None
    for key, value in complete().items():
        setattr(row, key, value)
    await db_session.flush()
    await db_session.refresh(row)
    assert row.quality_confidence == {"overall": None} and row.completed_at and row.updated_at
    await db_session.execute(delete(Interview).where(Interview.id == interview.id))
    assert await db_session.scalar(select(InterviewAnalytics.interview_id)) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "unexpected"},
        {"status": "failed"},
        {"failure_code": "unexpected"},
        {"status": "completed"},
        {"timeline": []},
        {**complete(), "tags": {}},
        {**complete(), "quality_confidence": {"overall": 101}},
        {**complete(), "quality_confidence": {"overall": -1}},
        {**complete(), "quality_confidence": {}},
        {**complete(), "evidence": None},
    ],
)
async def test_invalid_report(db_session, interview, changes):
    db_session.add(report(interview, **changes))
    with pytest.raises(IntegrityError) as err:
        await db_session.flush()
    assert getattr(err.value.orig, "sqlstate", None) == "23514"


async def test_tenant_pair_and_uniqueness(db_session, interview, make_tenant):
    other, _ = await make_tenant()
    with pytest.raises(IntegrityError) as err:
        async with db_session.begin_nested():
            row = report(interview)
            row.tenant_id = other.id
            db_session.add(row)
    assert getattr(err.value.orig, "sqlstate", None) == "23503"
    db_session.add_all([report(interview), report(interview)])
    with pytest.raises(IntegrityError) as err:
        await db_session.flush()
    assert getattr(err.value.orig, "sqlstate", None) == "23505"


async def test_rls_without_orm_filters(db_session, interview, make_tenant):
    other, _ = await make_tenant()
    with use_tenant_context(TenantContext("tenant", tenant_id=interview.tenant_id)):
        await apply_current_context(db_session)
        db_session.add(report(interview))
        await db_session.flush()
        count = text("SELECT count(*) FROM interview_analytics")
        assert await db_session.scalar(count) == 1
        with pytest.raises(DBAPIError) as err:
            async with db_session.begin_nested():
                await db_session.execute(text("UPDATE interview_analytics SET tenant_id=:other"), {"other": other.id})
        assert getattr(err.value.orig, "sqlstate", None) == "42501"
    for context in (TenantContext("tenant", tenant_id=other.id), TenantContext("candidate"), TenantContext("public")):
        with use_tenant_context(context):
            await apply_current_context(db_session)
            assert await db_session.scalar(count) == 0
            assert (await db_session.execute(text("UPDATE interview_analytics SET status='processing'"))).rowcount == 0

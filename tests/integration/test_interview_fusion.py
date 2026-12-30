"""سازگاری خروجی ادغام با ستون های JSONB بدون تغییر مدل."""

from sqlalchemy import func

from app.interview_analytics import fuse
from app.interview_analytics.report import build_report
from app.models import Interview, InterviewAnalytics


async def test_fusion_jsonb_roundtrip(db_session, make_application):
    application, _, job = await make_application()
    interview = Interview(tenant_id=job.tenant_id, application_id=application.id, interviewer_id=job.created_by)
    db_session.add(interview)
    await db_session.flush()
    audio = {
        "tracks": [
            {
                "track_index": 0,
                "timeline_offset_sec": 0,
                "duration_sec": 1,
                "windows": [{"start_sec": 0, "end_sec": 1, "quality": "low_audio_quality", "snr_db": 4}],
            }
        ]
    }
    payload = fuse(audio=audio, duration_ms=1500)
    # فقط داده تست برای دو ستون متعلق به مرحله بعد
    report = InterviewAnalytics(
        interview_id=interview.id,
        tenant_id=job.tenant_id,
        status="completed",
        completed_at=func.now(),
        tags=[],
        summary={},
        **payload,
    )
    db_session.add(report)
    await db_session.flush()
    await db_session.refresh(report)
    assert all(getattr(report, key) == value for key, value in payload.items())


async def test_descriptive_report_roundtrip(db_session, make_application):
    application, _, job = await make_application()
    interview = Interview(tenant_id=job.tenant_id, application_id=application.id, interviewer_id=job.created_by)
    db_session.add(interview)
    await db_session.flush()
    window = dict(start_sec=0, end_sec=1, quality="low_audio_quality", snr_db=2)
    track = dict(track_index=0, timeline_offset_sec=0, duration_sec=1, windows=[window])
    payload = build_report(fuse(duration_ms=1000, audio={"tracks": [track]}), recording_ref="rec1")
    row = InterviewAnalytics(
        interview_id=interview.id, tenant_id=job.tenant_id, status="completed", completed_at=func.now(), **payload
    )
    db_session.add(row)
    await db_session.flush()
    await db_session.refresh(row)
    assert row.tags is not None
    assert row.tags[0]["code"] == "LOW_AUDIO_QUALITY"
    assert all(getattr(row, key) == value for key, value in payload.items())

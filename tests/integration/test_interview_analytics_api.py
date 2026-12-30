"""دسترسی به گزارش ذخیره شده بدون دریافت رسانه."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.security import _create_token
from app.interview_analytics import fuse
from app.interview_analytics.report import build_report
from app.models import Interview, InterviewAnalytics
from app.schemas.interview_analytics import CompletedAnalytics
from app.schemas.interview_rooms import CONSENT_VERSION
from tests.integration.conftest import auth_headers


@pytest.fixture
async def case(db_session, make_application, make_user):
    application, candidate, _ = await make_application()
    hr = await make_user(role="HR_Manager")
    admin = await make_user(role="Admin")
    assigned = await make_user(role="Interviewer")
    stamp = datetime(2024, 1, 1, tzinfo=timezone.utc)
    interview = Interview(
        tenant_id=application.tenant_id,
        application_id=application.id,
        interviewer_id=assigned.id,
        room_id="room",
        room_ended_at=stamp,
        media_status="recorded",
        consent_accepted_at=stamp,
        consent_user_id=candidate.id,
        consent_version=CONSENT_VERSION,
        recording_url="s3://private/test/manifest.json",
    )
    db_session.add(interview)
    await db_session.commit()
    return SimpleNamespace(
        row=interview,
        hr=hr,
        admin=admin,
        assigned=assigned,
        candidate=candidate,
        path=f"/api/v1/interviews/{interview.id}/analytics/",
    )


async def store(db, case, status="completed", language="fa"):
    payload: dict = {}
    if status == "completed":
        w = dict(start_sec=0, end_sec=1, quality="low_audio_quality", snr_db=2)
        track = dict(track_index=0, timeline_offset_sec=0, duration_sec=1, windows=[w])
        payload = dict(
            build_report(fuse(duration_ms=1000, audio={"tracks": [track]}), recording_ref="rec1", language=language)
        )
        payload["completed_at"] = datetime.now(timezone.utc)
        payload["evidence"][0]["internal_key"] = "s3://private/hidden"
    else:
        payload["analysis_version"] = "v1"
        if status == "failed":
            payload["failure_code"] = "private_internal_error"
    db.add(InterviewAnalytics(tenant_id=case.row.tenant_id, interview_id=case.row.id, status=status, **payload))
    await db.commit()


@pytest.mark.parametrize("language", ["fa", "en"])
async def test_report_read(case, db_session, client, language):
    await store(db_session, case, language=language)
    for user in [case.hr, case.admin, case.assigned]:
        r = await client.get(case.path, headers=auth_headers(user))
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        body = CompletedAnalytics.model_validate(r.json())
        assert body.summary.language == language and body.synchronization == "unavailable"
        assert not body.playback_verified and body.interview_id == case.row.id
        assert body.tags[0].evidence_ids == [body.evidence[0].id]
        assert body.tags[0].recording_ref == "rec1" and body.timeline[0].segments[0].audio_id == 0
        assert "s3://" not in r.text and "tenant_id" not in r.text and "internal_key" not in r.text


@pytest.mark.parametrize("status", ["unavailable", "pending", "processing", "failed"])
async def test_state(case, db_session, client, status):
    if status != "unavailable":
        await store(db_session, case, status)
    r = await client.get(case.path, headers=auth_headers(case.hr))
    assert r.status_code == 200 and r.json() == dict(interview_id=str(case.row.id), status=status)


async def test_access(case, client, make_user, make_tenant, db_session):
    other = await make_user(role="Interviewer")
    _, outsider = await make_tenant()
    for present in (False, True):
        if present:
            await store(db_session, case)
        for user, code in [(other, 404), (outsider, 404), (case.candidate, 403)]:
            r = await client.get(case.path + "?tenant_id=" + str(case.row.tenant_id), headers=auth_headers(user))
            assert r.status_code == code and "rec1" not in r.text
    path = case.path.replace(str(case.row.id), str(uuid4()))
    assert (await client.get(path, headers=auth_headers(case.hr))).status_code == 404


async def test_auth(case, client):
    expired, _ = _create_token(str(case.hr.id), timedelta(seconds=-300), "access")
    for headers in ({}, {"Authorization": "Bearer invalid"}, {"Authorization": "Bearer " + expired}):
        assert (await client.get(case.path, headers=headers)).status_code == 401


@pytest.mark.parametrize(
    "field,value",
    [
        ("consent_withdrawn_at", datetime.now(timezone.utc)),
        ("consent_version", "old"),
        ("consent_user_id", None),
        ("consent_accepted_at", None),
    ],
)
async def test_consent(case, client, db_session, field, value):
    await store(db_session, case)
    setattr(case.row, field, value)
    await db_session.commit()
    assert (await client.get(case.path, headers=auth_headers(case.assigned))).status_code == 403

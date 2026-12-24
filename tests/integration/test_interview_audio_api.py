"""مجوز سازمان، رضایت جاری و نمایش نتیجهٔ ضبط در API مصاحبه."""

from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis.aioredis
import pytest
from sqlalchemy import update

from app.audio_analytics.references import PublishedObservation, recording_digest, result_index_key
from app.core.config import settings
from app.interview_media import analysis
from app.models import Interview
from app.schemas.interview_rooms import CONSENT_VERSION
from tests.integration.conftest import auth_headers
from tests.unit.test_audio_verification import result_payload


@pytest.fixture
async def recording(db_session, make_application, make_user, fake_redis, fake_redis_server, monkeypatch):
    application, candidate, _ = await make_application()
    manager = await make_user(role="HR_Manager")
    admin = await make_user(role="Admin")
    interviewer = await make_user(role="Interviewer")
    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    interview = Interview(
        tenant_id=application.tenant_id,
        application_id=application.id,
        interviewer_id=interviewer.id,
        scheduled_at=stamp,
        room_id="room-fixture",
        room_ended_at=stamp,
        media_status="recorded",
        consent_accepted_at=stamp,
        consent_user_id=candidate.id,
        consent_version=CONSENT_VERSION,
    )
    db_session.add(interview)
    await db_session.flush()
    prefix = f"interviews/{interview.tenant_id.hex}/{interview.id.hex}/{interview.room_id}/"
    interview.recording_url = f"s3://private/{prefix}manifest.json"
    await db_session.commit()
    digest = recording_digest(interview.recording_url, stamp)
    payload = result_payload()
    payload.update(tenant_id=str(interview.tenant_id), interview_id=str(interview.id), job_id="f" * 64)
    result_key = prefix + f"analytics/{payload['job_id']}/{'a' * 16}.json"
    pointer = PublishedObservation(
        tenant_id=interview.tenant_id,
        interview_id=interview.id,
        recording_digest=digest,
        result_ref=f"s3://private/{result_key}",
        job_id=payload["job_id"],
        algorithm_version=payload["version"],
    )
    key = result_index_key(interview.tenant_id, interview.id, digest)
    fake_redis.set(key, pointer.model_dump_json())
    store = AsyncMock(return_value=json.dumps(payload).encode())
    monkeypatch.setattr(analysis, "RecordingStorage", lambda: SimpleNamespace(read_observation=store))
    monkeypatch.setattr(settings, "INTERVIEW_RECORDING_S3_BUCKET", "private")
    async_redis = fakeredis.aioredis.FakeRedis(server=fake_redis_server, decode_responses=True)
    monkeypatch.setattr(analysis, "get_redis_client", lambda: async_redis)
    try:
        yield SimpleNamespace(
            id=interview.id,
            path=f"/api/v1/interviews/{interview.id}/audio-analysis",
            key=key,
            result_key=result_key,
            manager=auth_headers(manager),
            admin=auth_headers(admin),
            candidate=auth_headers(candidate),
            interviewer=auth_headers(interviewer),
            payload=payload,
            pointer=pointer,
            store=store,
        )
    finally:
        await async_redis.aclose()


async def test_returns_selected_descriptive_result_to_admin_and_hr(client, recording):
    for headers in (recording.manager, recording.admin):
        response = await client.get(recording.path, headers=headers)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        body = response.json()
        assert body["status"] == "ready"
        assert body["turn_taking_latency"] is None
        assert body["turn_taking"]["status"] == "missing_interviewer_track"
        assert body["tracks"][0]["speech"]["recording_wpm"] is None
        assert body["tracks"][0]["windows"][0]["quality"] == "low_audio_quality"
        assert "word_timestamps" not in body["tracks"][0]
        assert "s3://" not in response.text and "job_id" not in body and "tenant_id" not in body
    recording.store.assert_awaited_with(recording.result_key)


async def test_other_roles_and_organizations_cannot_read_audio(client, recording, make_tenant):
    _, outsider = await make_tenant()
    assert (await client.get(recording.path)).status_code == 401
    assert (await client.get(recording.path, headers=recording.candidate)).status_code == 403
    assert (await client.get(recording.path, headers=recording.interviewer)).status_code == 403
    assert (await client.get(recording.path, headers=auth_headers(outsider))).status_code == 404
    recording.store.assert_not_awaited()


async def test_missing_result_is_distinct_from_missing_consent(client, db_session, fake_redis, recording):
    fake_redis.delete(recording.key)
    response = await client.get(recording.path, headers=recording.manager)
    assert response.json() == {"status": "not_processed"}
    await db_session.execute(
        update(Interview).where(Interview.id == recording.id).values(consent_withdrawn_at=datetime.now(timezone.utc))
    )
    await db_session.commit()
    response = await client.get(recording.path, headers=recording.manager)
    assert response.json() == {"status": "consent_required"}
    recording.store.assert_not_awaited()


async def test_consent_withdrawn_during_storage_read_hides_result(client, db_session, recording):
    async def withdraw_after_read(_key):
        await db_session.execute(
            update(Interview)
            .where(Interview.id == recording.id)
            .values(consent_withdrawn_at=datetime.now(timezone.utc))
        )
        await db_session.commit()
        return json.dumps(recording.payload).encode()

    recording.store.side_effect = withdraw_after_read
    response = await client.get(recording.path, headers=recording.admin)
    assert response.json() == {"status": "consent_required"}
    recording.store.assert_awaited_once()


async def test_invalid_result_reference_rejected_before_fetching_storage(client, fake_redis, recording):
    pointer = recording.pointer.model_copy(update={"result_ref": "s3://private/wrong-interview/result.json"})
    fake_redis.set(recording.key, pointer.model_dump_json())
    response = await client.get(recording.path, headers=recording.manager)
    assert response.status_code == 503
    assert "s3://" not in response.text
    recording.store.assert_not_awaited()


async def test_recorded_filter_excludes_other_media_states(client, db_session, recording):
    response = await client.get("/api/v1/interviews/?recorded=true", headers=recording.manager)
    assert response.status_code == 200
    assert [item["interview_id"] for item in response.json()["items"]] == [str(recording.id)]
    await db_session.execute(update(Interview).where(Interview.id == recording.id).values(media_status="closing"))
    await db_session.commit()
    response = await client.get("/api/v1/interviews/?recorded=true", headers=recording.manager)
    assert response.json()["items"] == []

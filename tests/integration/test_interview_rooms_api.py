"""مجوز اتاق و رضایت در مسیر واقعی API با دیتابیس موقت تست."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from livekit import api

from app.core.config import settings
from app.interview_media.provider import LiveKitProvider
from app.schemas.interview_rooms import CONSENT_VERSION
from tests.integration.conftest import auth_headers


@pytest.fixture
def enabled_video(monkeypatch):
    monkeypatch.setattr(settings, "INTERVIEW_VIDEO_ENABLED", True)
    monkeypatch.setattr(settings, "INTERVIEW_LIVEKIT_URL", "http://localhost:7880")
    monkeypatch.setattr(settings, "INTERVIEW_LIVEKIT_PUBLIC_URL", "wss://video.example.invalid")
    monkeypatch.setattr(settings, "INTERVIEW_LIVEKIT_API_KEY", "synthetic-test")
    monkeypatch.setattr(settings, "INTERVIEW_LIVEKIT_API_SECRET", "synthetic-test-secret-0123456789abcdef")


async def test_room_scope_and_candidate_only_consent(client, make_application, make_user, enabled_video):
    application, candidate, _ = await make_application()
    manager = await make_user(role="HR_Manager")
    interviewer = await make_user(role="Interviewer")
    stranger = await make_user(role="Candidate")
    response = await client.post(
        "/api/v1/interviews/",
        headers=auth_headers(manager),
        json={
            "application_id": str(application.id),
            "interviewer_id": str(interviewer.id),
            "scheduled_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        },
    )
    assert response.status_code == 201
    interview_id = response.json()["interview_id"]
    assert response.json()["room_link"].endswith(f"/interview-room/{interview_id}")
    path = f"/api/v1/interview-rooms/{interview_id}"
    assert (await client.get(path, headers=auth_headers(stranger))).status_code == 404
    assert (await client.get(path, headers=auth_headers(manager))).status_code == 404
    assert (await client.get(path, headers=auth_headers(candidate))).status_code == 200
    payload = {"recording": True, "ai_analysis": True, "version": CONSENT_VERSION}
    assert (await client.post(f"{path}/consent", headers=auth_headers(interviewer), json=payload)).status_code == 403
    accepted = await client.post(f"{path}/consent", headers=auth_headers(candidate), json=payload)
    assert accepted.status_code == 200
    assert accepted.json()["consent_status"] == "accepted"
    revoked = await client.post(
        f"{path}/consent", headers=auth_headers(candidate), json={**payload, "recording": False}
    )
    assert revoked.status_code == 200
    assert revoked.json()["consent_status"] == "withdrawn"
    assert (await client.post(f"{path}/consent", headers=auth_headers(candidate), json=payload)).status_code == 409


async def test_screen_publication_only_for_bound_room_members(
    client, make_application, make_user, make_tenant, enabled_video, monkeypatch
):
    create_room = AsyncMock(return_value=SimpleNamespace(sid="synthetic-room"))
    monkeypatch.setattr(LiveKitProvider, "create_room", create_room)
    monkeypatch.setattr("app.routers.interview_rooms.notify", AsyncMock())
    application, candidate, _ = await make_application()
    interviewer = await make_user(role="Interviewer")
    manager = await make_user(role="HR_Manager")
    other_org, _ = await make_tenant("Other interview organization")
    outsider = await make_user(role="Interviewer", tenant=other_org)
    response = await client.post(
        "/api/v1/interviews/",
        headers=auth_headers(manager),
        json={
            "application_id": str(application.id),
            "interviewer_id": str(interviewer.id),
            "scheduled_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        },
    )
    assert response.status_code == 201
    path = f"/api/v1/interview-rooms/{response.json()['interview_id']}/join"
    for denied in (manager, outsider, await make_user(role="Candidate"), await make_user(role="Interviewer")):
        rejected = await client.post(path, headers=auth_headers(denied))
        assert rejected.status_code == 404 and "token" not in rejected.json()
    create_room.assert_not_awaited()
    verifier = api.TokenVerifier(settings.INTERVIEW_LIVEKIT_API_KEY, settings.INTERVIEW_LIVEKIT_API_SECRET)
    for member, role in ((candidate, "candidate"), (interviewer, "interviewer")):
        joined = await client.post(path, headers=auth_headers(member))
        assert joined.status_code == 200
        body = joined.json()
        claims = verifier.verify(body["token"])
        assert claims.identity == f"{role}-{member.id.hex}"
        assert claims.video is not None and claims.video.can_publish_sources is not None
        assert claims.video.room == body["room_id"]
        assert set(claims.video.can_publish_sources) == {"camera", "microphone", "screen_share"}
        assert body["state"]["consent_status"] == "pending"
        assert body["state"]["recording_status"] == "idle"
    create_room.assert_awaited_once()


async def test_interviewer_directory_is_manager_and_tenant_scoped(client, make_user, make_tenant, enabled_video):
    manager = await make_user(role="HR_Manager")
    interviewer = await make_user(role="Interviewer")
    candidate = await make_user(role="Candidate")
    other_org, _ = await make_tenant("Synthetic other organization")
    outsider = await make_user(role="Interviewer", tenant=other_org)
    path = "/api/v1/interview-rooms/interviewers"
    response = await client.get(path, headers=auth_headers(manager))
    assert response.status_code == 200
    allowed = {item["id"] for item in response.json()}
    assert str(interviewer.id) in allowed
    assert str(outsider.id) not in allowed
    assert (await client.get(path, headers=auth_headers(candidate))).status_code == 403


async def test_admin_can_schedule_own_video_interview_but_not_assign_another_admin(
    client, make_application, make_user, enabled_video
):
    application, _, _ = await make_application()
    admin = await make_user(role="Admin")
    other_admin = await make_user(role="Admin")
    manager = await make_user(role="HR_Manager")
    directory = await client.get("/api/v1/interview-rooms/interviewers", headers=auth_headers(admin))
    allowed = {item["id"] for item in directory.json()}
    assert str(admin.id) in allowed
    assert str(other_admin.id) not in allowed
    payload = {
        "application_id": str(application.id),
        "interviewer_id": str(admin.id),
        "scheduled_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    }
    assert (await client.post("/api/v1/interviews/", headers=auth_headers(manager), json=payload)).status_code == 422
    assert (
        await client.post(
            "/api/v1/interviews/", headers=auth_headers(admin), json={**payload, "interviewer_id": str(other_admin.id)}
        )
    ).status_code == 422
    created = await client.post("/api/v1/interviews/", headers=auth_headers(admin), json=payload)
    assert created.status_code == 201
    assert created.json()["interviewer_id"] == str(admin.id)

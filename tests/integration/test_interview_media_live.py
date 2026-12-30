"""آزمون اختیاری و واقعی رسانه مصنوعی روی زیرساخت صرفاً محلی."""

import asyncio
import json
import os
import subprocess
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import boto3
import pytest
import redis.asyncio as redis
from botocore.config import Config

from app.core.config import settings
from app.core.tenancy import system_scope
from app.interview_media import worker
from app.interview_media.provider import LiveKitProvider
from app.models import Interview
from app.routers import interview_rooms
from app.schemas.interview_rooms import CONSENT_VERSION
from tests.integration.conftest import auth_headers

pytestmark = pytest.mark.skipif(
    os.environ.get("ATS_VIDEO_LIVE_TEST") != "1",
    reason="زیرساخت رسانه مصنوعی localhost و ATS_VIDEO_LIVE_TEST=1 لازم است.",
)


@pytest.mark.parametrize("withdraw_consent", [False, True])
async def test_real_consent_recording_encryption_and_single_event(
    client, db_session, make_application, make_user, monkeypatch, withdraw_consent
):
    directory = Path(os.environ["ATS_VIDEO_TEST_DIR"]).resolve()
    assert directory.parent == Path(tempfile.gettempdir()).resolve()
    assert directory.name.startswith("ats-interview-")
    private = json.loads((directory / "test-credentials.json").read_text())
    configuration = {
        "ENVIRONMENT": "development",
        "INTERVIEW_VIDEO_ENABLED": True,
        "INTERVIEW_COMPOSITE_ENABLED": False,
        "INTERVIEW_LIVEKIT_URL": "http://127.0.0.1:7880",
        "INTERVIEW_LIVEKIT_PUBLIC_URL": "ws://127.0.0.1:7880",
        "INTERVIEW_LIVEKIT_API_KEY": private["api_key"],
        "INTERVIEW_LIVEKIT_API_SECRET": private["api_secret"],
        "INTERVIEW_RECORDING_S3_BUCKET": "ats-video-synthetic",
        "INTERVIEW_RECORDING_S3_ENDPOINT": "http://127.0.0.1:9000",
        "INTERVIEW_RECORDING_S3_ACCESS_KEY": private["s3_user"],
        "INTERVIEW_RECORDING_S3_SECRET_KEY": private["s3_password"],
    }
    for key, value in configuration.items():
        monkeypatch.setattr(settings, key, value)
    queue = redis.Redis(host="127.0.0.1", port=16379, decode_responses=True, socket_timeout=5)
    monkeypatch.setattr(worker, "get_redis_client", lambda: queue)
    monkeypatch.setattr(interview_rooms, "get_redis_client", lambda: queue)

    @asynccontextmanager
    async def session():
        yield db_session

    monkeypatch.setattr(worker, "AsyncSessionLocal", session)
    application, candidate, _ = await make_application()
    manager = await make_user(role="HR_Manager")
    interviewer = await make_user(role="Interviewer")
    created = await client.post(
        "/api/v1/interviews/",
        headers=auth_headers(manager),
        json={
            "application_id": str(application.id),
            "interviewer_id": str(interviewer.id),
            "scheduled_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        },
    )
    assert created.status_code == 201
    interview_id = UUID(created.json()["interview_id"])
    path = f"/api/v1/interview-rooms/{interview_id}"
    tokens = {}
    room_name = None
    for role, actor in [("candidate", candidate), ("interviewer", interviewer)]:
        joined = await client.post(f"{path}/join", headers=auth_headers(actor))
        assert joined.status_code == 200
        tokens[role] = joined.json()["token"]
        room_name = joined.json()["room_id"]
    (directory / "browser-tokens.json").write_text(json.dumps(tokens))
    for filename in ["browser-ready.json", "browser-stop", "browser-result.json"]:
        (directory / filename).unlink(missing_ok=True)
    repository = Path(__file__).resolve().parents[2]
    assert room_name is not None
    process = subprocess.Popen(
        ["node", str(repository / "dev/interview_media_browser.cjs")],
        cwd=repository,
        env=os.environ.copy(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    provider = LiveKitProvider()
    try:
        for _ in range(120):
            if (directory / "browser-ready.json").exists():
                break
            assert process.poll() is None, "مرورگر مصنوعی پیش از آماده‌شدن متوقف شد."
            await asyncio.sleep(0.5)
        assert (directory / "browser-ready.json").exists()
        candidate_tracks = set(json.loads((directory / "browser-ready.json").read_text())["candidate_track_ids"])
        assert len(candidate_tracks) == 2
        async with system_scope(db_session):
            await worker.reconcile(interview_id)
        assert not await provider.list_egress(room_name)

        accepted = await client.post(
            f"{path}/consent",
            headers=auth_headers(candidate),
            json={
                "recording": True,
                "ai_analysis": True,
                "version": CONSENT_VERSION,
            },
        )
        assert accepted.status_code == 200
        async with system_scope(db_session):
            await worker.reconcile(interview_id)
        egresses = await provider.list_egress(room_name)
        assert len(egresses) == 2
        assert {item.track.track_id for item in egresses} == candidate_tracks
        await asyncio.sleep(6)
        if withdraw_consent:
            withdrawn = await client.post(
                f"{path}/consent",
                headers=auth_headers(candidate),
                json={
                    "recording": False,
                    "ai_analysis": False,
                    "version": CONSENT_VERSION,
                },
            )
            assert withdrawn.status_code == 200
            assert withdrawn.json()["consent_status"] == "withdrawn"
        ended = await client.post(f"{path}/end", headers=auth_headers(interviewer))
        assert ended.status_code == 200
        interview = None
        for _ in range(30):
            async with system_scope(db_session):
                await worker.reconcile(interview_id)
                interview = await db_session.get(Interview, interview_id, populate_existing=True)
                assert interview is not None
                if interview.media_status == ("ended" if withdraw_consent else "recorded"):
                    break
            await asyncio.sleep(2)
        assert interview is not None
        events = [
            fields
            for _, fields in await queue.xrange("interview-recordings")
            if fields.get("interview_id") == str(interview_id)
        ]
        if withdraw_consent:
            assert interview.media_status == "ended"
            assert interview.recording_url is None
            assert interview.recording_published_at is None
            assert not events
            (directory / "withdrawal-result.json").write_text(
                json.dumps(
                    {
                        "ready_events": 0,
                        "recording_url_created": 0,
                        "active_tracks": sum(
                            track["status"] in {"recording", "ending"}
                            for track in interview.media_state["tracks"].values()
                        ),
                    }
                )
            )
            return
        assert interview.media_status == "recorded"
        assert interview.recording_published_at is not None
        assert len(events) == 1
        assert events[0]["event_type"] == "INTERVIEW_RECORDING_READY"
        assert events[0]["tenant_id"] == str(interview.tenant_id)
        async with system_scope(db_session):
            await worker.reconcile(interview_id)
        assert (
            len(
                [
                    fields
                    for _, fields in await queue.xrange("interview-recordings")
                    if fields.get("interview_id") == str(interview_id)
                ]
            )
            == 1
        )
        storage = boto3.client(
            "s3",
            endpoint_url=configuration["INTERVIEW_RECORDING_S3_ENDPOINT"],
            aws_access_key_id=private["s3_user"],
            aws_secret_access_key=private["s3_password"],
            region_name="us-east-1",
            config=Config(connect_timeout=3, read_timeout=5),
        )
        sizes = {}
        for track in interview.media_state["tracks"].values():
            response = storage.get_object(Bucket="ats-video-synthetic", Key=track["key"])
            assert response["ServerSideEncryption"] == "AES256"
            data = response["Body"].read()
            if track["kind"] == "audio":
                assert data.startswith(b"OggS") and b"OpusHead" in data[:4096]
            else:
                assert data.startswith(bytes.fromhex("1a45dfa3")) and b"V_VP8" in data[:32768]
            sizes[track["kind"]] = len(data)
        (directory / "recording-result.json").write_text(
            json.dumps(
                {
                    "candidate_tracks": len(candidate_tracks),
                    "encrypted_objects": len(sizes),
                    "audio_bytes": sizes["audio"],
                    "video_bytes": sizes["video"],
                    "ready_events": len(events),
                    "duplicate_events": 0,
                }
            )
        )
    finally:
        (directory / "browser-stop").write_text("1")
        await provider.delete_room(room_name)
        try:
            await asyncio.to_thread(process.communicate, timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            await asyncio.to_thread(process.communicate)
        await queue.aclose()

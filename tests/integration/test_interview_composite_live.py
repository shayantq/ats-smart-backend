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

import pytest
import redis.asyncio as redis
from app.interview_media.storage import RecordingStorage
from app.audio_analytics.authorization import validate_manifest
from app.audio_analytics.contracts import Manifest

from app.core.config import settings
from app.core.tenancy import system_scope
from app.interview_media import worker
from app.interview_media.provider import LiveKitProvider
from app.models import Interview
from app.routers import interview_rooms
from app.schemas.interview_rooms import CONSENT_VERSION
from tests.integration.conftest import auth_headers

pytestmark = pytest.mark.skipif(
    os.environ.get("ATS_COMPOSITE_LIVE_TEST") != "1",
    reason="زیرساخت رسانه مصنوعی localhost و ATS_COMPOSITE_LIVE_TEST=1 لازم است.",
)


@pytest.mark.parametrize("scenario", ["replacement", "reconnect", "withdraw", "audio", "video"])
async def test_candidate_composite_replacement(client, db_session, make_application, make_user, monkeypatch, scenario):
    directory = Path(os.environ["ATS_VIDEO_TEST_DIR"]).resolve()
    assert directory.parent == Path(tempfile.gettempdir()).resolve()
    assert directory.name.startswith("ats-interview-")
    private = json.loads((directory / "test-credentials.json").read_text())
    configuration = {
        "ENVIRONMENT": "development",
        "INTERVIEW_VIDEO_ENABLED": True,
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
    provider = LiveKitProvider()
    script = Path(__file__).resolve().parents[2] / "dev" / "interview_composite_browser.cjs"

    def publish(token):
        return subprocess.Popen(
            ["node", str(script)],
            env={**os.environ, "ATS_SYNTHETIC_TOKEN": token, "ATS_SYNTHETIC_MODE": scenario},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

    assert room_name is not None
    process = publish(tokens["candidate"])
    assert process.stdout is not None and process.stdin is not None

    async def reconcile():
        async with system_scope(db_session):
            await worker.reconcile(interview_id)
            return await db_session.get(Interview, interview_id, populate_existing=True)

    try:
        assert (await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), 30)).strip() == "ready"
        await reconcile()
        assert not await provider.list_egress(room_name)
        accepted = await client.post(
            f"{path}/consent",
            headers=auth_headers(candidate),
            json={"recording": True, "ai_analysis": True, "version": CONSENT_VERSION},
        )
        assert accepted.status_code == 200
        await reconcile()
        if scenario in ("audio", "video"):
            await reconcile()
            await asyncio.sleep(8)
            assert (await client.post(f"{path}/end", headers=auth_headers(interviewer))).status_code == 200
            row = None
            for _ in range(25):
                row = await reconcile()
                assert row is not None
                if row.media_status != "closing":
                    break
                await asyncio.sleep(1)
            assert row is not None
            assert row.media_status == "recorded"
            assert row.recording_url is not None
            tracks = list(row.media_state["tracks"].values())
            assert len(tracks) == 1 and tracks[0]["kind"] == scenario
            assert tracks[0]["status"] == "verified" and tracks[0]["sha256"]
            storage = RecordingStorage()
            folder = directory / scenario
            folder.mkdir(exist_ok=True)
            storage.client.download_file(
                storage.bucket, row.recording_url.split("/", 3)[-1], str(folder / "manifest.json")
            )
            doc = Manifest.model_validate_json((folder / "manifest.json").read_bytes())
            assert len(doc.tracks) == 1 and doc.tracks[0].kind == scenario
            storage.client.download_file(storage.bucket, tracks[0]["key"], str(folder / Path(tracks[0]["key"]).name))
            return
        await asyncio.sleep(10)
        if scenario == "withdraw":
            response = await client.post(
                f"{path}/consent",
                headers=auth_headers(candidate),
                json={"recording": False, "ai_analysis": False, "version": CONSENT_VERSION},
            )
            assert response.status_code == 200
            await reconcile()
            assert (await client.post(f"{path}/end", headers=auth_headers(interviewer))).status_code == 200
            row = None
            for _ in range(20):
                row = await reconcile()
                assert row is not None
                if row.media_status == "ended":
                    break
                await asyncio.sleep(1)
            assert row is not None
            assert row.media_status == "ended" and not row.recording_url
            assert not any(
                e["interview_id"] == str(interview_id) for _, e in await queue.xrange("interview-recordings")
            )
            return
        if scenario == "reconnect":
            await asyncio.to_thread(process.communicate, "exit\n", timeout=10)
            await reconcile()
            joined = await client.post(f"{path}/join", headers=auth_headers(candidate))
            assert joined.status_code == 200
            assert room_name is not None
            process = publish(joined.json()["token"])
            assert process.stdout is not None and process.stdin is not None
            assert (await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), 30)).strip() == "ready"
        else:
            process.stdin.write("switch\n")
            process.stdin.flush()
            assert (await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), 30)).strip() == "switched"
        row = None
        for _ in range(20):
            row = await reconcile()
            assert row is not None
            jobs = row.media_state["composites"]
            if len(jobs) == 2 and jobs[-1]["status"] == "recording":
                break
            await asyncio.sleep(1)
        assert row is not None
        jobs = row.media_state["composites"]
        assert len(jobs) == 2 and jobs[0]["pair"][1] != jobs[1]["pair"][1]
        await asyncio.sleep(9)
        assert (await client.post(f"{path}/end", headers=auth_headers(interviewer))).status_code == 200
        row = None
        for _ in range(25):
            row = await reconcile()
            assert row is not None
            if row.media_status == "recorded":
                break
            await asyncio.sleep(1)
        assert row is not None
        assert row.media_status == "recorded"
        assert row.recording_url is not None
        events = [
            msg for _, msg in await queue.xrange("interview-recordings") if msg["interview_id"] == str(interview_id)
        ]
        assert len(events) == 1
        storage = RecordingStorage()
        directory = directory / scenario
        directory.mkdir(exist_ok=True)
        storage.client.download_file(
            storage.bucket, row.recording_url.split("/", 3)[-1], str(directory / "manifest.json")
        )
        doc = Manifest.model_validate_json((directory / "manifest.json").read_bytes())
        assert doc.synchronization is not None and len(doc.tracks) == 4 and doc.synchronization.status == "synchronized"
        validate_manifest(
            events[0],
            dict(
                room_id=room_name,
                media_state=row.media_state,
                consent_accepted_at=row.consent_accepted_at,
                consent_version=CONSENT_VERSION,
            ),
            doc,
            storage.bucket,
        )
        for i, track in enumerate(doc.tracks):
            assert await storage.verify_object(track.key) == track.bytes
            storage.client.download_file(storage.bucket, track.key, str(directory / (str(i) + Path(track.key).suffix)))
        (directory / "synthetic-state.json").write_text(json.dumps(row.media_state), encoding="utf-8")
    finally:
        if process.poll() is None:
            try:
                await asyncio.to_thread(process.communicate, "exit\n", timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        await provider.delete_room(room_name)
        await queue.aclose()

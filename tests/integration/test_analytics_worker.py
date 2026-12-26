"""آزمون مصرف رویداد ضبط و انتشار پس از ثبت گزارش."""

from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.audio_analytics.references import recording_digest, result_index_key, PublishedObservation
from app.interview_analytics import worker as w
from app.interview_media import analysis
from app.interview_media.worker import build_manifest
from app.models import InterviewAnalytics
from app.schemas.interview_analytics import public_report
from tests.integration import test_analytics_notifications as fixtures
from tests.unit.test_audio_verification import result_payload
from tests.unit.test_recording_sync import state
from tests.unit.test_interview_fusion import frame, stream

notification_database = fixtures.notification_database
db_session = fixtures.db_session
case = fixtures.case


@pytest.fixture
async def job(case, db_session, monkeypatch, request):
    row, redis = case.row, case.redis
    offset = getattr(request, "param", 0)
    media = state(("audio", offset, 5000), ("video", offset, 5000))
    prefix = f"interviews/{row.tenant_id.hex}/{row.id.hex}/{row.room_id}/"
    for sid, track in media["tracks"].items():
        track["key"] = prefix + sid
    manifest = build_manifest(row, media)
    row.media_state = media
    row.recording_url = f"s3://private/{prefix}manifest.json"
    await db_session.commit()
    event = dict(
        event_type="INTERVIEW_RECORDING_READY",
        interview_id=str(row.id),
        tenant_id=str(row.tenant_id),
        recording_url=row.recording_url,
        event_id=str(uuid4()),
    )
    digest = recording_digest(row.recording_url, row.consent_accepted_at)
    audio = result_payload()
    audio.update(tenant_id=str(row.tenant_id), interview_id=str(row.id), job_id="a" * 64)
    audio["tracks"][0]["timeline_offset_sec"] = manifest["tracks"][0]["offset_sec"]
    pointer = PublishedObservation(
        tenant_id=row.tenant_id,
        interview_id=row.id,
        recording_digest=digest,
        result_ref=f"s3://private/{prefix}analytics/{audio['job_id']}/{'b'*16}.json",
        job_id=audio["job_id"],
        algorithm_version=audio["version"],
    )
    key = result_index_key(row.tenant_id, row.id, digest)
    await redis.set(key, pointer.model_dump_json())
    reader = AsyncMock(return_value=json.dumps(audio).encode())
    monkeypatch.setattr(analysis, "RecordingStorage", lambda: SimpleNamespace(read_observation=reader))
    monkeypatch.setattr(w.settings, "INTERVIEW_RECORDING_S3_BUCKET", "private")
    publish = AsyncMock()
    monkeypatch.setattr(redis, "publish", publish)
    batches = stream(*(frame(t, None) for t in range(0, 5000, 500)))
    video = AsyncMock(return_value=batches)
    monkeypatch.setattr(w.video_worker, "analyze", video)

    def download(key, path, limit, expected=None):
        if expected is None:
            path.write_text(json.dumps(manifest), encoding="utf-8")
        else:
            assert key == prefix + "T1"
            path.write_bytes(bytes(expected))

    store = SimpleNamespace(download=download, check_private=lambda: None)
    await redis.xgroup_create(w.STREAM, w.GROUP, id="0", mkstream=True)
    mid = await redis.xadd(w.STREAM, event)

    async def consume(restart=False):
        if restart:
            await redis.xclaim(w.STREAM, w.GROUP, "old", 0, [mid], idle=65000)
        await w.consume(redis, store, "new")

    async def report():
        return await db_session.get(InterviewAnalytics, row.id, populate_existing=True)

    return SimpleNamespace(
        row=row,
        redis=redis,
        mid=mid,
        event=event,
        offset=offset,
        key=key,
        pointer=pointer,
        manifest=manifest,
        store=store,
        publish=publish,
        video=video,
        reader=reader,
        batches=batches,
        consume=consume,
        report=report,
    )


@pytest.mark.parametrize("job", [0, None], indirect=True)
async def test_commit_and_duplicate(job):
    await job.consume()
    report = await job.report()
    assert report.status == public_report(report).status == "completed"
    assert {e["kind"] for e in report.evidence} == {"audio", "video"}
    if job.offset is None:
        assert report.tags == [] and report.summary["synchronization"] == "unavailable"
        assert all(e["start_ms"] is None for e in report.evidence)
    else:
        assert report.summary["synchronization"] == "synchronized"
    await job.redis.xadd(w.STREAM, dict(job.event, event_id=str(uuid4())))
    await job.consume()
    assert notices(job) == ["processing", "completed"]
    job.video.assert_awaited_once()
    assert (await job.redis.xpending(w.STREAM, w.GROUP))["pending"] == 0


def notices(job):
    events = [json.loads(call.args[1]) for call in job.publish.await_args_list]
    return ["completed" if e["event_type"] == "INTERVIEW_ANALYTICS_READY" else e["status"] for e in events]


async def test_video_only_does_not_wait_for_nonexistent_audio(job, db_session):
    media = state(("video", 0, 5000))
    video = next(iter(media["tracks"].values()))
    video["key"] = job.manifest["tracks"][1]["key"]
    job.row.media_state = media
    doc = build_manifest(job.row, media)
    job.manifest.clear()
    job.manifest.update(doc)
    await db_session.commit()
    await job.redis.delete(job.key)
    await job.consume()
    report = await job.report()
    assert report.status == "completed"
    assert {e["kind"] for e in report.evidence} == {"video"}
    assert "audio_unavailable" in report.module_quality["limitations"]
    job.reader.assert_not_awaited()


async def test_audio_wait_restart(job):
    await job.redis.delete(job.key)
    await job.consume()
    assert (await job.report()).status == "processing"
    job.video.assert_not_awaited()
    await job.redis.set(job.key, job.pointer.model_dump_json())
    await job.consume(True)
    assert (await job.report()).status == "completed"
    assert notices(job) == ["processing", "completed"]


async def test_retry_video(job):
    job.video.side_effect = [RuntimeError(), job.batches]
    await job.consume()
    assert notices(job) == ["processing"]
    await job.consume(True)
    assert (await job.report()).status == "completed"


async def test_partial_audio_only(job):
    job.video.side_effect = RuntimeError()
    for attempt in range(3):
        await job.consume(attempt > 0)
    report = await job.report()
    assert report.status == "completed"
    assert "video_processing_incomplete" in report.summary["limitations"]
    assert {e["kind"] for e in report.evidence} == {"audio"}


async def test_wrong_tenant(job):
    assert await w.handle(job.redis, job.store, job.mid, dict(job.event, tenant_id=str(uuid4())))
    assert await job.report() is None
    job.reader.assert_not_awaited()
    job.video.assert_not_awaited()


async def test_withdrawal(job, db_session):
    async def withdraw(*args):
        job.row.consent_withdrawn_at = datetime.now(timezone.utc)
        await db_session.commit()
        return job.batches

    job.video.side_effect = withdraw
    await job.consume()
    assert (await job.report()).summary is None
    assert notices(job) == ["processing"]


async def test_manifest_mismatch(job):
    job.manifest["tracks"][1]["bytes"] += 1
    for attempt in range(3):
        await job.consume(attempt > 0)
    assert (await job.report()).status == "failed"
    job.video.assert_not_awaited()
    assert notices(job) == ["processing", "failed"]


async def test_audio_absent(job):
    await job.redis.delete(job.key)
    await job.redis.set(f"{w.GROUP}:start:{job.mid}", 1)
    await job.consume()
    report = await job.report()
    assert report.status == "completed" and "audio_result_missing" in report.summary["limitations"]


async def test_commit_pending_is_not_acknowledged(job, db_session):
    job.row.media_status = "closing"
    job.row.recording_url = None
    await db_session.commit()
    await job.consume()
    assert (await job.redis.xpending(w.STREAM, w.GROUP))["pending"] == 1
    assert await job.report() is None
    job.row.recording_url = job.event["recording_url"]
    job.row.media_status = "recorded"
    await db_session.commit()
    await job.consume(True)
    assert (await job.report()).status == "completed"


async def test_changed_media_at_commit(job, db_session, monkeypatch):
    finalize = w.notifications.finalize_report

    async def change(*args, **kwargs):
        job.row.media_state = {}
        await db_session.commit()
        return await finalize(*args, **kwargs)

    monkeypatch.setattr(w.notifications, "finalize_report", change)
    await job.consume()
    assert notices(job) == ["processing"]
    assert (await job.report()).status == "processing"


async def test_incomplete_video_retried(job):
    job.video.side_effect = [job.batches[:-1], job.batches]
    await job.consume()
    assert notices(job) == ["processing"]
    await job.consume(True)
    assert (await job.report()).status == "completed"


async def test_worker_launch_and_cleanup(monkeypatch, tmp_path):
    async def output():
        for batch in stream(frame(0, None)):
            yield json.dumps(batch).encode()

    child = SimpleNamespace(stdout=output(), wait=AsyncMock(return_value=0), returncode=0)
    launch = AsyncMock(return_value=child)
    monkeypatch.setattr(w.video_worker.asyncio, "create_subprocess_exec", launch)
    monkeypatch.setenv("DATABASE_URL", "unavailable")
    result = await w.video_worker.analyze(tmp_path / "segment.webm", 10)
    assert w.video_worker.validate_batches(result, 10) == (1, 500)
    assert "DATABASE_URL" not in launch.call_args.kwargs["env"]
    assert "app.video_analytics" in launch.call_args.args
    child.stdout = output()
    child.returncode = None
    child.kill = lambda: setattr(child, "returncode", -9)
    child.communicate = AsyncMock()
    with pytest.raises(ValueError, match="video_output_limit"):
        await w.video_worker.analyze(tmp_path / "segment.webm", 0)
    child.communicate.assert_awaited_once()

"""آزمون جداسازی اجرای آزمایشی از صف عمومی ضبط‌ها."""

import asyncio
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.audio_analytics import worker
from app.audio_analytics import pilot
from app.audio_analytics.pilot import new_recording
from app.audio_analytics.settings import AudioSettings
from app.audio_analytics.storage import Rejected


@pytest.mark.asyncio
async def test_pilot_selects_only_named_recording_after_boundary():
    fakeredis = pytest.importorskip("fakeredis.aioredis")
    client = fakeredis.FakeRedis(decode_responses=True)
    target, other = UUID(int=1), UUID(int=2)
    try:
        await client.xadd(
            worker.STREAM, {"event_type": "INTERVIEW_RECORDING_READY", "interview_id": str(target)}, id="10-0"
        )
        await client.xadd(
            worker.STREAM, {"event_type": "INTERVIEW_RECORDING_READY", "interview_id": str(other)}, id="12-0"
        )
        await client.xadd(worker.STREAM, {"event_type": "other", "interview_id": str(target)}, id="13-0")
        assert await new_recording(client, target, 11) is None
        event = {"event_type": "INTERVIEW_RECORDING_READY", "interview_id": str(target)}
        message = await client.xadd(worker.STREAM, event, id="14-0")
        assert await new_recording(client, target, 11) == (message, event)
        await client.xadd(worker.STREAM, event, id="15-0")
        with pytest.raises(Rejected, match="ambiguous_pilot_recording"):
            await new_recording(client, target, 11)
        assert await client.xinfo_groups(worker.STREAM) == []
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_publish_only_leaves_normal_group_pending_and_deduplicates():
    pytest.importorskip("lupa", reason="Audio development environment includes Redis Lua")
    fakeredis = pytest.importorskip("fakeredis.aioredis")
    client = fakeredis.FakeRedis(decode_responses=True)
    try:
        message = await client.xadd(worker.STREAM, {"event_type": "INTERVIEW_RECORDING_READY"})
        await client.xgroup_create(worker.STREAM, worker.GROUP, id="0")
        await client.xreadgroup(worker.GROUP, "normal", {worker.STREAM: ">"}, count=1)
        await client.set(worker.LEASE, "owned", px=30000)
        keys = [worker.LEASE, "synthetic-dedupe", "synthetic-results", worker.STREAM]
        args = ["owned", worker.GROUP, message, str(UUID(int=1)), str(UUID(int=2)), "synthetic-ref", "version", "job"]
        assert await client.eval(worker.COMPLETE, 4, *keys, *args, "publish_only") == 1
        assert (await client.xpending(worker.STREAM, worker.GROUP))["pending"] == 1
        assert await client.xlen("synthetic-results") == 1
        assert await client.eval(worker.COMPLETE, 4, *keys, *args, "ack") == 1
        assert (await client.xpending(worker.STREAM, worker.GROUP))["pending"] == 0
        assert await client.xlen("synthetic-results") == 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_replaying_published_job_can_index_it_without_replacing_existing_choice():
    pytest.importorskip("lupa", reason="Audio development environment includes Redis Lua")
    fakeredis = pytest.importorskip("fakeredis.aioredis")
    client = fakeredis.FakeRedis(decode_responses=True)
    try:
        await client.set(worker.LEASE, "owned", px=30000)
        keys = [worker.LEASE, "completed-job", "results", worker.STREAM, "result-index"]
        args = [
            "owned",
            worker.GROUP,
            "1-0",
            str(UUID(int=1)),
            str(UUID(int=2)),
            "reference",
            "version",
            "job",
            "publish_only",
        ]
        await client.set("completed-job", "reference")
        assert await client.eval(worker.COMPLETE, 5, *keys, *args, "pointer", "digest") == 1
        assert await client.get("result-index") == "pointer"
        assert await client.xlen("results") == 0
        await client.set("result-index", "newer-pointer")
        assert await client.eval(worker.COMPLETE, 5, *keys, *args, "pointer", "digest") == 1
        assert await client.get("result-index") == "newer-pointer"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_smoke_stages_fixture_in_writable_scratch(monkeypatch, tmp_path):
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"synthetic")

    async def verify_scratch(spec, directory, *args):
        staged = Path(spec["files"]["synthetic.wav"])
        assert staged.parent == directory
        assert staged != source and staged.read_bytes() == source.read_bytes()
        (directory / "raw-0.wav").write_bytes(b"decoded")
        raise Rejected("scratch_verified")

    monkeypatch.setattr(worker, "engine_process", verify_scratch)
    with pytest.raises(Rejected, match="scratch_verified"):
        await pilot.smoke(AudioSettings(_env_file=None), source)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fixture.wav"]


@pytest.mark.asyncio
async def test_new_automatic_worker_reads_new_events_without_processing_history(monkeypatch):
    fakeredis = pytest.importorskip("fakeredis.aioredis")
    base = pytest.importorskip("fakeredis")
    server = base.FakeServer()
    publisher = fakeredis.FakeRedis(server=server, decode_responses=True)
    consumer = fakeredis.FakeRedis(server=server, decode_responses=True)
    # شبیه‌ساز فعلی شمارندهٔ تحویل XPENDING را برنمی‌گرداند.
    monkeypatch.setattr(consumer, "xpending_range", AsyncMock(return_value=[{"times_delivered": 1}]))
    monkeypatch.setattr(worker.redis, "from_url", lambda *args, **kwargs: consumer)
    monkeypatch.setattr(worker.shutil, "which", lambda _: "ffmpeg")
    monkeypatch.setattr(worker, "model_fingerprint", lambda _: "model")
    monkeypatch.setattr(worker, "create_async_engine", lambda *args, **kwargs: SimpleNamespace(dispose=AsyncMock()))
    monkeypatch.setattr(worker, "ObjectStore", lambda _: object())
    settings = AudioSettings(
        _env_file=None,
        AUDIO_ANALYTICS_ENABLED=True,
        AUDIO_MODEL_PATH="fixture-model",
        DATABASE_URL="fixture-database",
        REDIS_URL="fixture-redis",
        INTERVIEW_RECORDING_S3_BUCKET="fixture-bucket",
        INTERVIEW_RECORDING_S3_ACCESS_KEY="fixture-access",
        INTERVIEW_RECORDING_S3_SECRET_KEY="fixture-secret",
    )
    observed = []
    processed = asyncio.Event()

    async def process(client, engine, store, settings, message_id, event, *args):
        observed.append(event["marker"])
        await client.xack(worker.STREAM, worker.GROUP, message_id)
        processed.set()
        raise asyncio.CancelledError

    monkeypatch.setattr(worker, "process", process)
    await publisher.xadd(worker.STREAM, {"marker": "old"})
    running = asyncio.create_task(worker.run(settings))
    try:
        async with asyncio.timeout(3):
            while not await publisher.xinfo_groups(worker.STREAM):
                await asyncio.sleep(0.01)
            await publisher.xadd(worker.STREAM, {"marker": "new"})
            await processed.wait()
        assert observed == ["new"]
        assert await publisher.xlen(worker.STREAM) == 2
    finally:
        if not processed.is_set():
            running.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(running, timeout=3)
        await publisher.aclose()


def test_host_memory_guard_defers_jobs_below_available_reserve(monkeypatch, tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 4000000 kB\nMemAvailable: 1228800 kB\n", encoding="ascii")
    monkeypatch.setattr(worker, "Path", lambda _: meminfo)
    assert worker.host_memory_allows(1200)
    assert not worker.host_memory_allows(1201)
    meminfo.write_text("MemTotal: 4000000 kB\n", encoding="ascii")
    assert not worker.host_memory_allows(1200)

"""آزمون اختیاری با Chrome و Redis اختصاصی روی آدرس محلی."""

import asyncio
import json
import os
from pathlib import Path
import socket
from uuid import uuid4

import pytest
import redis.asyncio as redis
import uvicorn

from app.core import sessions
from app.core.config import settings
from app.core.security import create_access_token
from app.db.session import get_db
from app.interview_analytics import notifications as n, worker
from app.main import app
from app.models import InterviewAnalytics
from tests.integration.conftest import seed_session
from tests.integration import test_analytics_worker as fixtures

notification_database = fixtures.notification_database
db_session = fixtures.db_session
case = fixtures.case
job = fixtures.job

pytestmark = pytest.mark.skipif(
    not os.environ.get("ATS_ANALYTICS_TEST_REDIS_PORT"), reason="نیازمند Redis اختصاصی محلی و Chrome"
)


@pytest.mark.parametrize("scenario", ["success", "failure", "retry"])
async def test_real_updates(case, job, db_session, make_tenant, monkeypatch, scenario):
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    failure = scenario == "failure"
    cache = redis.Redis(
        host="127.0.0.1", port=int(os.environ["ATS_ANALYTICS_TEST_REDIS_PORT"]), decode_responses=True, socket_timeout=5
    )
    monkeypatch.setattr(n, "get_redis_client", lambda: cache)
    monkeypatch.setattr(sessions, "get_redis_client", lambda: cache)
    # فضای مستقل برای آزمون مصرف صف روی ردیس واقعی
    monkeypatch.setattr(worker, "STREAM", f"test-recordings:{uuid4()}")
    await cache.xgroup_create(worker.STREAM, worker.GROUP, id="0", mkstream=True)
    mid = await cache.xadd(worker.STREAM, job.event)
    _, outsider = await make_tenant()
    db_session.add(
        InterviewAnalytics(
            tenant_id=job.row.tenant_id, interview_id=job.row.id, status="pending", analysis_version=worker.VERSION
        )
    )
    await db_session.commit()

    async def session():
        async with n.AsyncSessionLocal() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    people = []
    for user in [case.hr, case.admin, case.assigned, case.candidate, outsider]:
        sid = seed_session(user.id)
        import inspect

        pending = cache.hset("session:" + sid, mapping=await case.redis.hgetall("session:" + sid))
        assert inspect.isawaitable(pending)
        await pending
        await cache.expire("session:" + sid, 120)
        raw, _ = create_access_token(str(user.id), tenant_id=user.tenant_id, session_id=sid)
        people.append(dict(token=raw, id=str(user.id), tenant_id=str(user.tenant_id), role=user.role))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            app, lifespan="off", log_level="error", access_log=False, ws="websockets", ws_per_message_deflate=False
        )
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    process = None
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started
        script = Path(__file__).resolve().parents[2] / "dev/interview_analytics_updates.mjs"
        process = await asyncio.create_subprocess_exec(
            "node", str(script), str(port), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
        )

        async def line():
            assert process.stdout is not None
            value = (await asyncio.wait_for(process.stdout.readline(), 35)).decode().strip()
            assert value, "browser exited"
            return value

        from websockets.typing import Origin

        origin = Origin(await line())
        assert origin.startswith("http://127.0.0.1:")
        monkeypatch.setattr(settings, "FRONTEND_ORIGIN", origin)
        url = f"ws://127.0.0.1:{port}/api/v1/notifications/interview-analytics"
        for denied in people[2:4]:
            async with connect(url, origin=origin, proxy=None) as ws:
                await ws.send(json.dumps(dict(access_token=denied["token"], status_updates=True)))
                with pytest.raises(ConnectionClosed) as closed:
                    await asyncio.wait_for(ws.recv(), 3)
                assert closed.value.rcvd is not None
                assert closed.value.rcvd.code == 1008
        async with connect(url, origin=origin, proxy=None) as foreign:
            await foreign.send(json.dumps(dict(access_token=people[4]["token"], status_updates=True)))
            assert json.loads(await foreign.recv())["event_type"] == "INTERVIEW_ANALYTICS_CONNECTED"
            assert process.stdin is not None
            process.stdin.write(
                (json.dumps(dict(people=people[:3], id=str(job.row.id), failure=failure)) + "\n").encode()
            )
            assert await line() == "pending"
            await worker.consume(cache, job.store, "local")
            assert (await job.report()).status == "processing"
            assert await line() == "processing"
            await cache.set(job.key, job.pointer.model_dump_json(), ex=120)
            if failure:
                job.manifest["tracks"][1]["bytes"] += 1
            if scenario == "retry":
                job.video.side_effect = [RuntimeError("temporary_video_failure"), job.batches]
                await cache.xclaim(worker.STREAM, worker.GROUP, "local", 0, [mid], idle=65000)
                await worker.consume(cache, job.store, "local")
                assert (await job.report()).status == "processing"
                assert job.video.await_count == 1
            for _ in range(3 if failure else 1):
                await cache.xclaim(worker.STREAM, worker.GROUP, "local", 0, [mid], idle=65000)
                await worker.consume(cache, job.store, "local")
            assert (await job.report()).status == ("failed" if failure else "completed")
            stats = json.loads(await line())
            assert stats["loads"] == [1, 1, 1]
            assert stats["connections"] == [1, 2, 0]
            assert stats["notices"] == [
                ["processing", "failed" if failure else "INTERVIEW_ANALYTICS_READY"],
                ["processing"],
                [],
            ]
            assert all(2 <= count <= 5 for count in stats["requests"])
            if scenario == "retry":
                assert job.video.await_count == 2
            print("browser", scenario, stats)
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(foreign.recv(), 0.3)
            assert await asyncio.wait_for(process.wait(), 10) == 0
    finally:
        if process and process.returncode is None:
            process.kill()
            await process.wait()
        server.should_exit = True
        await task
        sock.close()
        await cache.aclose()

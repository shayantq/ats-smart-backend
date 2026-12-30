"""بررسی اعلان در دیتابیس مستقل با commit واقعی و ردیس حافظه ای."""

import asyncio
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
import json

import fakeredis
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.security import _create_token, create_access_token
from app.core.tenancy import use_tenant_context, context_from_token
from app.interview_analytics import notifications as n, fuse
from app.interview_analytics.report import build_report
from app.models import Interview, InterviewAnalytics
from app.schemas.interview_rooms import CONSENT_VERSION
from tests.integration import conftest
from tests.integration.conftest import seed_session, auth_headers

# تست commit واقعی نباید روی دیتابیس سایر تست ها داده ماندگار بگذارد.
notification_database = conftest.test_database_url


@pytest.fixture
async def db_session(notification_database, monkeypatch):
    engine = create_async_engine(notification_database)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(n, "AsyncSessionLocal", factory)
    try:
        async with factory() as db:
            yield db
    finally:
        await engine.dispose()


@pytest.fixture
async def case(client, make_application, make_user, db_session, monkeypatch, fake_redis_server):
    application, candidate, _ = await make_application()
    hr = await make_user(role="HR_Manager")
    admin = await make_user(role="Admin")
    assigned = await make_user(role="Interviewer")
    stamp = datetime(2023, 1, 1, tzinfo=timezone.utc)
    row = Interview(
        tenant_id=application.tenant_id,
        application_id=application.id,
        interviewer_id=assigned.id,
        scheduled_at=stamp,
        room_id=str(uuid4()),
        room_ended_at=stamp,
        media_status="recorded",
        consent_accepted_at=stamp,
        consent_user_id=candidate.id,
        consent_version=CONSENT_VERSION,
        recording_url="s3://private/test",
    )
    db_session.add(row)
    await db_session.commit()
    redis = fakeredis.FakeAsyncRedis(server=fake_redis_server, decode_responses=True)
    monkeypatch.setattr(n, "get_redis_client", lambda: redis)
    payload = build_report(fuse(duration_ms=1000), recording_ref="rec1")
    yield SimpleNamespace(
        hr=hr,
        admin=admin,
        assigned=assigned,
        candidate=candidate,
        row=row,
        redis=redis,
        args=(row.tenant_id, row.id, payload),
    )
    await redis.aclose()


def token(user):
    return auth_headers(user)["Authorization"].split()[1]


async def receive(user, seen=None, hint=None):
    raw = token(user)
    socket = AsyncMock()
    with use_tenant_context(context_from_token(raw)):
        await n.deliver(socket, raw, user.tenant_id, [] if seen is None else seen, hint)
    return [c.args[0] for c in socket.send_json.await_args_list]


async def test_commit_and_duplicate(case, monkeypatch):
    observed = []

    async def publish(channel, data):
        async with n.AsyncSessionLocal() as db:
            stored = await db.get(InterviewAnalytics, case.row.id)
            assert stored is not None and stored.status == "completed"
        assert channel == n.channel(case.row.tenant_id)
        assert set(json.loads(data)) == {
            "version",
            "event_type",
            "event_id",
            "analysis_version",
            "interview_id",
            "completed_at",
        }
        observed.append(channel)

    sender = AsyncMock(side_effect=publish)
    monkeypatch.setattr(case.redis, "publish", sender)
    ready = await n.finalize_report(*case.args)
    assert ready is not None
    assert ready.event_type == "INTERVIEW_ANALYTICS_READY"
    assert await n.finalize_report(*case.args) is None
    sender.assert_awaited_once()
    assert observed == [n.channel(case.row.tenant_id)]
    assert sender.await_args is not None and sender.await_args.args[1] == ready.model_dump_json()


async def test_rollback(case, monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(case.redis, "publish", sender)
    case.args[2]["summary"] = None
    with pytest.raises((ValueError, IntegrityError)):
        await n.finalize_report(*case.args)
    sender.assert_not_awaited()
    async with n.AsyncSessionLocal() as db:
        assert await db.get(InterviewAnalytics, case.row.id) is None


async def test_replay_after_failure(case, monkeypatch, make_tenant):
    monkeypatch.setattr(case.redis, "publish", AsyncMock(side_effect=ConnectionError()))
    ready = await n.finalize_report(*case.args)
    assert ready is not None
    seen = []
    assert await receive(case.hr, seen) == [ready.model_dump(mode="json")]
    assert await receive(case.hr, seen, ready) == []
    assert await receive(case.hr) == await receive(case.admin) == [ready.model_dump(mode="json")]
    _, other = await make_tenant()
    assert await receive(other, hint=ready) == []


async def test_withdrawal(case, db_session):
    ready = await n.finalize_report(*case.args)
    assert ready is not None
    case.row.consent_withdrawn_at = datetime.now(timezone.utc)
    await db_session.commit()
    assert await receive(case.hr, hint=ready) == []


def ws(data):
    from fastapi import WebSocket
    from unittest.mock import Mock

    return Mock(
        spec=WebSocket,
        headers={"origin": settings.FRONTEND_ORIGIN.rstrip("/")},
        query_params={},
        receive_text=AsyncMock(return_value=json.dumps(data)),
        receive=asyncio.Event().wait,
        accept=AsyncMock(),
        close=AsyncMock(),
        send_json=AsyncMock(),
    )


async def test_socket_denials(case):
    expired, _ = _create_token(str(case.hr.id), timedelta(seconds=-300), "access")
    for raw in [token(case.candidate), token(case.assigned), expired, "invalid"]:
        socket = ws({"access_token": raw})
        await n.analytics_events(socket)
        socket.close.assert_awaited_once_with(code=1008)
        socket.send_json.assert_not_called()
    socket = ws({"access_token": token(case.hr), "tenant_id": str(uuid4())})
    await n.analytics_events(socket)
    socket.close.assert_awaited_once_with(code=1008)


@pytest.mark.parametrize("invalid_origin", [True, False])
async def test_socket_rejects_bad_origin_or_query_before_accept(invalid_origin):
    socket = ws({})
    if invalid_origin:
        socket.headers["origin"] = "https://unknown.invalid"
    else:
        socket.query_params = {"access_token": "unused"}
    await n.analytics_events(socket)
    socket.close.assert_awaited_once_with(code=1008)
    socket.accept.assert_not_awaited()
    socket.receive_text.assert_not_awaited()


async def test_live_socket(case):
    socket = ws({"access_token": token(case.hr)})
    sent = asyncio.Event()

    async def capture(data):
        sent.set()

    socket.send_json.side_effect = capture
    task = asyncio.create_task(n.analytics_events(socket))
    try:
        for _ in range(100):
            if await case.redis.pubsub_channels():
                break
            await asyncio.sleep(0.02)
        assert await case.redis.pubsub_channels()
        ready = await n.finalize_report(*case.args)
        assert ready is not None
        await asyncio.wait_for(sent.wait(), 4)
        socket.send_json.assert_awaited_once_with(ready.model_dump(mode="json"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_revoked_session(case):
    sid = seed_session(case.hr.id)
    raw, _ = create_access_token(str(case.hr.id), tenant_id=case.hr.tenant_id, session_id=sid)
    await case.redis.delete("session:" + sid)
    socket = ws({"access_token": raw})
    await n.analytics_events(socket)
    socket.close.assert_awaited_once_with(code=1008)


async def test_failed_never_publishes(case, db_session, monkeypatch):
    row = InterviewAnalytics(
        tenant_id=case.row.tenant_id,
        interview_id=case.row.id,
        status="failed",
        failure_code="missing_media",
        analysis_version="v1",
    )
    db_session.add(row)
    await db_session.commit()
    sender = AsyncMock()
    monkeypatch.setattr(case.redis, "publish", sender)
    with pytest.raises(ValueError, match="invalid_report_state"):
        await n.finalize_report(*case.args)
    sender.assert_not_awaited()
    assert not await receive(case.hr)


async def test_role_change_after_login(case, db_session):
    raw = token(case.hr)
    with use_tenant_context(context_from_token(raw)):
        await n.deliver(AsyncMock(), raw, case.row.tenant_id, [])
        case.hr.role = "Interviewer"
        await db_session.commit()
        with pytest.raises(ValueError, match="forbidden"):
            await n.deliver(AsyncMock(), raw, case.row.tenant_id, [])


async def test_status_commit_scope_and_obsolete_events(case, make_tenant, db_session):
    from app.interview_analytics.worker import mark

    tenant, interview, _ = case.args
    async with case.redis.pubsub() as pub:
        await pub.subscribe(n.channel(tenant))
        await pub.get_message(timeout=1)
        assert await mark((tenant, interview), None)
        processing = n.Status.model_validate_json((await pub.get_message(timeout=1))["data"])
        seen = []
        assert await receive(case.hr, seen, processing) == [processing.model_dump(mode="json")]
        assert await receive(case.hr, seen, processing) == []
        _, outsider = await make_tenant()
        assert await receive(outsider, hint=processing) == []
        assert await mark((tenant, interview), None, "analytics_processing_failed")
        failed = n.Status.model_validate_json((await pub.get_message(timeout=1))["data"])
        assert await receive(case.admin, hint=processing) == []
        assert await receive(case.admin, hint=failed) == [failed.model_dump(mode="json")]
        case.row.consent_withdrawn_at = datetime.now(timezone.utc)
        await db_session.commit()
        assert await receive(case.hr, hint=failed) == []


async def test_status_socket_filters_invalid_messages_and_disconnects(case):
    socket = ws({"access_token": token(case.hr), "status_updates": True})
    disconnected = asyncio.Event()
    socket.receive = disconnected.wait
    connected = asyncio.Event()

    async def capture(data):
        if data["event_type"] == "INTERVIEW_ANALYTICS_CONNECTED":
            connected.set()
        else:
            disconnected.set()

    socket.send_json.side_effect = capture
    task = asyncio.create_task(n.analytics_events(socket))
    try:
        await asyncio.wait_for(connected.wait(), 3)
        await case.redis.publish(n.channel(case.row.tenant_id), "invalid")
        ready = await n.finalize_report(*case.args)
        assert ready is not None
        await asyncio.wait_for(task, 4)
        assert socket.send_json.await_count == 2
        assert socket.send_json.await_args.args[0] == ready.model_dump(mode="json")
        assert not await case.redis.pubsub_channels()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

"""آزمون درخواست‌های کاربر و رقابت بین پردازه‌ها با پاسخ HTTP کنترل‌شده."""

import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text

from app.core import linkedin_api as api, linkedin_connections as store, linkedin_oauth as oauth, sessions
from app.core.config import settings
from app.core.tenancy import TenantContext, use_tenant_context
from app.main import app
from tests.integration.conftest import auth_headers
from tests.integration.test_linkedin_oauth import BASE, flow, provider, signing  # noqa:F401
from tests.integration.test_mention_delivery import crm_sessions, setup  # noqa:F401

URL = BASE + "profile/"


@pytest.fixture
async def linked(flow, client, provider, monkeypatch):  # noqa:F811
    assert (await client.get(BASE + "callback/", params=await flow.begin())).status_code == 200
    monkeypatch.setattr(api, "get_redis_client", sessions.get_redis_client)
    monkeypatch.setattr(settings, "LINKEDIN_BACKOFF_SECONDS", 0.005)
    state = SimpleNamespace(
        responses=[], calls=[], data={"sub": "member", "given_name": " فارسی ", "email": "sample@example.org"}
    )

    def handler(req):
        state.calls.append(req.headers["Authorization"])
        if state.responses:
            item = state.responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return httpx.Response(200, json=state.data)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(app.state, "linkedin_http", http, raising=False)

        async def get():
            return await client.get(URL, headers=flow.h)

        state.get = get
        state.flow = flow
        state.oauth = provider
        yield state


async def test_profile_and_tenant_boundary(linked, client, make_user, make_tenant, db_session, caplog):
    h = linked.flow.h
    peer = auth_headers(await make_user("Admin"))
    interviewer = auth_headers(await make_user("Interviewer"))
    _, other = await make_tenant()
    outsider = auth_headers(other)
    result = await linked.get()
    assert result.status_code == 200 and result.json()["first_name"] == "فارسی"
    assert result.json()["provenance"]["email"] == "userinfo.email"
    assert "private-access" not in result.text + caplog.text and "sample@example.org" not in caplog.text
    assert "no-store" in result.headers["cache-control"]
    assert (await client.get(URL + "?id=other", headers=h)).status_code == 400
    assert (await client.get(URL)).status_code == 401
    for headers, expected in ((outsider, 409), (peer, 409), (interviewer, 403)):
        assert (await client.get(URL, headers=headers)).status_code == expected
    assert len(linked.calls) == 1
    assert await db_session.scalar(text("SELECT count(*) FROM audit WHERE action='linkedin.profile_read'")) == 1
    for table in ("applications", "resumes", "candidates", "talent_pool_members"):
        assert not await db_session.scalar(text(f"SELECT count(*) FROM {table}"))


async def test_expired_refresh(linked, db_session):
    await db_session.execute(text("UPDATE linkedin_connections SET expires_at=now()"))
    assert (await linked.get()).status_code == 200
    assert linked.calls == ["Bearer renewed-access"]
    assert linked.oauth.calls.count(oauth.TOKEN) == 2


async def test_invalid_token_then_revoke(linked, client):
    linked.responses = [httpx.Response(401), httpx.Response(401)]
    assert (await linked.get()).status_code == 409
    assert linked.calls == ["Bearer private-access", "Bearer renewed-access"]
    assert (await client.get(BASE + "status/", headers=linked.flow.h)).json()["status"] == "revoked"
    assert (await linked.get()).status_code == 409 and len(linked.calls) == 2


async def test_missing_refresh_and_permission(linked, db_session):
    linked.responses = [httpx.Response(403, json={"error": "private-error"})]
    result = await linked.get()
    assert result.status_code == 403 and "private-error" not in result.text
    assert linked.oauth.calls.count(oauth.TOKEN) == 1 and len(linked.calls) == 1
    await db_session.execute(text("UPDATE linkedin_connections SET expires_at=now(),refresh_until=NULL"))
    assert (await linked.get()).status_code == 409 and len(linked.calls) == 1


async def test_subject_binding_and_missing_fields(linked):
    linked.data = {"sub": "wrong", "email": "other@example.org"}
    response = await linked.get()
    assert response.status_code == 502 and "other@example.org" not in response.text
    linked.data = {"sub": "member"}
    result = (await linked.get()).json()
    assert result["email"] is None and not result["provenance"]


async def test_retries_and_timeout(linked):
    linked.responses = [httpx.ReadTimeout("private-error"), httpx.Response(502)]
    assert (await linked.get()).status_code == 200 and len(linked.calls) == 3
    linked.responses = [httpx.Response(500) for _ in range(3)]
    result = await linked.get()
    assert result.status_code == 503 and len(linked.calls) == 6
    linked.responses = [httpx.ReadTimeout("private-error") for _ in range(3)]
    assert (await linked.get()).status_code == 504 and len(linked.calls) == 9
    linked.responses = [httpx.Response(400)]
    assert (await linked.get()).status_code == 502 and len(linked.calls) == 10


async def test_provider_backpressure(linked):
    linked.responses = [httpx.Response(429, headers={"Retry-After": "1"})]
    assert (await linked.get()).status_code == 200 and len(linked.calls) == 2
    linked.responses = [httpx.Response(429, headers={"Retry-After": "120"})]
    result = await linked.get()
    assert result.status_code == 429 and result.headers["retry-after"] == "120"
    assert (await linked.get()).status_code == 429 and len(linked.calls) == 3


async def test_provider_outage_and_limiter_failure(linked, monkeypatch):
    linked.responses = [httpx.Response(503, headers={"Retry-After": "90"})]
    for _ in range(2):
        response = await linked.get()
        assert response.status_code == 503 and int(response.headers["retry-after"]) >= 89
    assert len(linked.calls) == 1

    def offline(**kwargs):
        raise RedisError("private-error")

    monkeypatch.setattr(api, "get_redis_client", lambda: SimpleNamespace(pipeline=offline))
    response = await linked.get()
    assert response.status_code == 503 and "private-error" not in response.text and len(linked.calls) == 1


async def test_invalid_grant_requires_reconnect(linked, client):
    linked.oauth.error = "invalid_grant"
    linked.responses = [httpx.Response(401)]
    assert (await linked.get()).status_code == 409
    assert (await client.get(BASE + "status/", headers=linked.flow.h)).json()["status"] == "revoked"
    assert len(linked.calls) == 1


async def test_local_limit(linked, monkeypatch):
    monkeypatch.setattr(settings, "LINKEDIN_MEMBER_RPM", 1)
    assert (await linked.get()).status_code == 200
    assert (await linked.get()).status_code == 429 and len(linked.calls) == 1


async def test_real_shared_refresh_and_quota(setup, provider, monkeypatch):  # noqa:F811
    url = os.getenv("TEST_CRM_REDIS_URL")
    if not url:
        pytest.skip("به Redis آزمایشی نیاز دارد")
    cache = Redis.from_url(url, decode_responses=True)
    monkeypatch.setattr(api, "get_redis_client", lambda: cache)
    factory, actor, _, _ = setup
    provider.nonce = "local"
    grant = await oauth.exchange(code="test", nonce="local")
    async with factory() as db, store.account(db, actor, create=True) as row:
        await store.save(db, row, grant, "connected")
        await db.execute(text("UPDATE linkedin_connections SET expires_at=now()"))
    exchange = oauth.exchange

    async def delayed(**args):
        await asyncio.sleep(0.2)
        return await exchange(**args)

    monkeypatch.setattr(oauth, "exchange", delayed)

    def handler(req):
        assert req.headers["authorization"] == "Bearer renewed-access"
        return httpx.Response(200, json={"sub": "member", "name": "سارا"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:

        async def call():
            with use_tenant_context(TenantContext("tenant", actor.tenant, actor.user)):
                async with factory() as db:
                    return await api.profile(db, actor, http)

        try:
            with use_tenant_context(TenantContext("tenant", uuid4(), actor.user)):
                async with factory() as db:
                    with pytest.raises(HTTPException) as exc:
                        await api.profile(db, actor, http)
                    assert exc.value.status_code == 403
            results = await asyncio.wait_for(asyncio.gather(call(), call(), call()), 10)
            assert all(p.name == "سارا" for p in results) and provider.calls.count(oauth.TOKEN) == 2
            monkeypatch.setattr(settings, "LINKEDIN_MEMBER_RPM", 4)
            outcomes = await asyncio.gather(call(), call(), return_exceptions=True)
            assert sum(isinstance(e, HTTPException) and e.status_code == 429 for e in outcomes) == 1
            monkeypatch.setattr(settings, "LINKEDIN_MEMBER_RPM", 15)
            fetch = api.fetch

            async def disconnect_during_request(http, token):
                async with factory() as db, store.account(db, actor) as row:
                    await store.clear(db, row, "disconnected")
                return await fetch(http, token)

            monkeypatch.setattr(api, "fetch", disconnect_during_request)
            with pytest.raises(HTTPException) as stale:
                await call()
            assert stale.value.status_code == 409
        finally:
            await cache.aclose()

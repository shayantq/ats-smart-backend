"""نشست محلی، PostgreSQL واقعی و شبیه‌ساز HTTP لینکدین با امضای واقعی."""

import asyncio
import base64
import json
import os
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwt
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core import linkedin_oauth as oauth, sessions
from app.core import linkedin_connections as store
from app.core import crypto
from app.core.talent_pools import Actor
from fastapi import HTTPException
from app.core.config import settings
from app.core.crypto import decrypt_text
from app.core.security import create_access_token
from app.core.tenancy import TenantContext, use_tenant_context
from app.routers.linkedin import COOKIE, key
from tests.integration.conftest import auth_headers
from tests.integration.test_talent_concurrency import sessions as isolated_sessions  # noqa:F401

BASE = "/api/v1/integrations/linkedin/"


def number(n):
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).decode().rstrip("=")


@pytest.fixture(scope="module")
def signing():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = private.public_key().public_numbers()
    return (
        private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        dict(kid="test", kty="RSA", e=number(pub.e), n=number(pub.n)),
    )


@pytest.fixture
def provider(monkeypatch, signing):
    monkeypatch.setattr(settings, "LINKEDIN_CLIENT_ID", "local")
    monkeypatch.setattr(settings, "LINKEDIN_CLIENT_SECRET", SecretStr("local-secret"))
    monkeypatch.setattr(settings, "LINKEDIN_REDIRECT_URI", "https://test" + BASE + "callback/")
    private, public = signing
    p = SimpleNamespace(nonce="", overrides={}, calls=[], refresh=True, error=None, active=True)

    def serve(request):
        url = str(request.url)
        p.calls.append(url)
        if url == oauth.JWKS:
            return httpx.Response(200, json={"keys": [public]})
        form = parse_qs(request.content.decode())
        assert form["client_secret"] == ["local-secret"] and request.method == "POST"
        if p.error:
            return httpx.Response(400, json=dict(error=p.error, error_description="sensitive-error"))
        if url == oauth.INSPECT:
            return httpx.Response(200, json=dict(active=p.active, status="active" if p.active else "revoked"))
        assert url == oauth.TOKEN
        if form["grant_type"] == ["refresh_token"]:
            assert form["refresh_token"] == ["private-refresh"]
            return httpx.Response(200, json=dict(access_token="renewed-access", expires_in=7200))
        assert form["redirect_uri"] == [settings.LINKEDIN_REDIRECT_URI]
        now = int(time.time())
        claims = dict(iss=oauth.ISSUER, aud="local", sub="member", iat=now, exp=now + 120, nonce=p.nonce)
        claims.update(p.overrides)
        data = dict(
            access_token="private-access",
            expires_in=3600,
            id_token=jwt.encode(claims, private, algorithm="RS256", headers={"kid": "test"}),
        )
        if p.refresh:
            data.update(refresh_token="private-refresh", refresh_token_expires_in=86400)
        return httpx.Response(200, json=data)

    monkeypatch.setattr(oauth, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    return p


@pytest.fixture
async def flow(client, make_user, provider, fake_redis):
    client.base_url = "https://test"
    user = await make_user("HR_Manager")
    sid = str(uuid4())
    token, _ = create_access_token(str(user.id), user.tenant_id, sid)
    h = {"Authorization": "Bearer " + token}
    fake_redis.hset(
        "session:" + sid,
        mapping=dict(user_id=str(user.id), tenant_id=str(user.tenant_id), expires_at=time.time() + 1800),
    )

    async def begin():
        r = await client.get(BASE + "connect/", headers=h)
        assert r.status_code == 302, r.text
        assert "HttpOnly" in r.headers["set-cookie"] and "Secure" in r.headers["set-cookie"]
        url = urlsplit(r.headers["location"])
        assert url.hostname == "www.linkedin.com" and "local-secret" not in r.text + r.headers["location"]
        params = parse_qs(url.query)
        provider.nonce = params["nonce"][0]
        return dict(state=params["state"][0], code="sample-code")

    return SimpleNamespace(begin=begin, user=user, id=user.id, tenant=user.tenant_id, h=h, sid=sid)


@pytest.mark.parametrize("denied", [True, False])
async def test_browser_launch(flow, client, provider, denied):
    start = await client.get(BASE + "connect/?mode=browser", headers=flow.h)
    assert start.json() == {"ready": True}
    launch = await client.get(BASE + "launch/")
    assert launch.status_code == 302 and "local-secret" not in launch.headers["location"]
    assert (await client.get(BASE + "launch/")).status_code == 400
    params = parse_qs(urlsplit(launch.headers["location"]).query)
    provider.nonce = params["nonce"][0]
    reply = {"error": "access_denied"} if denied else {"code": "sample-code"}
    callback = await client.get(BASE + "callback/", params={"state": params["state"][0], **reply})
    assert callback.status_code == 303
    assert callback.headers["location"] == ("/#sourcing-denied" if denied else "/#sourcing-connected")
    assert callback.headers["referrer-policy"] == "no-referrer"
    assert (await client.get(BASE + "status/", headers=flow.h)).json()["configured"]


async def test_connect_refresh_revoke_disconnect(flow, client, db_session, provider, make_user, make_tenant):
    start = await flow.begin()

    async def callback():
        return await client.get(BASE + "callback/", params=start)

    cookie = client.cookies[COOKIE]
    store = sessions.get_redis_client()
    assert 0 < await store.ttl(key(start["state"], cookie)) <= 600
    client.cookies.clear()
    assert (await callback()).status_code == 400
    client.cookies.set(COOKIE, cookie, domain="test.local", path="/")
    assert (await client.get(BASE + "callback/", params={**start, "state": "a" * 43})).status_code == 400
    assert not provider.calls
    result = await callback()
    assert result.status_code == 200 and "متصل شد" in result.text
    assert "private-" not in result.text and result.headers["cache-control"] == "no-store"
    client.cookies.set(COOKIE, cookie, domain="test.local", path="/")
    assert (await callback()).status_code == 400
    secret = await db_session.scalar(text("SELECT credentials FROM linkedin_connections"))
    assert "private-" not in secret and json.loads(decrypt_text(secret) or "")["refresh"] == "private-refresh"
    peer = await make_user("Admin")
    _, other = await make_tenant()
    for person in (peer, other):
        assert (await client.get(BASE + "status/", headers=auth_headers(person))).json()["status"] == "disconnected"
        assert (await client.delete(BASE + "disconnect/", headers=auth_headers(person))).status_code == 204
    assert (await client.post(BASE + "verify/", headers=flow.h)).json()["status"] == "connected"
    await db_session.execute(text("UPDATE linkedin_connections SET expires_at=now()"))
    assert (await client.get(BASE + "status/", headers=flow.h)).json()["status"] == "expired"
    assert (await client.post(BASE + "refresh/", headers=flow.h)).json()["status"] == "connected"
    blob = await db_session.scalar(text("SELECT credentials FROM linkedin_connections"))
    assert json.loads(decrypt_text(blob) or "")["access"] == "renewed-access"
    provider.active = False
    assert (await client.post(BASE + "verify/", headers=flow.h)).json()["status"] == "revoked"
    assert await db_session.scalar(text("SELECT credentials IS NULL FROM linkedin_connections"))
    provider.refresh = False
    start = await flow.begin()
    assert (await callback()).status_code == 200
    assert (await client.post(BASE + "refresh/", headers=flow.h)).status_code == 409
    for _ in range(2):
        assert (await client.delete(BASE + "disconnect/", headers=flow.h)).status_code == 204
    assert await db_session.scalar(text("SELECT count(*) FROM audit WHERE action='linkedin.disconnected'")) == 1


async def test_access_denial_and_expiry(flow, client, make_user, provider):
    assert (await client.get(BASE + "connect/")).status_code == 401
    for role in ("Candidate", "Interviewer"):
        assert (await client.get(BASE + "connect/", headers=auth_headers(await make_user(role)))).status_code == 403
    r = await client.get(BASE + "connect/?mode=json", headers=flow.h)
    assert r.json()["authorization_url"].startswith(oauth.AUTHORIZE)
    params = await flow.begin()
    result = await client.get(BASE + "callback/", params={"state": params["state"], "error": "access_denied"})
    assert result.status_code == 400
    params = await flow.begin()
    await sessions.get_redis_client().delete(key(params["state"], client.cookies[COOKIE]))
    assert (await client.get(BASE + "callback/", params=params)).status_code == 400
    params = await flow.begin()
    await sessions.get_redis_client().delete("session:" + flow.sid)
    assert (await client.get(BASE + "callback/", params=params)).status_code == 400
    assert not provider.calls


@pytest.mark.parametrize(
    "bad", [dict(iss="other"), dict(aud="other"), dict(exp=1), dict(nonce="wrong"), dict(sub=""), dict(azp="other")]
)
async def test_oidc_rejection(flow, client, provider, db_session, bad):
    provider.overrides = bad
    params = await flow.begin()
    result = await client.get(BASE + "callback/", params=params)
    assert result.status_code == 502 and "private-" not in result.text
    assert await db_session.scalar(text("SELECT credentials IS NULL FROM linkedin_connections"))


async def test_failed_reconnect_and_role_change(flow, client, provider, db_session):
    assert (await client.get(BASE + "callback/", params=await flow.begin())).status_code == 200
    provider.error = "temporarily_unavailable"
    r = await client.get(BASE + "callback/", params=await flow.begin())
    assert r.status_code == 502 and "sensitive-error" not in r.text
    assert (await client.get(BASE + "status/", headers=flow.h)).json()["status"] == "connected"
    provider.error = "invalid_grant"
    assert (await client.post(BASE + "refresh/", headers=flow.h)).json()["status"] == "revoked"
    await db_session.execute(text("UPDATE users SET role='Interviewer' WHERE id=:u"), {"u": flow.id})
    await db_session.commit()
    assert (await client.get(BASE + "status/", headers=flow.h)).status_code == 403
    assert not await db_session.scalar(text("SELECT count(*) FROM linkedin_connections"))


async def test_redis_atomic_callback(client, make_user, provider, monkeypatch):
    url = os.getenv("TEST_CRM_REDIS_URL")
    if not url:
        pytest.skip("نیازمند Redis آزمایشی مستقل")
    cache = Redis.from_url(url, decode_responses=True)
    monkeypatch.setattr(sessions, "get_redis_client", lambda: cache)
    client.base_url = "https://test"
    user = await make_user("Admin")
    sid = str(uuid4())
    token, _ = create_access_token(str(user.id), user.tenant_id, sid)
    h = {"Authorization": "Bearer " + token}
    try:
        await cache.execute_command(
            "HSET",
            "session:" + sid,
            "user_id",
            str(user.id),
            "tenant_id",
            str(user.tenant_id),
            "expires_at",
            str(time.time() + 600),
        )
        await cache.expire("session:" + sid, 600)
        r = await client.get(BASE + "connect/", headers=h)
        params = parse_qs(urlsplit(r.headers["location"]).query)
        provider.nonce = params["nonce"][0]
        state = params["state"][0]
        binding = client.cookies[COOKIE]
        assert await cache.ttl(key(state, binding)) > 0
        # دو مصرف همزمان همان کلید با Redis واقعی، بدون اشتراک نشست SQL بین درخواست‌ها
        result = await asyncio.gather(*(cache.getdel(key(state, binding)) for _ in range(2)))
        assert sum(bool(x) for x in result) == 1
        assert (await client.get(BASE + "callback/", params=dict(code="x", state=state))).status_code == 400
        r = await client.get(BASE + "connect/", headers=h)
        params = parse_qs(urlsplit(r.headers["location"]).query)
        provider.nonce = params["nonce"][0]
        r = await client.get(BASE + "callback/", params=dict(code="x", state=params["state"][0]))
        assert r.status_code == 200
    finally:
        await cache.delete("session:" + sid, "session_touch:" + sid)
        await cache.aclose()


async def test_database_scope_and_disconnect_during_refresh(isolated_sessions, provider, monkeypatch):  # noqa:F811
    from app.models import User, Company

    factory = isolated_sessions
    async with factory.begin() as db:
        user = User(role="Admin", email="a@example.test", password_hash="!")
        peer = User(role="HR_Manager", email="b@example.test", password_hash="!")
        db.add_all([user, peer])
        await db.flush()
        tenant = Company(owner_id=user.id, name="A")
        db.add(tenant)
        await db.flush()
        user.tenant_id = peer.tenant_id = tenant.id
    actor = Actor(tenant.id, user.id)
    provider.nonce = "demo"
    tokens = await oauth.exchange(code="code", nonce="demo")
    async with factory() as db, store.account(db, actor, create=True) as row:
        await store.save(db, row, tokens, "connected")
    for tid, uid, count in ((tenant.id, user.id, 1), (tenant.id, peer.id, 0), (uuid4(), user.id, 0)):
        with use_tenant_context(TenantContext("tenant", tid, uid)):
            async with factory() as db:
                assert await db.scalar(text("SELECT count(id) FROM linkedin_connections")) == count
                with pytest.raises(DBAPIError) as error:
                    await db.execute(text("SELECT credentials FROM linkedin_connections"))
                assert getattr(error.value.orig, "sqlstate", None) == "42501"
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed(**kwargs):
        started.set()
        await release.wait()
        return tokens

    monkeypatch.setattr(oauth, "exchange", delayed)

    async def renew():
        async with factory() as db:
            return await store.manage(db, actor, "refresh")

    task = asyncio.create_task(renew())
    await asyncio.wait_for(started.wait(), 5)
    try:
        with pytest.raises(HTTPException) as busy:
            await renew()
        assert busy.value.status_code == 409
        async with factory() as db, store.account(db, actor) as row:
            await store.clear(db, row, "disconnected")
    finally:
        release.set()
    with pytest.raises(HTTPException) as stale:
        await task
    assert stale.value.status_code == 409
    async with factory() as db:
        assert await db.scalar(text("SELECT credentials IS NULL FROM linkedin_connections"))


async def test_missing_config_and_replayed_before_disconnect(flow, client, monkeypatch, provider):
    params = await flow.begin()
    assert (await client.delete(BASE + "disconnect/", headers=flow.h)).status_code == 204
    assert (await client.get(BASE + "callback/", params=params)).status_code == 400
    assert not provider.calls
    monkeypatch.setattr(settings, "LINKEDIN_CLIENT_SECRET", SecretStr(""))
    assert (await client.get(BASE + "connect/", headers=flow.h)).status_code == 503
    assert (await client.delete(BASE + "disconnect/", headers=flow.h)).status_code == 204


async def test_signature_and_stale_callback(flow, client, provider, signing, monkeypatch):
    previous = await flow.begin()
    old_browser = client.cookies[COOKIE]
    current = await flow.begin()
    browser = client.cookies[COOKIE]
    client.cookies.clear()
    client.cookies.set(COOKIE, old_browser, domain="test.local", path="/")
    assert (await client.get(BASE + "callback/", params=previous)).status_code == 400
    assert not provider.calls
    client.cookies.set(COOKIE, browser, domain="test.local", path="/")
    wrong = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setitem(signing[1], "n", number(wrong.public_key().public_numbers().n))
    assert (await client.get(BASE + "callback/", params=current)).status_code == 502
    assert (await client.get(BASE + "status/", headers=flow.h)).json()["status"] == "disconnected"


async def test_key_rotation(flow, client, db_session, monkeypatch):
    assert (await client.get(BASE + "callback/", params=await flow.begin())).status_code == 200
    query = text("SELECT credentials FROM linkedin_connections")
    previous = await db_session.scalar(query)
    new = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEYS", new + "," + settings.PII_ENCRYPTION_KEYS)
    crypto.reset_key_cache()
    try:
        assert await crypto._rotate_linkedin(db_session, 1) == 1
        current = await db_session.scalar(query)
        assert current != previous
        assert json.loads(Fernet(new.encode()).decrypt(current.encode()))["access"] == "private-access"
    finally:
        crypto.reset_key_cache()

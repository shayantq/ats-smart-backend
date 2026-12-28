import asyncio
import hashlib
import hmac
import json
import os
import re
import smtplib
import time
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from app.core.config import settings
from app.tasks import campaign_delivery as worker
from tests.integration.test_campaigns import campaign, case, setup, crm_sessions, sql, BASE  # noqa:F401

MAIL = "/api/v1/campaign-mail/"


@pytest.fixture
async def due(campaign, monkeypatch):  # noqa:F811
    client, hr, _, other, draft, data, _ = campaign
    factory, args, *_ = data
    monkeypatch.setattr(settings, "CAMPAIGN_DELIVERY", True)
    monkeypatch.setattr(settings, "CAMPAIGN_API_ORIGIN", "https://example.org")
    monkeypatch.setattr(settings, "FRONTEND_ORIGIN", "https://example.org")
    monkeypatch.setattr(settings, "CAMPAIGN_WEBHOOK_KEY", uuid4().hex)
    cid = (await client.post(BASE, headers=hr, json=draft)).json()["id"]
    path = BASE + cid + "/"
    assert (await client.post(path + "approve/", headers=hr, json={"revision": 1})).status_code == 200
    args["cid"] = await sql(data, "UPDATE talent_campaigns SET state='scheduled',scheduled_at=now() RETURNING id")
    args["l"] = uuid4()
    await sql(
        data,
        """INSERT INTO campaign_dispatch(tenant_id,campaign_id,version,due_at,revision,lease)
        VALUES(:t,:cid,1,now(),2,:l)""",
    )
    messages = []
    monkeypatch.setattr(worker, "send_email", lambda **kw: messages.append(kw))
    return client, hr, other, path, data, dict(t=args["t"], c=args["cid"], l=args["l"]), messages


async def test_tracking(due):
    client, hr, other, path, data, args, messages = due
    await sql(data, "UPDATE campaign_permissions SET tracking=true")
    await asyncio.gather(*(worker.deliver(data[0], args) for _ in range(4)))
    assert len(messages) == 1

    def url(kind):
        return re.search(r"/api/v1/campaign-mail/" + kind + r"/\?token=[\w=-]+", messages[0]["html_body"])[0]

    assert (await client.get(url("click").replace("click", "unsubscribe"))).status_code == 404
    assert (await client.get(url("open") + "x")).status_code == 404
    for _ in range(2):
        assert (await client.get(url("open"))).headers["content-type"] == "image/gif"
    response = await client.get(url("click") + "&url=https://evil.example")
    assert response.headers["location"] == "https://example.org/"
    assert (await client.get(path + "statistics/", headers=other)).status_code == 404
    assert (await client.get(path + "recipients/?engagement=click", headers=other)).status_code == 404
    assert (await client.get(url("unsubscribe"))).status_code == 200
    assert await sql(data, "SELECT count(*) FROM campaign_suppressions") == 0
    for _ in range(2):
        assert (await client.post(url("unsubscribe"), content="List-Unsubscribe=One-Click")).status_code == 200
    await client.get(url("open"))
    stats = (await client.get(path + "statistics/", headers=hr)).json()
    assert {e["kind"]: (e["total"], e["people"]) for e in stats["trend"] if not e["day"]} == {
        "open": (2, 1),
        "click": (1, 1),
        "unsubscribe": (1, 1),
    }
    assert (await client.get(path + "recipients/?engagement=click", headers=hr)).json()["items"][0]["events"][
        "open"
    ] == 2
    assert await sql(data, "SELECT count(*) FROM campaign_permissions") == 0
    assert await sql(data, "SELECT count(*) FROM campaign_suppressions") == 1


async def test_failure_fence_and_receipt(due, monkeypatch):
    client, hr, _, path, data, args, messages = due
    errors = [smtplib.SMTPDataError(451, b"later"), TimeoutError()]

    def fake(**kw):
        messages.append(kw)
        raise errors.pop(0)

    monkeypatch.setattr(worker, "send_email", fake)
    assert await worker.deliver(data[0], args)
    assert await sql(data, "SELECT retry_at>now() FROM campaign_recipients")
    assert not await worker.deliver(data[0], args)
    await sql(data, "UPDATE campaign_recipients SET retry_at=now()")
    assert await worker.deliver(data[0], args)
    assert not await worker.deliver(data[0], args)
    assert len(messages) == 2 and "/open/" not in messages[0]["html_body"]
    assert await sql(data, "SELECT state FROM campaign_recipients") == "uncertain"
    attempt = await sql(data, "SELECT attempt FROM campaign_recipients")
    body = json.dumps(
        dict(attempt=str(attempt), kind="delivered", occurred_at=datetime.now(timezone.utc).isoformat())
    ).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(settings.CAMPAIGN_WEBHOOK_KEY.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert (await client.post(MAIL + "receipt/", content=body)).status_code == 403
    for _ in range(2):
        result = await client.post(
            MAIL + "receipt/", content=body, headers={"x-campaign-time": stamp, "x-campaign-signature": sig}
        )
        assert result.status_code == 204
    assert await sql(data, "SELECT count(*) FROM campaign_events") == 1
    stats = (await client.get(path + "statistics/", headers=hr)).json()["metrics"]
    assert stats["delivered"] == 1 and stats["accepted"] == 0
    assert worker.outcome(smtplib.SMTPDataError(550, b"bad")) == "failed"


async def test_crash_recovery(due, monkeypatch):
    _, _, _, _, data, args, messages = due

    def crash(**kw):
        messages.append(kw)
        raise asyncio.CancelledError

    monkeypatch.setattr(worker, "send_email", crash)
    with pytest.raises(asyncio.CancelledError):
        await worker.deliver(data[0], args)
    assert await sql(data, "SELECT state FROM campaign_recipients") == "claimed"
    await sql(data, "UPDATE campaign_recipients SET updated_at=now()-interval '6 minutes'")
    await sql(data, "UPDATE campaign_dispatch SET available_at=now()+interval '1 hour'")
    assert await worker.dispatch_campaigns(data[0]) == 0
    assert await sql(data, "SELECT state FROM campaign_recipients") == "uncertain"
    assert not await worker.deliver(data[0], args)
    assert len(messages) == 1


async def test_stale_lease_cancel(due):
    client, hr, _, path, data, args, messages = due
    assert not await worker.deliver(data[0], dict(args, l=uuid4()))
    assert (await client.post(path + "cancel/", headers=hr, json={"revision": 2})).status_code == 200
    assert not await worker.deliver(data[0], args)
    assert not messages


async def test_consent_revocation(due):
    client, hr, _, path, data, args, messages = due
    await sql(data, "DELETE FROM campaign_permissions")
    assert not await worker.deliver(data[0], args)
    assert not messages
    assert (await client.get(path + "statistics/", headers=hr)).json()["groups"][0]["state"] == "suppressed"


async def test_shared_rate(monkeypatch):
    url = os.getenv("TEST_CRM_REDIS_URL")
    if not url:
        pytest.skip("isolated Redis required")
    monkeypatch.setattr(settings, "CAMPAIGN_RATE", 10)
    monkeypatch.setattr(settings, "CAMPAIGN_PROVIDER", uuid4().hex)
    start = time.monotonic()

    async def slot():
        async with Redis.from_url(url) as store:
            return await worker.throttle(store, start + 10)

    assert all(await asyncio.gather(*(slot() for _ in range(8))))
    assert time.monotonic() - start >= 0.69

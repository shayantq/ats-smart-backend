import asyncio
import re
import fakeredis

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models import User, Company
from app.tasks import invitations, rediscovery
from tests.integration.conftest import auth_headers
from tests.integration.test_rediscovery import case, crm_sessions, setup, publish, sql, REV  # noqa:F401


@pytest.fixture
async def flow(case, monkeypatch, fake_redis_server):  # noqa:F811
    store = fakeredis.FakeAsyncRedis(server=fake_redis_server, decode_responses=True)
    monkeypatch.setattr("app.core.sessions.get_redis_client", lambda: store)
    factory, args, *_ = case
    await publish(case)
    await sql(case, "UPDATE talent_matching_grants SET invitations=true")
    await rediscovery.process(factory, args["t"], args["j"], await sql(case, REV))
    async with factory.begin() as db:
        hr = auth_headers(await db.get(User, args["u"]))
        owner = auth_headers(await db.scalar(select(User).where(User.role == "Candidate")))
    messages = []
    monkeypatch.setattr(invitations, "send_email", lambda **kw: messages.append(kw["text_body"]))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        base = f"/api/v1/jobs/{args['j']}/"

        async def send():
            return await client.post(
                base + "invite-candidate/",
                headers=hr,
                json={"revision": str(await sql(case, REV)), "candidate_id": str(args["c"])},
            )

        async def decide(action, token):
            return await client.post("/api/v1/job-invitations/" + action + "/", headers=owner, content=token)

        async def deliver():
            i = await sql(case, "SELECT id FROM job_invitations")
            await asyncio.gather(*(invitations.deliver(factory, args["t"], args["u"], i) for _ in range(2)))
            assert len(messages) == 1
            return re.findall("#job-invite=(.*)", messages[0])[0]

        yield case, client, hr, owner, base, send, deliver, decide


async def test_isolation_and_uncertain_delivery(flow, monkeypatch):
    data, client, hr, owner, base, send, deliver, decide = flow
    factory, args, *_ = data
    async with factory.begin() as db:
        outsider = User(email="outside@example.org", password_hash="!", role="Admin")
        db.add(outsider)
        await db.flush()
        company = Company(name="Other", owner_id=outsider.id)
        db.add(company)
        await db.flush()
        outsider.tenant_id = company.id
        other = auth_headers(outsider)
    assert (await client.get(base + "suggested-talent/", headers=other)).status_code == 404
    ranked = await client.get(base + "suggested-talent/", headers=hr)
    assert ranked.status_code == 200
    member = ranked.json()["items"][0]["membership"]
    assert member["id"] == str(args["m"])
    assert member["name"] and member["pool_id"]
    await sql(data, "UPDATE talent_matching_grants SET invitations=false")
    assert (await send()).status_code == 409
    await sql(data, "UPDATE talent_matching_grants SET invitations=true")
    created = await send()
    path = base + "invitations/" + created.json()["id"] + "/"
    assert (await client.get(path, headers=other)).status_code == 404
    calls = []

    def timeout(**kw):
        calls.append(True)
        raise TimeoutError()

    monkeypatch.setattr(invitations, "send_email", timeout)
    for _ in range(2):
        await invitations.deliver(factory, args["t"], args["u"], await sql(data, "SELECT id FROM job_invitations"))
    assert len(calls) == 1
    assert (await client.get(path, headers=hr)).json()["state"] == "uncertain"


async def test_campaign_conversion(flow, monkeypatch):
    from uuid import uuid4
    from app.core import campaigns
    from app.tasks import campaign_delivery

    data, client, hr, _, _, send, deliver, decide = flow
    args = data[1]
    assert (await send()).status_code == 202
    await deliver()
    async with data[0].begin() as db:
        assert await campaigns.grant_member(db, dict(tenant_id=args["t"], member_id=args["m"], email="person@test"))
    await sql(data, "UPDATE campaign_permissions SET tracking=true")
    base = "/api/v1/campaigns/"
    draft = dict(
        name="آزمایش", body="سلام", subject="خبر", audience=dict(pools=[str(args["p"])], job_id=str(args["j"]))
    )
    path = base + (await client.post(base, headers=hr, json=draft)).json()["id"] + "/"
    assert (await client.post(path + "approve/", headers=hr, json={"revision": 1})).status_code == 200
    args["cid"] = await sql(data, "UPDATE talent_campaigns SET state='scheduled',scheduled_at=now() RETURNING id")
    args["lease"] = uuid4()
    await sql(
        data,
        """INSERT INTO campaign_dispatch(tenant_id,campaign_id,version,due_at,revision,lease)
        VALUES(:t,:cid,1,now(),2,:lease)""",
    )
    sent = []
    monkeypatch.setattr(campaign_delivery, "send_email", lambda **kw: sent.append(kw))
    assert await campaign_delivery.deliver(data[0], dict(t=args["t"], c=args["cid"], l=args["lease"]))
    link = re.findall(r"/api/v1/campaign-mail/click/\?token=[\w=-]+", sent[0]["text_body"])[0]
    redirect = await client.get(link)
    token = redirect.headers["location"].split("#job-invite=")[1]
    assert (await decide("accept", token)).status_code == 200
    metrics = (await client.get(path + "statistics/", headers=hr)).json()["metrics"]
    assert metrics["applied"] == 1 and metrics["hired"] == 0


async def test_accept(flow):
    data, client, hr, owner, base, send, deliver, decide = flow
    assert (await client.get(base + "suggested-talent/", headers=owner)).status_code == 403
    listed = await client.get(base + "suggested-talent/", headers=hr)
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"][0]["can_invite"]
    results = await asyncio.gather(send(), send())
    assert sorted(x.status_code for x in results) == [202, 409]
    token = await deliver()
    async with data[0].begin() as db:
        stranger = User(email="other@example.org", password_hash="!", role="Candidate")
        db.add(stranger)
        await db.flush()
        wrong = auth_headers(stranger)
    assert (await client.post("/api/v1/job-invitations/accept/", headers=wrong, content=token)).status_code == 409
    assert (await decide("review", token + "a")).status_code == 409
    assert (await decide("review", token)).status_code == 200
    assert await sql(data, "SELECT count(*) FROM applications WHERE job_id=:j") == 0
    results = await asyncio.gather(decide("accept", token), decide("accept", token))
    assert sorted(x.status_code for x in results) == [200, 409]
    assert (await decide("reject", token)).status_code == 409
    assert (
        await sql(
            data,
            """SELECT count(*) FROM applications a JOIN status_history h ON h.application_id=a.id
        WHERE a.job_id=:j AND a.current_status='Applied' AND h.old_status='Draft' AND h.new_status='Applied'
        AND a.source='talent_pool'""",
        )
        == 1
    )
    assert (await client.get(base + "suggested-talent/", headers=hr)).json()["invitations"][0]["state"] == "accepted"
    duplicate = await client.post(
        "/api/v1/resumes/upload",
        headers=owner,
        data={"job_id": str(data[1]["j"])},
        files={"file": ("test.pdf", b"%PDF-1.4", "application/pdf")},
    )
    assert duplicate.status_code == 409


@pytest.mark.parametrize("action", ["reject", "block", "expire", "close", "withdraw", "stale", "consent"])
async def test_ineligible(flow, action):
    data, client, hr, owner, base, send, deliver, decide = flow
    assert (await send()).status_code == 202
    token = await deliver()
    if action in ("reject", "block"):
        assert (await decide(action, token)).status_code == 200
    else:
        await sql(
            data,
            dict(
                expire="UPDATE job_invitations SET expires_at=now()",
                consent="UPDATE talent_pool_members SET consent_expires_at=clock_timestamp() WHERE id=:m",
                close="UPDATE jobs SET status='Closed' WHERE id=:j",
                stale="UPDATE jobs SET title='New' WHERE id=:j",
                withdraw="DELETE FROM talent_matching_grants WHERE member_id=:m",
            )[action],
        )
    assert (await decide("accept", token)).status_code == 409
    assert await sql(data, "SELECT count(*) FROM applications WHERE job_id=:j") == 0

import asyncio
from time import perf_counter
from datetime import timedelta
from uuid import uuid4

import fakeredis
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.core import campaigns
from app.core.crypto import encrypt_text
from app.main import app
from app.models import User, Company
from tests.integration.conftest import auth_headers
from tests.integration.test_pool_consent import case, crm_sessions, setup, run, links, sql, BASE as CONSENT  # noqa:F401

BASE = "/api/v1/campaigns/"


@pytest.fixture
async def campaign(case, monkeypatch, fake_redis_server):  # noqa:F811
    store = fakeredis.FakeAsyncRedis(server=fake_redis_server, decode_responses=True)
    monkeypatch.setattr("app.core.sessions.get_redis_client", lambda: store)
    factory, args, messages, _, _ = case
    await run(case)
    token, leave = links(messages)
    async with factory.begin() as db:
        hr = auth_headers(await db.get(User, args["u"]))
        owner = auth_headers(await db.scalar(select(User).where(User.role == "Candidate")))
        outsider = User(email="outside@example.org", password_hash="!", role="Admin")
        db.add(outsider)
        await db.flush()
        company = Company(name="Other", owner_id=outsider.id)
        db.add(company)
        await db.flush()
        outsider.tenant_id = company.id
        other = auth_headers(outsider)
    draft = dict(
        name="آزمایش",
        body="<p>سلام {{name}}</p>",
        subject="خبرهای {{organization}}",
        audience=dict(pools=[str(args["p"])]),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            CONSENT + "confirm/?campaigns=true", headers={"Content-Type": "text/plain"}, content=token
        )
        assert response.status_code == 200
        assert await sql(case, "SELECT count(*) FROM talent_matching_grants") == 0
        yield client, hr, owner, other, draft, case, leave


async def test_tracking_withdrawal_is_independent(campaign):
    client, _, _, _, _, data, leave = campaign
    await sql(data, "UPDATE campaign_permissions SET tracking=true")

    async def post(action):
        return await client.post(CONSENT + action + "/", headers={"Content-Type": "text/plain"}, content=leave)

    assert (await post("review")).json()["tracking"]
    assert (await post("stop-tracking")).status_code == 200
    after = (await post("review")).json()
    assert not after["tracking"] and after["campaigns"] and not after["suppressed"]


async def test_lifecycle(campaign):
    client, hr, owner, other, draft, data, leave = campaign
    assert (await client.post(BASE, headers=owner, json=draft)).status_code == 403
    assert (await client.post(BASE, headers=other, json=draft)).status_code == 404
    assert (await client.post(BASE + "preview/", headers=hr, json=draft)).json()["audience"]["total"] == 1
    created = await client.post(BASE, headers=hr, json=draft)
    path = BASE + created.json()["id"] + "/"
    assert (await client.get(path, headers=other)).status_code == 404
    assert (await client.get(BASE, headers=other)).json()["items"] == []
    assert (await client.get(BASE + "sources/", headers=other)).json() == []
    assert (await client.get(BASE + "sources/", headers=hr)).json()
    revision = 1

    async def action(op, **extra):
        return await client.post(path + op + "/", headers=hr, json=dict(revision=revision, **extra))

    assert (await action("schedule")).status_code == 409
    updated = await client.put(path, headers=hr, json=dict(draft, subject="نسخه دوم", revision=1))
    assert updated.json()["version"] == 2
    assert len((await client.get(path + "versions/", headers=hr)).json()) == 2
    revision = 2
    approvals = await asyncio.gather(action("approve"), action("approve"))
    assert sorted(x.status_code for x in approvals) == [200, 409]
    revision = 3
    assert (await client.put(path, headers=hr, json=dict(draft, revision=3))).status_code == 409
    now = await sql(data, "SELECT now()")
    assert now is not None
    assert (await action("schedule", scheduled_at=now.isoformat())).status_code == 422
    assert (await action("schedule", scheduled_at=(now + timedelta(days=400)).isoformat())).status_code == 409
    assert (await action("schedule", scheduled_at=(now + timedelta(hours=1)).isoformat())).status_code == 200
    revision = 4
    assert (await action("pause")).status_code == 200
    assert await sql(data, "SELECT count(*) FROM campaign_dispatch") == 0
    revision = 5
    assert (await action("resume")).status_code == 200
    assert await sql(data, "SELECT count(*) FROM campaign_dispatch") == 1
    assert (await client.get(path + "recipients/", headers=hr)).json()["items"][0]["state"] == "pending"
    assert (
        await client.post(CONSENT + "stop-campaigns/", headers={"Content-Type": "text/plain"}, content=leave)
    ).status_code == 200
    stats = (await client.get(path + "statistics/", headers=hr)).json()
    assert stats["groups"][0]["state"] == "suppressed"
    assert await sql(data, "SELECT count(*) FROM campaign_suppressions") == 1
    revision = 6
    assert (await action("cancel")).status_code == 200
    assert await sql(data, "SELECT count(*) FROM campaign_dispatch") == 0


async def test_sources_and_contract(campaign):
    client, hr, _, _, draft, data, _ = campaign
    factory, args, *_ = data
    for email in ["person@test", "another@example.org"]:
        args.update(imp=uuid4(), s=uuid4(), payload=encrypt_text('{"skills":["FastAPI"],"email":"' + email + '"}'))
        await sql(
            data,
            """INSERT INTO sourcing_imports(id,tenant_id,user_id,pool_id,kind,state,fingerprint,expires_at,due_at)
            VALUES(:imp,:t,:u,:p,'json','completed',CAST(:imp AS uuid)::text,now()+interval '1 day',NULL)""",
        )
        await sql(
            data,
            """INSERT INTO sourced_candidates(id,tenant_id,pool_id,import_id,profile,indexed)
            VALUES(:s,:t,:p,:imp,:payload,true)""",
        )
        async with factory.begin() as db:
            now = await db.scalar(text("SELECT now()"))
            assert await campaigns.verified_source_permission(
                db, args["t"], args["s"], uuid4(), now, now + timedelta(hours=3)
            )

    async def count():
        return (await client.post(BASE + "preview/", headers=hr, json=draft)).json()["audience"]["total"]

    assert await count() == 2
    draft["audience"].update(skills=["Python"], sources=["linkedin"])
    assert await count() == 2
    draft["audience"]["job_id"] = str(await sql(data, "SELECT job_id FROM applications WHERE id=:a"))
    assert await count() == 1
    draft["audience"].pop("job_id")
    draft["audience"]["min_years"] = 2
    assert await count() == 0
    draft["audience"]["min_years"] = 0
    cid = (await client.post(BASE, headers=hr, json=draft)).json()["id"]
    path = BASE + cid + "/"
    assert (await client.post(path + "approve/", headers=hr, json={"revision": 1})).status_code == 200
    async with factory.begin() as db:
        c = await db.scalar(text("""UPDATE talent_campaigns SET state='scheduled',scheduled_at=now() RETURNING id"""))
        rid = await db.scalar(text("SELECT id FROM campaign_recipients LIMIT 1"))
        result = await campaigns.delivery_contract(db, args["t"], c, 2, rid)
        assert result and "email" in result
        await campaigns.suppress(db, args["t"], result["email"])
        assert await campaigns.delivery_contract(db, args["t"], c, 2, rid) is None


async def test_bulk_snapshot(campaign):
    client, hr, _, _, draft, data, _ = campaign
    factory, args, *_ = data
    items = []
    for n in range(500):
        email = f"bulk{n}@example.org"
        items.append(
            dict(
                args,
                imp=uuid4(),
                s=uuid4(),
                address=campaigns.address_key(args["t"], email),
                payload=encrypt_text('{"skills":["FastAPI"],"email":"' + email + '"}'),
            )
        )
    async with factory.begin() as db:
        await db.execute(
            text(
                """INSERT INTO sourcing_imports(id,tenant_id,user_id,pool_id,kind,state,fingerprint,expires_at,due_at)
            VALUES(:imp,:t,:u,:p,'json','completed',CAST(:imp AS uuid)::text,now()+interval '1 day',NULL)"""
            ),
            items,
        )
        await db.execute(
            text(
                """INSERT INTO sourced_candidates(id,tenant_id,pool_id,import_id,profile,indexed)
            VALUES(:s,:t,:p,:imp,:payload,true)"""
            ),
            items,
        )
        await db.execute(
            text(
                """INSERT INTO campaign_permissions(tenant_id,sourced_id,address,granted_at,expires_at)
            VALUES(:t,:s,:address,now(),now()+interval '1 day')"""
            ),
            items,
        )
    path = BASE + (await client.post(BASE, headers=hr, json=draft)).json()["id"] + "/"
    start = perf_counter()
    assert (await client.post(BASE + "preview/", headers=hr, json=draft)).json()["audience"]["total"] == 501
    middle = perf_counter()
    assert (await client.post(path + "approve/", headers=hr, json={"revision": 1})).status_code == 200
    print("501 preview/approval seconds", middle - start, perf_counter() - middle)
    assert (await client.get(path + "statistics/", headers=hr)).json()["total"] == 501
    first = (await client.get(path + "recipients/", headers=hr)).json()
    second = (await client.get(path + "recipients/?cursor=" + first["next"], headers=hr)).json()
    assert len({r["id"] for r in first["items"] + second["items"]}) == 50


async def test_segment_tags_and_snapshot(campaign):
    client, hr, owner, other, draft, data, _ = campaign
    url = BASE + "audience/"
    assert (await client.post(url, headers=owner, json=draft["audience"])).status_code == 403
    tag = await sql(
        data,
        """INSERT INTO candidate_tags(id,tenant_id,name,created_by)
         VALUES(gen_random_uuid(),:t,'API',:u) RETURNING id""",
    )
    draft["audience"]["tags"] = [str(tag)]
    assert (await client.post(url, headers=other, json=draft["audience"])).status_code == 404
    assert (await client.post(url, headers=hr, json=draft["audience"])).json()["total"] == 0
    await sql(
        data,
        """INSERT INTO candidate_tag_links(id,tenant_id,candidate_id,application_id,tag_id,added_by)
        SELECT gen_random_uuid(),:t,candidate_id,id,(SELECT id FROM candidate_tags WHERE tenant_id=:t AND name='API'),:u
        FROM applications WHERE id=:a""",
    )
    counts = (await client.post(url, headers=hr, json=draft["audience"])).json()
    assert counts["total"] == 1
    created = (await client.post(BASE, headers=hr, json=draft)).json()
    path = BASE + created["id"] + "/approve/"
    assert len((await client.get(BASE + "?search=آزمایش&status=draft", headers=hr)).json()["items"]) == 1
    assert not (await client.get(BASE + "?search=absent", headers=hr)).json()["items"]
    payload = dict(revision=created["revision"], audience_version="0" * 64)
    assert (await client.post(path, headers=hr, json=payload)).status_code == 409
    assert await sql(data, "SELECT count(*) FROM campaign_recipients") == 0
    payload["audience_version"] = counts["audience_version"]
    assert (await client.post(path, headers=hr, json=payload)).status_code == 200

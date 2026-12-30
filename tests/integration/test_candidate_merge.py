import asyncio
import json
import time
from uuid import uuid4, UUID

import pytest
from sqlalchemy import text

from app.core import candidate_identity as index, candidate_merge as engine, sourcing, crypto
from app.core.tenancy import TenantContext, use_tenant_context
from app.models import TalentPool, Resume
from app.tasks.linkedin_import import process
from tests.integration.test_mention_delivery import setup, crm_sessions  # noqa:F401
from tests.integration.test_linkedin_api import linked, flow, provider, signing  # noqa:F401
from tests.integration.test_sourcing import team, BASE, document  # noqa:F401
from tests.integration.test_talent_pools import create
from tests.integration.test_recommendations import reject
from tests.integration.test_pool_consent import INSERT

MERGE = "/api/v1/candidates/merge/"


def request_body(result, **choices) -> dict:
    view = result["conflict"]
    target = view["existing"][0]
    return dict(
        job_id=str(result["job_id"]),
        target_id=target["target_id"],
        target_type=target["target_type"],
        revision=view["revision"],
        confirm=True,
        choices=choices,
    )


@pytest.mark.parametrize(
    "key,left,right",
    [
        ("phone", "۰۹۱۲۱۲۳۴۵۶۷", "+98 (912) 123-4567"),
        ("phone", "0044 20 7946 0958", "+442079460958"),
        ("email", " Alice@EXAMPLE.org ", "alice@example.org"),
        ("linkedin_url", "https://ir.linkedin.com/in/Alice/?trk=abc", "linkedin.com/in/alice"),
    ],
)
def test_normalization(key, left, right):
    assert index.normalize(key, left) and index.normalize(key, left) == index.normalize(key, right)
    assert index.tokens(uuid4(), {key: left}) != index.tokens(uuid4(), {key: right})
    assert not index.normalize(key, "invalid")
    assert index.normalize("email", "a+b@test.org") != index.normalize("email", "a@test.org")


@pytest.fixture
async def registered(team, make_application, db_session):  # noqa:F811
    app, user, _ = await make_application()
    phone = "۰۹۱۲۱۲۳۴۵۶۷"
    await db_session.execute(
        text("update candidates set phone=:phone,skills=ARRAY['Python'] where id=:c"),
        {"phone": crypto.encrypt_text(phone), "c": app.candidate_id},
    )
    resume = Resume(
        tenant_id=team.tid,
        candidate_id=app.candidate_id,
        file_url="private",
        parsed_data={"personal_info": {"linkedin_url": "https://www.linkedin.com/in/Example"}},
    )
    db_session.add(resume)
    await db_session.flush()
    app.resume_id = resume.id
    await db_session.commit()
    return app.candidate_id, user.email, app.id, resume.id


async def test_registered(registered, team, client, db_session):  # noqa:F811
    cid, email, app, resume = registered
    data = {
        **team.data,
        "profile": {
            "phone": "+989121234567",
            "email": email.upper(),
            "skills": ["SQL"],
            "linkedin_url": "linkedin.com/in/example/?ref=hr",
            "first_name": "مریم",
        },
    }
    r = await client.post(BASE, headers=team.h, json=data)
    assert r.status_code == 409, r.text
    existing = r.json()["conflict"]["existing"]
    assert existing[0]["target_id"] == str(cid) and existing[0]["reasons"] == ["email", "linkedin_url", "phone"]
    assert "private" not in r.text and email not in r.text
    body = request_body(r.json(), skills="union", first_name="incoming", phone="existing", email="existing")
    assert (await client.post(MERGE, headers=team.h, json={**body, "confirm": False})).status_code == 422
    assert (await client.post(MERGE, headers=team.h, json={**body, "choices": {}})).status_code == 422
    assert (await client.post(MERGE, headers=team.other, json=body)).status_code == 403
    assert (await client.post(MERGE, headers=team.peer, json=body)).status_code == 404
    assert (await client.get(r.headers["location"], headers=team.peer)).status_code == 404
    for _ in range(2):
        result = await client.post(MERGE, headers=team.h, json=body)
        assert result.status_code == 200, result.text
    assert (await client.post(MERGE, headers=team.h, json={**body, "choices": {}})).status_code == 409
    combined = await engine.projection(db_session, team.tid, cid, True)
    assert combined and combined["skills"] == ["Python", "SQL"] and combined["first_name"] == "مریم"
    followup = await client.post(BASE, headers=team.h, json={**team.data, "profile": {"email": email}})
    assert followup.status_code == 409
    assert "first_name" not in followup.json()["conflict"]["existing"][0]["profile"]
    assert "مریم" not in followup.text
    status = await client.get(r.headers["location"], headers=team.h)
    assert status.json()["merge"]["provenance"]["skills"] == ["registered", body["job_id"]]
    assert "مریم" not in status.text
    assert await db_session.scalar(text("select resume_id from applications where id=:id"), {"id": app}) == resume
    assert await db_session.scalar(text("select count(*) from audit where action='linkedin.import.merged'")) == 1
    assert await db_session.scalar(text("select count(*) from users where email=:email"), {"email": email}) == 1
    assert not await db_session.scalar(text("select count(*) from talent_pool_members"))
    assert not await db_session.scalar(text("select count(*) from sourced_candidates"))
    assert (await client.delete(r.headers["location"], headers=team.h)).status_code == 204
    original = await engine.projection(db_session, team.tid, cid, True)
    assert original and original["skills"] == ["Python"] and original["first_name"] == "Sara"


async def test_async_pdf_merge(team, client, db_session):  # noqa:F811
    original = await client.post(
        BASE, headers=team.h, json={**team.data, "profile": {"email": "jane@example.org", "skills": ["Go"]}}
    )
    await team.run(original.json()["job_id"])
    pdf = await client.post(
        BASE,
        headers=team.h,
        data={"pool_id": team.data["pool_id"]},
        files={"file": ("a.pdf", document(), "application/pdf")},
    )
    await team.run(pdf.json()["job_id"])
    r = await client.get(pdf.headers["location"], headers=team.h)
    assert r.status_code == 409 and "jane" not in r.text
    assert r.json()["conflict"]["existing"][0]["reasons"] == ["email"]
    body = request_body(r.json(), skills="union")
    assert (await client.post(MERGE, headers=team.h, json=body)).status_code == 200
    view = await engine.projection(db_session, team.tid, UUID(body["target_id"]), False)
    assert view and view["skills"] == ["Go", "FastAPI", "SQL"]
    assert await db_session.scalar(text("select consent_state from sourced_candidates")) == "pending"
    report = (await client.get("/api/v1/analytics/sources", headers=team.h)).json()["items"][0]
    assert report["candidates"] == report["pdf"] == report["json"] == report["merges"] == 1
    assert report["accepted"] == 2
    matched = await client.post(BASE, headers=team.h, json={**team.data, "profile": {"phone": "+12025550182"}})
    assert matched.status_code == 409 and matched.json()["conflict"]["existing"][0]["target_id"] == body["target_id"]
    assert (await client.delete(original.headers["location"], headers=team.h)).status_code == 204
    assert not await db_session.scalar(text("select count(*) from candidate_keys"))


async def test_later_application(team, client, db_session, make_application):  # noqa:F811
    first = await client.post(BASE, headers=team.h, json=team.data)
    await team.run(first.json()["job_id"])
    url = first.headers["location"] + "review/"
    assert (await client.post(url, headers=team.h)).status_code == 200
    app, user, _ = await make_application()
    cid = app.candidate_id
    user.email = "example@example.org"
    await db_session.commit()
    assert (await client.post(url, headers=team.peer)).status_code == 404
    response = await client.post(url, headers=team.h)
    assert response.status_code == 409, response.text
    body = request_body(response.json())
    assert body["target_id"] == str(cid) and len(response.json()["conflict"]["existing"]) == 1
    assert (await client.post(MERGE, headers=team.h, json=body)).status_code == 200
    assert await db_session.scalar(text("select count(*) from sourced_candidates where consent_state='pending'")) == 1
    assert len((await client.get(team.path + "sourced/", headers=team.h)).json()["items"]) == 1
    assert await db_session.scalar(text("select count(*) from candidate_keys")) == 1
    await db_session.execute(text("update users set anonymized_at=now() where email='example@example.org'"))
    assert not await db_session.scalar(text("select count(*) from sourced_candidates"))


async def test_multiple_and_stale(team, registered, client, db_session):  # noqa:F811
    cid, email, _, _ = registered
    first = await client.post(BASE, headers=team.h, json=team.data)
    await team.run(first.json()["job_id"])
    result = await client.post(
        BASE, headers=team.h, json={**team.data, "profile": {"email": "example@example.org", "phone": "+989121234567"}}
    )
    assert result.status_code == 409 and result.json()["conflict"]["multiple"]
    body = request_body(result.json(), phone="incoming", email="incoming")
    assert (await client.post(MERGE, headers=team.h, json=body)).status_code == 409
    await db_session.execute(text("update candidates set phone=null where id=:id"), {"id": cid})
    await db_session.commit()
    body["choices"] = {"email": "existing", "phone": "existing"}
    assert (await client.post(MERGE, headers=team.h, json=body)).status_code == 409
    view = (await client.get(result.headers["location"], headers=team.h)).json()["conflict"]
    assert not view["multiple"] and view["revision"] != body["revision"]
    assert not await db_session.scalar(text("select count(*) from candidate_reviews where confirmed_by is not null"))


async def test_authorized_import(linked, client, make_application, db_session):  # noqa:F811
    h = linked.flow.h
    path = await create(client, h, "حساب مجاز")
    pool = path.split("/")[-2]
    endpoint = BASE + "from-api/?pool_id=" + pool
    assert (await client.post(endpoint, headers=h)).status_code == 202
    assert linked.calls == ["Bearer private-access"]
    app, user, _ = await make_application()
    cid = app.candidate_id
    linked.data["email"] = user.email
    result = await client.post(endpoint, headers=h)
    assert result.status_code == 409, result.text
    assert result.json()["conflict"]["existing"][0]["target_id"] == str(cid)
    assert (await client.post(BASE + "from-api/?pool_id=" + str(uuid4()), headers=h)).status_code == 404
    assert len(linked.calls) == 2
    data = (await client.get("/api/v1/analytics/sources?source=linkedin", headers=h)).json()["items"][0]
    assert data["api"] == 2 and data["conflicts"] == 1 and data["candidates"] == 0


async def test_retention_and_history(team, client, db_session, make_application):  # noqa:F811
    app, user, _ = await make_application(status="Technical Interview")
    cid, mail, aid = app.candidate_id, user.email, app.id
    assert (await reject(client, team.h, aid, "Technical Interview")).status_code == 200
    args = dict(
        c=cid,
        t=team.tid,
        u=team.uid,
        a=aid,
        p=UUID(team.data["pool_id"]),
        tag=uuid4(),
        note=crypto.encrypt_text("private-note"),
    )
    await db_session.execute(text(INSERT), args)
    await db_session.execute(
        text(
            """INSERT INTO candidate_notes(id,tenant_id,author_id,application_id,candidate_id,content)
        VALUES(gen_random_uuid(),:t,:u,:a,:c,:note)"""
        ),
        args,
    )
    await db_session.execute(
        text("INSERT INTO candidate_tags(id,tenant_id,created_by,name) VALUES(:tag,:t,:u,'test')"), args
    )
    await db_session.execute(
        text(
            """INSERT INTO candidate_tag_links(id,tenant_id,tag_id,added_by,application_id,candidate_id)
        VALUES(gen_random_uuid(),:t,:tag,:u,:a,:c)"""
        ),
        args,
    )
    await db_session.commit()

    async def snapshot():
        tables = (
            "talent_pool_members",
            "pool_consent_events",
            "candidate_notes",
            "candidate_tags",
            "candidate_tag_links",
            "status_history",
            "applications",
            "talent_recommendations",
        )
        return [await db_session.scalar(text(f"SELECT jsonb_agg(r) FROM {table} r")) for table in tables]

    before = await snapshot()
    assert all(before)
    data = {**team.data, "profile": {"email": mail, "headline": "Engineer"}}
    result = await client.post(BASE, headers=team.h, json=data)
    assert "private-note" not in result.text and result.status_code == 409
    body = request_body(result.json())
    assert (await client.post(MERGE, headers=team.h, json=body)).status_code == 200
    assert await snapshot() == before
    await db_session.execute(text("UPDATE talent_pool_members SET consent_state='withdrawn'"))
    await db_session.commit()
    data["profile"]["headline"] = "New"
    blocked = await client.post(BASE, headers=team.h, json=data)
    assert blocked.status_code == 409 and blocked.json()["conflict"]["blocked"]
    assert str(cid) not in blocked.text
    assert (await client.post(MERGE, headers=team.h, json=body)).status_code == 409
    await db_session.execute(text("UPDATE users SET anonymized_at=now() WHERE email=:email"), {"email": mail})
    assert not await db_session.scalar(text("select count(*) from candidate_keys"))
    assert not await db_session.scalar(text("select count(*) from candidate_reviews"))


async def test_same_profile_different_org(team, client, db_session):  # noqa:F811
    other = await create(client, team.peer, "استخر دوم")
    data = {**team.data, "pool_id": other.split("/")[-2]}
    first = await client.post(BASE, headers=team.h, json=team.data)
    await team.run(first.json()["job_id"])
    second = await client.post(BASE, headers=team.peer, json=data)
    assert second.status_code == 202 and first.json()["job_id"] != second.json()["job_id"]
    assert (await client.get(first.headers["location"], headers=team.peer)).status_code == 404
    assert not await db_session.scalar(text("select count(*) from candidate_reviews"))


async def test_multiple_not_erased_by_one_account(team, registered, client, db_session):  # noqa:F811
    _, mail, _, _ = registered
    first = await client.post(BASE, headers=team.h, json=team.data)
    await team.run(first.json()["job_id"])
    data = {**team.data, "profile": {"email": "example@example.org", "phone": "+989121234567"}}
    r = await client.post(BASE, headers=team.h, json=data)
    assert r.json()["conflict"]["multiple"]
    await db_session.execute(text("UPDATE users SET anonymized_at=now() WHERE email=:email"), {"email": mail})
    await db_session.commit()
    view = await client.get(r.headers["location"], headers=team.h)
    assert view.status_code == 409 and len(view.json()["conflict"]["existing"]) == 1
    assert view.json()["conflict"]["existing"][0]["target_type"] == "sourced"
    assert await db_session.scalar(text("select count(*) from sourced_candidates")) == 1


async def test_backfill_and_index_load(team, client, db_session):  # noqa:F811
    pool = UUID(team.data["pool_id"])
    size = 2500
    rows = [
        dict(
            id=uuid4(),
            t=team.tid,
            u=team.uid,
            p=pool,
            h=str(i),
            value=crypto.encrypt_text(json.dumps({"email": f"person{i}@example.org"})),
        )
        for i in range(size)
    ]
    await db_session.execute(
        text(
            """INSERT INTO sourcing_imports(id,tenant_id,user_id,pool_id,kind,
        fingerprint,state,due_at,expires_at) VALUES(:id,:t,:u,:p,'json',:h,'completed',NULL,now()+interval '1 day')"""
        ),
        rows,
    )
    await db_session.execute(
        text(
            """INSERT INTO sourced_candidates(tenant_id,pool_id,import_id,profile)
        VALUES(:t,:p,:id,:value)"""
        ),
        rows,
    )
    await db_session.commit()
    start = time.monotonic()
    response = await client.post(
        BASE, headers=team.h, json={**team.data, "profile": {"email": "PERSON2499@example.org"}}
    )
    elapsed = time.monotonic() - start
    assert response.status_code == 409, response.text
    assert await db_session.scalar(text("select count(*) from candidate_keys")) == size
    stats = (await client.get("/api/v1/analytics/sources", headers=team.h)).json()["items"][0]
    assert stats["candidates"] == stats["accepted"] == size and stats["conflicts"] == 1
    await db_session.execute(text("ANALYZE candidate_keys"))
    start = time.monotonic()
    for i in range(100):
        hits = await index.lookup(db_session, team.tid, {"email": f"person{i*23}@example.org"})
        assert len(hits) == 1
    print("Load backfill2500", round(elapsed, 3), "lookup100", round(time.monotonic() - start, 3))
    for table in ("candidate_reviews", "identity_dirty", "candidate_keys"):
        assert not await db_session.scalar(text(f"SELECT has_table_privilege('ats_app','{table}','SELECT')"))
        assert not await db_session.scalar(text(f"SELECT has_table_privilege('ats_app','{table}','INSERT')"))


async def test_concurrent_and_rollback(setup, monkeypatch):  # noqa:F811
    factory, actor, app, _ = setup
    pool = uuid4()
    async with factory.begin() as db:
        db.add(TalentPool(id=pool, tenant_id=actor.tenant, name="گروه", created_by=actor.user))
    ctx = TenantContext("tenant", actor.tenant, actor.user)

    async def send(n):
        extra = dict(linkedin_url="https://linkedin.com/in/rollback") if n == 12 else {}
        with use_tenant_context(ctx):
            async with factory() as db:
                return await sourcing.submit(
                    db,
                    actor,
                    pool,
                    "json",
                    json.dumps(
                        {"first_name": f"test {n}", "email": "new@example.org", "phone": "+442079460958", **extra}
                    ).encode(),
                )

    jobs = await asyncio.gather(*(send(i) for i in range(8)))
    await asyncio.gather(*(process(factory, actor.tenant, actor.user, j["job_id"]) for j in jobs))
    async with factory.begin() as db:
        assert await db.scalar(text("select count(*) from sourced_candidates")) == 1
        assert await db.scalar(text("select count(*) from candidate_reviews")) == 7
    conflict = await send(12)
    body = request_body(conflict, first_name="incoming")

    async def confirm():
        with use_tenant_context(ctx):
            async with factory() as db:
                return await engine.merge(db, actor, engine.MergeRequest.model_validate(body))

    original = index.insert_keys

    async def fail(*args):
        assert len(args[1]) == 1
        await original(*args)
        raise RuntimeError("abort")

    with monkeypatch.context() as patch:
        patch.setattr(index, "insert_keys", fail)
        with pytest.raises(RuntimeError):
            await confirm()
    async with factory.begin() as db:
        assert not await db.scalar(text("select count(*) from candidate_reviews where target_id is not null"))
        assert not await db.scalar(
            text("select count(*) from candidate_keys where origin_id=:id"), {"id": conflict["job_id"]}
        )
    results = await asyncio.gather(*(confirm() for _ in range(6)))
    assert all(r == results[0] for r in results)
    async with factory.begin() as db:
        assert await db.scalar(text("select count(*) from recruitment_origins where merged")) == 1
        assert await db.scalar(text("select count(distinct person_id) from recruitment_origins")) == 1
        assert await db.scalar(text("select count(*) from candidate_reviews where target_id is not null")) == 1
        assert not await db.scalar(text("select count(*) from candidate_keys where token like '%example%'"))
        assert (
            await db.scalar(text("select count(*) from candidate_keys where origin_id=:id"), {"id": conflict["job_id"]})
            == 1
        )
    start = time.monotonic()
    hits = await asyncio.gather(*(send(i + 30) for i in range(100)))
    print("Load identity100", round(time.monotonic() - start, 3))
    assert all(j["state"] == "conflict" for j in hits)

import asyncio
from datetime import timedelta
from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.core.referral_attribution import WINDOW, attribute
from app.core.referrals import issue, resolve, signature
from app.core.candidate_identity import tokens
from app.models import Application, Candidate, Job, User
from tests.integration.test_referral_foundation import foundation, sessions  # noqa:F401
from tests.integration.test_referral_api import team, ticket  # noqa:F401
from tests.integration.conftest import auth_headers, TEST_PASSWORD

pytestmark = pytest.mark.asyncio


async def test_upload_and_metrics(team, client, db_session):  # noqa:F811
    api, admin, emp, finance, hr, other, j = team
    terms = dict(amount="200", currency="USD", probation_days=12)
    assert (await api("POST", "policies", hr, json=terms)).status_code == 201
    code = (await api("POST", "links", emp, json=dict(job_id=j))).json()["code"]
    email = "sara@example.org"
    reg = await client.post(
        "/api/v1/auth/register",
        json=dict(email=email, password=TEST_PASSWORD, role="Candidate", data_consent=True, referral_code=code),
    )
    assert reg.status_code == 201
    assert (await api("GET", "links", emp)).json()[0]["registrations"] == 0
    answer = await api(
        "POST", "answer", json=dict(token=await ticket(db_session), accept=True, consent=True, password=TEST_PASSWORD)
    )
    assert answer.status_code == 200
    actor = await db_session.scalar(select(User).where(User.email == email))
    assert actor
    headers = auth_headers(actor)
    form = dict(job_id=j, referral_code=code, source="job_board", submission_id=str(uuid4()))

    async def upload(content):
        return await client.post(
            "/api/v1/resumes/upload/",
            headers=headers,
            data=form,
            files={"file": ("test.pdf", content, "application/pdf")},
        )

    first = await upload(b"%PDF-one")
    assert first.status_code == 202, first.text
    assert "معتبر ثبت شد" in first.json()["message"]
    assert (await upload(b"%PDF-one")).json()["application_id"] == first.json()["application_id"]
    assert (await upload(b"%PDF-two")).status_code == 409
    assert await db_session.scalar(text("SELECT count(*) FROM applications")) == 1
    assert await db_session.scalar(text("SELECT source FROM applications")) == "job_board"
    assert await db_session.scalar(text("SELECT count(*) FROM referral_events")) == 1
    link = (await api("GET", "links", emp)).json()[0]
    assert (link["registrations"], link["applications"]) == (1, 1)
    assert (await api("GET", "decisions", emp)).status_code == 403
    assert (await api("GET", "decisions", other)).json()["items"] == []
    assert (await api("GET", "decisions", hr)).json()["items"][0]["reason"] == "verified"
    report = await client.get("/api/v1/analytics/sources", headers=auth_headers(hr))
    items = {r["source"]: r for r in report.json()["items"]}
    assert items["job_board"]["applications"] == 1 and items["referral"]["verified_referrals"] == 1
    path = f"/api/v1/applications/{first.json()['application_id']}/status"
    change = dict(current_status="Draft", new_status="Applied")
    for who in (emp, finance, other, actor):
        assert (await client.put(path, headers=auth_headers(who), json=change)).status_code in (403, 404)
    assert (await client.put(path, headers=auth_headers(hr), json=change)).status_code == 200
    assert (await client.put(path, headers=auth_headers(hr), json=change)).status_code == 400
    assert await db_session.scalar(text("SELECT count(*) FROM referral_outbox")) == 2


async def test_invalid_claim_continues(team, client, make_user, db_session):  # noqa:F811
    api, admin, e, f, hr, other, j = team
    code = (await api("POST", "links", e, json=dict(job_id=j))).json()["code"]
    person = await make_user()
    await db_session.execute(text("UPDATE users SET data_consent_at=now() WHERE id=:u"), dict(u=person.id))
    await db_session.commit()
    for i, claim in enumerate(["?bad", code]):
        res = await client.post(
            "/api/v1/resumes/upload",
            headers=auth_headers(person),
            data=dict(job_id=j, referral_code=claim),
            files={"file": ("test.pdf", f"%PDF-{i}".encode(), "application/pdf")},
        )
        assert res.status_code == 202
        assert "مستقل" in res.json()["message"]
    assert await db_session.scalar(text("SELECT count(*) FROM applications")) == 2
    assert await db_session.scalar(text("SELECT count(*) FROM referrals")) == 0


async def accepted(factory, a, actor=None, link=True):
    async with factory.begin() as db:
        await db.execute(text("UPDATE users SET data_consent_at=now() WHERE id=:person"), a)
        rid = await issue(
            db, a["t"], actor or a["e"], "link" if link else "direct", "person@test", a["j"], a["l"] if link else None
        )
        await db.execute(
            text(
                """UPDATE referral_requests SET account=:person,answered_at=clock_timestamp(),
             state='accepted',consent_version='test',email=NULL,address=NULL WHERE id=:i"""
            ),
            dict(a, i=rid),
        )
        return rid


async def apply(factory, a, db):
    app = Application(tenant_id=a["t"], job_id=a["j"], candidate_id=a["c"], source="portal")
    db.add(app)
    await db.flush()
    return await attribute(db, app, a["person"])


async def test_boundary_and_rollback(foundation):  # noqa:F811
    factory, a, run = foundation
    await accepted(factory, a)
    async with factory.begin() as db:
        stamp = await db.scalar(text("SELECT created_at FROM applications WHERE id=:a"), a)
        for micros, expected in [(-1, True), (0, False), (1, False)]:
            assert (
                await db.scalar(
                    WINDOW,
                    dict(a, a=uuid4(), owners=[a["c"]], keys=[], at=stamp + timedelta(days=90, microseconds=micros)),
                )
                is expected
            )
    await run("UPDATE applications SET created_at=now()-interval '91 days'")
    with pytest.raises(RuntimeError):
        async with factory.begin() as db:
            assert await apply(factory, a, db) == "verified"
            raise RuntimeError("abort")
    for table in ("referrals", "referral_events", "referral_decisions", "referral_application_keys"):
        assert await run(f"SELECT count(*) FROM {table}") == 0
    assert await run("SELECT applications FROM referral_links") == 0

    async def attempt():
        async with factory.begin() as db:
            return await apply(factory, a, db)

    results = await asyncio.gather(*(attempt() for _ in range(8)))
    assert results.count("verified") == 1
    assert await run("SELECT applications FROM referral_links") == 1
    assert await run("SELECT count(*) FROM referral_rewards") == 0
    with pytest.raises(IntegrityError):
        await run("UPDATE referral_decisions SET competing=true")


async def test_cross_job_duplicate_and_load(foundation):  # noqa:F811
    factory, a, run = foundation
    async with factory.begin() as db:
        job = Job(tenant_id=a["t"], created_by=a["hr"], title="Other")
        db.add(job)
        await db.flush()
        a["j"] = job.id
    await accepted(factory, a, link=False)
    async with factory.begin() as db:
        assert await apply(factory, a, db) == "prior_application"
    await run(
        """INSERT INTO applications(id,tenant_id,job_id,candidate_id,current_status,created_at)
      SELECT gen_random_uuid(),:t,:j,:c,'Draft',now()-interval '120 days' FROM generate_series(1,5000)"""
    )
    await run("ANALYZE applications")
    start = perf_counter()
    async with factory.begin() as db:
        for _ in range(100):
            assert await db.scalar(
                WINDOW, dict(a, a=uuid4(), owners=[a["c"]], keys=[], at=await db.scalar(text("SELECT now()")))
            )
    print("window100", perf_counter() - start)


@pytest.mark.parametrize("case", ["phone", "email", "identity", "sourced", "precedence", "revoked", "external_phone"])
async def test_identity(foundation, case):  # noqa:F811
    factory, a, run = foundation
    await run("UPDATE applications SET created_at=now()-interval '91 days'")
    await accepted(factory, a)
    expected = "verified"
    if case == "phone":
        async with factory.begin() as db:
            candidate = await db.get(Candidate, a["c"])
            assert candidate
            candidate.phone = "۰۰۹۸۹۱۲۱۲۳۴۵۶۷"
        key = next(iter(tokens(a["t"], dict(phone="+98 (912) 123-4567"))))
        await run(
            """INSERT INTO referral_staff_identity(tenant_id,employee_id,phone_key,verified_by)
                   VALUES(:t,:e,:k,:admin)""",
            k=key,
        )
        expected = "self"
    if case == "email":
        await run("UPDATE users SET email=upper((SELECT email FROM users WHERE id=:person)) WHERE id=:e")
        expected = "self"
    if case in ("identity", "sourced"):
        key = next(iter(tokens(a["t"], dict(email=await run("SELECT email FROM users WHERE id=:person")))))
        await run(
            """INSERT INTO candidate_keys(tenant_id,token,origin_id,owner_id,registered,reserved)
             VALUES(:t,:k,gen_random_uuid(),gen_random_uuid(),:reg,false)""",
            k=key,
            reg=case == "identity",
        )
        expected = "identity_conflict" if case == "identity" else "verified"
    if case == "precedence":
        await run(
            "INSERT INTO referral_grants(tenant_id,user_id,capability,granted_by) VALUES(:t,:hr,'employee',:admin)"
        )
        await accepted(factory, a, a["hr"], False)
    if case == "external_phone":
        async with factory.begin() as db:
            candidate = await db.get(Candidate, a["c"])
            assert candidate
            candidate.phone = "+989121234567"
        key = next(iter(tokens(a["t"], dict(phone="+989121234567"))))
        await run(
            """INSERT INTO candidate_keys(tenant_id,token,origin_id,owner_id,registered,reserved)
             VALUES(:t,:k,gen_random_uuid(),gen_random_uuid(),false,false)""",
            k=key,
        )
        expected = "identity_conflict"
    if case == "revoked":
        await run("UPDATE referral_links SET revoked_at=now()")
        expected = "unavailable"
    async with factory.begin() as db:
        assert await apply(factory, a, db) == expected
    if case == "precedence":
        assert await run("SELECT employee_id FROM referrals") == a["e"]
        assert await run("SELECT competing FROM referral_decisions")


async def test_link_review_and_upload_lock_order(foundation):  # noqa:F811
    factory, a, run = foundation
    email = await run("SELECT email FROM users WHERE id=:person")
    async with factory.begin() as db:
        rid = await issue(db, a["t"], a["e"], "link", email, a["j"], a["l"])
        row = (await db.execute(text("SELECT * FROM referral_requests WHERE id=:i"), dict(i=rid))).one()
        token = signature(row)
    async with factory.begin() as reviewer:
        pid = await reviewer.scalar(text("SELECT pg_backend_pid()"))
        async with factory.begin() as upload:
            await upload.execute(text("SELECT id FROM users WHERE id=:person FOR UPDATE"), a)
            pending = asyncio.create_task(resolve(reviewer, token))
            try:
                async with asyncio.timeout(5):
                    while not await upload.scalar(
                        text("SELECT pg_backend_pid()=ANY(pg_blocking_pids(:p))"), dict(p=pid)
                    ):
                        await asyncio.sleep(0.01)
                await upload.execute(text("SELECT id FROM referral_links WHERE id=:l FOR UPDATE NOWAIT"), a)
            except BaseException:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
                raise
        assert (await asyncio.wait_for(pending, 5)).id == rid


async def test_concurrent_different_jobs(foundation):  # noqa:F811
    factory, a, run = foundation
    await run("UPDATE applications SET created_at=now()-interval '91 days'")
    await accepted(factory, a)
    async with factory.begin() as db:
        job = Job(tenant_id=a["t"], created_by=a["hr"], title="Other")
        db.add(job)
        await db.flush()
        other = dict(a, j=job.id)
    await accepted(factory, other, link=False)

    async def attempt(data):
        async with factory.begin() as db:
            return await apply(factory, data, db)

    results = await asyncio.gather(attempt(a), attempt(other))
    assert sorted(results) == ["prior_application", "verified"]
    assert await run("SELECT count(*) FROM referrals") == 1
    for table in ("referral_staff_identity", "referral_application_keys", "referral_replays", "referral_decisions"):
        assert await run(
            """SELECT relrowsecurity AND NOT has_table_privilege('ats_app',oid,'SELECT,INSERT,UPDATE,DELETE')
             FROM pg_class WHERE relname=:table""",
            table=table,
        )


async def test_other_tenant_and_phone(team, client, db_session, make_user):  # noqa:F811
    api, admin, e, f, hr, other, j = team
    payload = dict(phone="+989121234567", attested=True)
    path = f"staff/{e.id}/phone"
    for who, status in [(hr, 403), (e, 403), (other, 404), (admin, 200)]:
        assert (await api("PUT", path, who, json=payload)).status_code == status
    assert (await api("PUT", f"staff/{admin.id}/phone", admin, json=payload)).status_code == 403
    assert payload["phone"] not in (await api("GET", "staff", admin)).text
    code = (await api("POST", "links", e, json=dict(job_id=j))).json()["code"]
    person = await make_user()
    job = Job(tenant_id=other.tenant_id, created_by=other.id, title="Other")
    db_session.add(job)
    await db_session.execute(text("UPDATE users SET data_consent_at=now() WHERE id=:u"), dict(u=person.id))
    await db_session.commit()
    result = await client.post(
        "/api/v1/resumes/upload/",
        headers=auth_headers(person),
        data=dict(job_id=str(job.id), referral_code=code),
        files={"file": ("a.pdf", b"%PDF-sample", "application/pdf")},
    )
    assert result.status_code == 202
    assert (await api("GET", "decisions", other)).json()["items"][0]["reason"] == "unavailable"
    assert not (await api("GET", "decisions", hr)).json()["items"]
    assert await db_session.scalar(text("SELECT count(*) FROM referrals")) == 0


async def test_queue_down_replay(team, client, db_session, make_user, monkeypatch):  # noqa:F811
    api, admin, e, f, hr, other, j = team
    candidate = await make_user()
    await db_session.execute(text("UPDATE users SET data_consent_at=now() WHERE id=:u"), dict(u=candidate.id))
    await db_session.commit()
    assert (
        await api("POST", "policies", hr, json=dict(amount="200", currency="USD", probation_days=12))
    ).status_code == 201
    code = (await api("POST", "links", e, json=dict(job_id=j))).json()["code"]
    assert (await api("POST", "signup", json=dict(code=code, email=candidate.email))).status_code == 202
    answer = await api(
        "POST", "answer", json=dict(token=await ticket(db_session), accept=True, consent=True, password=TEST_PASSWORD)
    )
    assert answer.status_code == 200

    async def down(*args, **kwargs):
        return None

    monkeypatch.setattr("app.routers.resumes.enqueue_task", down)
    for _ in range(2):
        response = await client.post(
            "/api/v1/resumes/upload/",
            headers=auth_headers(candidate),
            data=dict(job_id=j, referral_code=code),
            files={"file": ("a.pdf", b"%PDF-sample", "application/pdf")},
        )
        assert response.status_code == 503
    import hashlib

    data = dict(job_id=j, digest=hashlib.sha256(b"%PDF-sample").hexdigest())
    status = await client.post("/api/v1/resumes/submission-status/", headers=auth_headers(candidate), data=data)
    assert status.json()["recorded"] and status.json()["queue_unavailable"]
    assert status.json()["referral_status"] == "verified"
    second = await make_user()
    status = await client.post("/api/v1/resumes/submission-status/", headers=auth_headers(second), data=data)
    assert status.json() == {"recorded": False}
    assert await db_session.scalar(text("SELECT count(*) FROM applications")) == 1
    assert await db_session.scalar(text("SELECT applications FROM referral_links")) == 1
    assert await db_session.scalar(text("SELECT count(*) FROM referral_events")) == 1

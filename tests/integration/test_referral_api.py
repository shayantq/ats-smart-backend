import asyncio
import base64
from time import perf_counter

import fitz
import pytest
from sqlalchemy import text

from app.core.referrals import signature
from app.models import Job
from tests.integration.conftest import TEST_PASSWORD, auth_headers
from tests.integration.test_referral_foundation import foundation, sessions  # noqa:F401

BASE = "/api/v1/referrals/"


@pytest.fixture
async def team(client, db_session, make_tenant, make_user):
    org, admin = await make_tenant()
    _, outside = await make_tenant()
    emp = await make_user("Employee", tenant=org)
    fin = await make_user("Finance", tenant=org)
    hr = await make_user("HR_Manager", tenant=org)
    j = Job(title="Backend", tenant_id=org.id, created_by=admin.id, required_seniority="Senior")
    db_session.add(j)
    await db_session.commit()
    db_session.expunge_all()

    async def api(method, path, who=None, **kw):
        return await client.request(method, BASE + path + "/", headers=auth_headers(who) if who else {}, **kw)

    grant = dict(user_id=str(emp.id), capability="employee", enabled=True)
    assert (await api("PUT", "grants", admin, json=grant)).status_code == 200
    return api, admin, emp, fin, hr, outside, str(j.id)


async def ticket(db):
    result = (await db.execute(text("SELECT * FROM referral_requests WHERE state='pending'"))).one()
    return signature(result)


async def test_staff_consent_and_access(team, client, db_session):
    api, admin, e, f, hr, other, j = team
    for actor in (e, f):
        for path in ("management", "policies", "staff"):
            assert (await api("GET", path, actor)).status_code == 403
        assert (await client.get("/api/v1/analytics/funnel", headers=auth_headers(actor))).status_code == 403
        assert (await client.get("/api/v1/auth/me", headers=auth_headers(actor))).status_code == 200
    payload = dict(email="staff@example.org", role="Employee")
    assert (await api("POST", "staff", hr, json=payload)).status_code == 403
    assert (await api("POST", "staff", admin, json=payload)).status_code == 202
    token = await ticket(db_session)
    assert (await api("POST", "review", json={"token": token + "a"})).status_code == 404
    body = dict(token=token, accept=True, password=TEST_PASSWORD, create_account=True)
    assert (await api("POST", "answer", json=body)).status_code == 422
    body["consent"] = True
    assert (await api("POST", "answer", json=body)).status_code == 200
    assert (await api("POST", "answer", json=body)).status_code == 404
    people = (await api("GET", "staff", admin)).json()["users"]
    assert next(x for x in people if x["email"] == payload["email"])["caps"] == ["employee"]
    assert (
        await api("PUT", "grants", other, json=dict(user_id=str(e.id), capability="finance", enabled=True))
    ).status_code == 404


async def test_links_and_counters(team, db_session):
    api, admin, e, f, hr, other, j = team

    async def link():
        return (await api("POST", "links", e, json=dict(job_id=j))).json()

    item = await link()
    assert await link() == item
    data = dict(code=item["code"])
    assert (await api("POST", "visit", json=data)).status_code == 200
    assert (await api("POST", "signup", json=dict(data, email="signup@example.org"))).status_code == 202
    token = await ticket(db_session)
    assert (
        await api(
            "POST",
            "answer",
            json=dict(token=token, accept=True, password=TEST_PASSWORD, create_account=True, consent=True),
        )
    ).status_code == 200
    counters = (await api("GET", "links", e)).json()[0]
    assert [counters[k] for k in ("clicks", "registrations", "applications")] == [1, 1, 0]
    assert (await api("DELETE", "links/" + item["id"], e)).status_code == 200
    assert (await api("POST", "visit", json=data)).status_code == 404
    assert (await link())["code"] != item["code"]
    await api("PUT", "grants", admin, json=dict(user_id=str(e.id), capability="employee", enabled=False))
    assert (await api("GET", "links", e)).status_code == 403


async def test_direct_and_private_files(team, db_session):
    api, admin, e, f, hr, other, j = team
    form = dict(job_id=j, email="direct@example.org", permission="false")
    assert (await api("POST", "submit", e, data=form)).status_code == 422
    form["permission"] = "true"
    for content, code in [(b"%PDF-x%%EOF", 422), (b"x" * 3145729, 413)]:
        assert (
            await api("POST", "submit", e, data=form, files={"resume": ("cv.pdf", content, "application/pdf")})
        ).status_code == code
    with fitz.open() as pdf:
        getattr(pdf, "new_page")().insert_text((50, 50), "Synthetic resume")
        binary = pdf.tobytes()
    form.update(candidate_name="کاربر آزمایشی", note="همکار سابق")
    rid = (await api("POST", "submit", e, data=form, files={"resume": ("cv.pdf", binary, "application/pdf")})).json()[
        "id"
    ]
    assert (await api("POST", "submit", e, data=form)).json()["id"] == rid
    history = await api("GET", "personal/history", e)
    assert history.status_code == 200 and history.json()["items"][0]["id"] == rid
    assert not any(value in history.text for value in (form["note"], form["candidate_name"], form["email"]))
    assert (await api("POST", "submit", e, data=dict(form, note="تغییر"))).status_code == 409
    assert (await api("POST", "submit", e, data=dict(form, note="a" * 1001))).status_code == 422
    same = {"resume": ("same.pdf", binary, "application/pdf")}
    assert (await api("POST", "submit", e, data=form, files=same)).json()["id"] == rid
    with fitz.open() as pdf:
        getattr(pdf, "new_page")().insert_text((50, 50), "Different resume")
        different = {"resume": ("new.pdf", pdf.tobytes(), "application/pdf")}
    assert (await api("POST", "submit", e, data=form, files=different)).status_code == 409
    row = (await db_session.execute(text("SELECT * FROM referral_requests"))).one()
    assert row.direct_details and form["note"] not in row.direct_details
    assert "note" not in (await api("GET", "management", hr)).json()["items"][0]
    assert row.email != form["email"] and row.resume != base64.b64encode(binary).decode()
    path = "management/" + rid + "/resume"
    assert form["email"] not in (await api("GET", "management", hr)).text
    assert (await api("GET", path, hr)).status_code == 404
    assert await db_session.scalar(text("SELECT count(*) FROM users WHERE role='Candidate'")) == 0
    assert (
        await api(
            "POST",
            "answer",
            json=dict(token=signature(row), accept=True, password=TEST_PASSWORD, create_account=True, consent=True),
        )
    ).status_code == 200
    assert (await api("GET", path, other)).status_code == 404
    assert (await api("GET", path, e)).status_code == 403
    item = (await api("GET", "management", hr)).json()["items"][0]
    assert item["note"] == form["note"] and item["candidate_name"] == form["candidate_name"]
    assert base64.b64decode((await api("GET", path, hr)).json()["pdf"]) == binary
    assert (await api("GET", "management", hr)).json()["items"][0]["contact"] == form["email"]
    await db_session.execute(text("UPDATE users SET data_consent_at=NULL WHERE role='Candidate'"))
    await db_session.commit()
    assert form["email"] not in (await api("GET", "management", hr)).text
    assert (await api("GET", path, hr)).status_code == 404
    assert await db_session.scalar(text("SELECT count(*) FROM applications")) == 0
    assert form["email"] not in (await api("GET", "me", e)).text


async def test_personal_ledger(team):
    api, admin, e, f, hr, other, j = team
    for actor in (f, hr, other):
        for endpoint in ("personal/summary", "personal/history"):
            assert (await api("GET", endpoint, actor)).status_code == 403
    for i in range(17):
        payload = dict(email=f"sample{i}@example.org", permission="true", job_id=j)
        assert (await api("POST", "submit", e, data=payload)).status_code == 202
    summary = (await api("GET", "personal/summary", e)).json()
    assert summary["direct"] == 17 and summary["applications"] == 0

    async def page(**params):
        return (await api("GET", "personal/history", e, params=params)).json()

    first = await page(q="back", stage="pending")
    assert len(first["items"]) == 15
    second = await page(cursor=first["next"])
    assert len(second["items"]) == 2 and not second["next"]
    assert len({x["id"] for x in first["items"] + second["items"]}) == 17
    assert (await page(sort="oldest"))["items"][0] == second["items"][-1]
    assert not (await page(q="%"))["items"]
    assert not (await page(reward="paid"))["items"]
    assert (await api("GET", "personal/history", e, params={"cursor": "broken"})).status_code == 422
    await api("PUT", "grants", admin, json=dict(user_id=str(e.id), capability="employee", enabled=False))
    assert (await api("GET", "personal/history", e)).status_code == 403
    assert (await api("DELETE", "requests/" + first["items"][0]["id"], e)).status_code == 403


async def test_policy_versions(team):
    api, admin, e, f, hr, other, j = team
    terms = dict(amount="13.1234", currency="USD", probation_days=10)
    path = "policies"
    assert (await api("POST", path, hr, json=terms)).status_code == 201
    assert (await api("POST", path, hr, json=terms)).status_code == 409
    specific = dict(terms, amount="20", job_id=j, seniority="Senior")
    pid = (await api("POST", path, hr, json=specific)).json()["id"]

    async def amount():
        return (await api("GET", "jobs", e)).json()[0]["amount"]

    assert await amount() == "20"
    path += "/" + pid
    new = dict(terms, version=1, amount="30")
    assert (await api("PATCH", path, other, json=new)).status_code == 404
    assert (await api("PATCH", path, admin, json=new)).status_code == 200
    assert (await api("PATCH", path, admin, json=new)).status_code == 409
    assert await amount() == "30"
    assert (await api("DELETE", path, hr, params=dict(version=2))).status_code == 200
    assert await amount() == "13.1234"


async def test_concurrent_link_generation(foundation):  # noqa:F811
    from app.models import User
    from app.routers.referrals import JobLink, generate_link

    factory, a, run = foundation
    await run("UPDATE referral_links SET revoked_at=clock_timestamp() WHERE id=:l")

    async def create():
        async with factory() as db:
            user = await db.get(User, a["e"])
            assert user
            return await generate_link(JobLink(job_id=a["j"]), db, user)

    links = await asyncio.gather(*(create() for _ in range(12)))
    assert len({(item["id"], item["code"]) for item in links}) == 1
    assert links[0]["id"] != a["l"]
    assert await run("SELECT count(*) FROM referral_links WHERE revoked_at IS NULL") == 1


async def test_concurrent_requests_and_counts(foundation):  # noqa:F811
    from app.core.referrals import issue
    from app.routers.referrals import PublicCode, visit
    from starlette.requests import Request

    factory, a, run = foundation

    async def submit():
        async with factory.begin() as db:
            return await issue(db, a["t"], a["e"], "direct", "test@example.org", a["j"])

    ids = await asyncio.gather(*(submit() for _ in range(12)))
    assert len(set(ids)) == 1
    code = PublicCode(code=await run("SELECT code FROM referral_links"))
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})

    async def hit():
        async with factory() as db:
            await getattr(visit, "__wrapped__")(request, code, db)

    start = perf_counter()
    await asyncio.gather(*(hit() for _ in range(300)))
    print("300 visits", perf_counter() - start)
    assert await run("SELECT clicks FROM referral_links") == 300
    from uuid import uuid4

    code.visit_id = uuid4()
    await asyncio.gather(*(hit() for _ in range(16)))
    assert await run("SELECT clicks FROM referral_links") == 301
    assert await run("SELECT count(*) FROM referral_visits") == 1


async def test_public_context(team, db_session):
    from uuid import uuid4

    api, admin, e, f, hr, other, job = team
    code = (await api("POST", "links", e, json=dict(job_id=job))).json()["code"]
    body = dict(code=code, visit_id=str(uuid4()), job_id=job)
    assert (await api("POST", "visit", json=dict(body, job_id=str(uuid4())))).status_code == 404
    assert (await api("POST", "visit", json=dict(body, tenant_id=str(other.tenant_id)))).status_code == 404
    first = await api("POST", "visit", json=body)
    assert first.status_code == 200 and str(e.id) not in first.text and e.email not in first.text
    assert (await api("POST", "public-job", json=dict(job_id=job))).json()["title"] == first.json()["title"]
    assert (await api("POST", "context", json=body)).json() == first.json()
    assert (await api("POST", "visit", json=body)).json() == first.json()
    assert (await api("GET", "links", e)).json()[0]["clicks"] == 1
    await db_session.execute(text("UPDATE referral_visits SET valid_until=now()"))
    await db_session.commit()
    assert (await api("POST", "context", json=body)).status_code == 404
    assert (await api("POST", "visit", json=body)).status_code == 404
    assert (await api("GET", "links", e)).json()[0]["clicks"] == 1


async def test_verified_candidate_and_decline(team, db_session, make_user):
    api, admin, employee, finance, hr, other, job = team
    candidate = await make_user(email="existing@example.org")
    await db_session.execute(text("UPDATE users SET data_consent_at=now() WHERE id=:u"), {"u": candidate.id})
    await db_session.commit()
    body = dict(email=candidate.email, job_id=job, permission="true")
    assert (await api("POST", "submit", employee, data=body)).status_code == 202
    token = await ticket(db_session)
    answer = dict(token=token, accept=True, password="not-the-password", consent=True)
    assert (await api("POST", "answer", json=answer)).status_code == 403
    answer["password"] = TEST_PASSWORD
    result = await api("POST", "answer", json=answer)
    assert result.json() == {"accepted": True, "registered": False}
    assert (await api("POST", "submit", employee, data=dict(body, email="reject@example.org"))).status_code == 202
    reject = await ticket(db_session)
    assert (await api("POST", "answer", json=dict(token=reject, accept=False))).status_code == 200
    assert (
        await db_session.scalar(
            text("SELECT count(*) FROM audit WHERE action='crm.referral.declined' AND user_id IS NULL")
        )
        == 1
    )
    assert (await api("POST", "review", json=dict(token=reject))).status_code == 404
    assert await db_session.scalar(text("SELECT count(*) FROM referral_requests WHERE email IS NOT NULL")) == 0
    assert await db_session.scalar(text("SELECT count(*) FROM users WHERE role='Candidate'")) == 1


async def test_expired_and_closed_job(team, db_session):
    api, admin, employee, finance, hr, other, job = team
    data = dict(email="waiting@example.org", job_id=job, permission="true")
    assert (await api("POST", "submit", employee, data=data)).status_code == 202
    await db_session.execute(text("UPDATE referral_requests SET expires_at=now()-interval '1 minute'"))
    await db_session.execute(text("UPDATE jobs SET status='Closed'"))
    await db_session.commit()
    token = await ticket(db_session)
    assert (await api("POST", "review", json={"token": token})).status_code == 404
    assert (await api("POST", "links", employee, json=dict(job_id=job))).status_code == 404
    assert (await api("POST", "submit", employee, data=data)).status_code == 404


async def test_application_counter_and_delivery_recovery(foundation, monkeypatch):  # noqa:F811
    from app.core.referrals import issue
    from app.tasks import referrals
    from tests.integration.test_referral_foundation import ATTRIBUTE

    factory, a, run = foundation
    await run(ATTRIBUTE)
    assert await run("SELECT applications FROM referral_links") == 1
    async with factory.begin() as db:
        rid = await issue(db, a["t"], a["e"], "direct", "uncertain@example.org", a["j"])

    async def offline(*args, **kwargs):
        return None

    monkeypatch.setattr("app.tasks.mentions.enqueue_task", offline)
    assert await referrals.dispatch_referrals(factory) == 1
    assert await run("SELECT due_at BETWEEN now() AND now()+interval '31 seconds' FROM referral_requests")
    attempts = []

    def ambiguous(**kwargs):
        attempts.append(True)
        raise TimeoutError()

    monkeypatch.setattr(referrals, "send_email", ambiguous)
    await asyncio.gather(*(referrals.deliver(factory, a["t"], a["e"], rid) for _ in range(4)))
    assert attempts == [True]
    assert await run("SELECT delivery FROM referral_requests") == "uncertain"
    await run("UPDATE referral_requests SET expires_at=now()")
    await referrals.dispatch_referrals(factory)
    assert await run("SELECT state='expired' AND email IS NULL FROM referral_requests")

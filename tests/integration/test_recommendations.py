"""رفتار مسیرهای واقعی تغییر وضعیت و تصمیم انسانی دربارهٔ پیشنهاد."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import text

from app.models import Application, Job
from tests.integration.conftest import auth_headers

BASE = "/api/v1/talent-recommendations/"
CONFIG = BASE + "threshold/"
POOLS = "/api/v1/talent-pools/"


async def reject(client, h, app_id, stage):
    return await client.put(
        f"/api/v1/applications/{app_id}/status", headers=h, json={"current_status": stage, "new_status": "Rejected"}
    )


async def configure(client, h, value):
    response = await client.put(CONFIG, headers=h, json={"threshold": value})
    assert response.status_code == 200, response.text
    assert response.json() == {"threshold": value, "stage_only": value is None, "comparison": "gt"}


async def test_real_rules_and_snapshots(client, make_application, make_user, db_session):
    admin = auth_headers(await make_user("Admin"))
    hr = auth_headers(await make_user("HR_Manager"))
    assert (await client.get(CONFIG, headers=hr)).json()["stage_only"]
    cases = [
        ("Screening", 100, None, []),
        ("Technical Interview", None, None, ["technical_interview"]),
        ("HR Interview", 101, 80, ["hr_interview"]),
        ("Screening", 80, 80, []),
        ("Screening", 79, 80, []),
        ("Applied", None, 80, []),
        ("Draft", -1, 80, []),
        ("Screening", 101, 80, []),
        ("Screening", 81, 80, ["above_threshold"]),
        ("Technical Interview", 100, 80, ["technical_interview", "above_threshold"]),
        ("HR Interview", 0, None, ["hr_interview"]),
    ]
    expected = []
    previous = None
    for stage, score, threshold, why in cases:
        if previous != threshold:
            await configure(client, admin, threshold)
            previous = threshold
        a, _, _ = await make_application(status=stage, score_ai=score)
        r = await reject(client, hr, a.id, stage)
        assert r.status_code == 200, r.text
        await db_session.refresh(a)
        assert a.current_status == "Rejected" and a.score_ai == score
        rows = (await client.get(BASE, headers=hr, params={"application_id": str(a.id)})).json()["items"]
        assert len(rows) == int(bool(why))
        if why:
            rec = rows[0]
            assert rec["previous_status"] == stage and rec["eligibility_reasons"] == why
            assert rec["threshold_snapshot"] == threshold
            assert rec["score_snapshot"] == (score if score is not None and 0 <= score <= 100 else None)
            assert rec["id"] == str(
                await db_session.scalar(text("select id from status_history where application_id=:a"), {"a": a.id})
            )
            expected.append(rec["id"])
    assert await db_session.scalar(text("select count(*) from talent_pool_members")) == 0
    assert await db_session.scalar(
        text("select count(*) from audit where action='crm.talent_recommendations.INSERT'")
    ) == len(expected)
    first = (await client.get(BASE + "?limit=2", headers=hr)).json()
    rest = (await client.get(BASE, headers=hr, params={"cursor": first["next_cursor"]})).json()
    assert sorted(x["id"] for x in first["items"] + rest["items"]) == sorted(expected)
    assert next(x for x in first["items"] + rest["items"] if x["score_snapshot"] == 81)["threshold_snapshot"] == 80


async def test_invalid_stale_and_terminal(client, make_application, make_user, db_session):
    h = auth_headers(await make_user("Admin"))
    await configure(client, h, 10)
    a, _, _ = await make_application(status="Technical Interview", score_ai=92)
    hired, _, _ = await make_application(status="Hired", score_ai=100)
    hired_id = hired.id
    key = a.id
    assert (await reject(client, h, key, "HR Interview")).status_code == 400
    assert not (await client.get(BASE, headers=h)).json()["items"]
    assert (await reject(client, h, key, "Technical Interview")).status_code == 200
    assert (await reject(client, h, key, "Technical Interview")).status_code == 400
    assert (await reject(client, h, key, "Rejected")).status_code == 400
    path = f"/api/v1/applications/{key}/status"
    assert (
        await client.put(path, headers=h, json={"current_status": "Rejected", "new_status": "Screening"})
    ).status_code == 400
    assert len((await client.get(BASE, headers=h)).json()["items"]) == 1
    # شبیه‌سازی وضعیت بازگشایی‌شده از بازیابی مجاز داده؛ ماشین وضعیت API همچنان نهایی است.
    await db_session.execute(text("update applications set current_status='HR Interview' where id=:a"), {"a": key})
    await db_session.commit()
    assert (await reject(client, h, key, "HR Interview")).status_code == 200
    assert len({x["id"] for x in (await client.get(BASE, headers=h)).json()["items"]}) == 2
    assert (await reject(client, h, hired_id, "Hired")).status_code == 400
    assert len((await client.get(BASE, headers=h)).json()["items"]) == 2


async def test_tenant_thresholds_roles_and_dismissal(client, make_user, make_application, make_tenant, db_session):
    admin = auth_headers(await make_user("Admin"))
    hr = auth_headers(await make_user("HR_Manager"))
    interviewer = auth_headers(await make_user("Interviewer"))
    tenant, owner = await make_tenant()
    other = auth_headers(owner)
    job = Job(title="Other", tenant_id=tenant.id, created_by=owner.id)
    db_session.add(job)
    await db_session.flush()
    b, _, _ = await make_application(status="Screening", score_ai=90, job=job)
    a, user, _ = await make_application(status="Screening", score_ai=90)
    a_id, b_id = a.id, b.id
    candidate = auth_headers(user)
    await configure(client, admin, 70)
    await configure(client, other, 95)
    assert (await client.put(CONFIG, headers=hr, json={"threshold": 5})).status_code == 403
    assert (await client.put(CONFIG, headers=admin, json={"threshold": 101})).status_code == 422
    assert (await client.get(CONFIG, headers=admin)).json()["threshold"] == 70
    assert (await reject(client, other, b_id, "Screening")).status_code == 200
    assert (await reject(client, hr, a_id, "Screening")).status_code == 200
    assert not (await client.get(BASE, headers=other)).json()["items"]
    rec = (await client.get(BASE, headers=hr)).json()["items"][0]
    path = BASE + rec["id"] + "/"
    for denied in (candidate, interviewer):
        for url in (path, BASE, CONFIG):
            assert (await client.get(url, headers=denied)).status_code == 403
    assert (await client.get(path, headers=other)).status_code == 404
    assert (await client.post(path + "dismiss/", headers=other)).status_code == 404
    response = await client.post(path + "dismiss/", headers=hr)
    assert response.status_code == 200, response.text
    assert response.json()["resolved_by"] and response.json()["resolved_at"]
    assert (await client.post(path + "dismiss/", headers=admin)).status_code == 409
    assert not (await client.get(BASE, headers=hr)).json()["items"]
    assert (await client.get(BASE + "?status=dismissed", headers=hr)).json()["items"] == [response.json()]


async def test_candidate_offer_rejection_and_multiple_applications(client, make_application, make_user, db_session):
    admin = auth_headers(await make_user("Admin"))
    await configure(client, admin, 80)
    a, user, job = await make_application(status="Offer", score_ai=90)
    other = Job(title="J", tenant_id=job.tenant_id, created_by=job.created_by)
    db_session.add(other)
    await db_session.flush()
    b = Application(candidate_id=a.candidate_id, job_id=other.id, tenant_id=a.tenant_id, current_status="HR Interview")
    db_session.add(b)
    await db_session.commit()
    r = await client.put(
        f"/api/v1/candidates/me/applications/{a.id}/respond", headers=auth_headers(user), json={"decision": "reject"}
    )
    assert r.status_code == 200, r.text
    assert (await reject(client, admin, b.id, "HR Interview")).status_code == 200
    rows = (await client.get(BASE, headers=admin, params={"candidate_id": str(a.candidate_id)})).json()["items"]
    assert {x["application_id"] for x in rows} == {str(a.id), str(b.id)}
    assert (
        await db_session.scalar(text("select count(*) from recommendation_outbox where user_id=:u"), {"u": user.id})
        == 0
    )


async def test_explicit_membership_and_atomic_resolution(client, make_application, make_user, db_session):
    hr = auth_headers(await make_user("HR_Manager"))
    a, _, _ = await make_application(status="HR Interview")
    now = datetime.now(timezone.utc)
    consent = {
        "consent_version": "v1",
        "consent_granted_at": (now - timedelta(days=1)).isoformat(),
        "consent_expires_at": (now + timedelta(days=20)).isoformat(),
    }
    pool = (await client.post(POOLS, headers=hr, json={"name": "A"})).json()["id"]
    existing = await client.post(
        POOLS + pool + "/members/",
        headers=hr,
        json={**consent, "application_id": str(a.id), "candidate_id": str(a.candidate_id)},
    )
    assert existing.status_code == 201
    assert (await reject(client, hr, a.id, "HR Interview")).status_code == 200
    row = (await client.get(BASE, headers=hr)).json()["items"][0]
    path = BASE + row["id"] + "/"
    for data, code in [
        ({"pool_id": pool, "consent_version": "v1"}, 422),
        ({"pool_id": pool}, 409),
        ({**consent, "pool_id": pool}, 409),
        ({**consent, "pool_id": str(uuid4())}, 404),
    ]:
        assert (await client.post(path + "add/", headers=hr, json=data)).status_code == code
        assert (await client.get(path, headers=hr)).json()["status"] == "pending"
    destination = (await client.post(POOLS, headers=hr, json={"name": "B"})).json()["id"]
    data = {**consent, "pool_id": destination}
    r = await client.post(path + "add/", headers=hr, json=data)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "added" and r.json()["membership_id"]
    assert (await client.post(path + "add/", headers=hr, json=data)).status_code == 409
    assert await db_session.scalar(text("select count(*) from talent_pool_members")) == 2
    assert (
        await db_session.scalar(text("select count(*) from audit where action='crm.talent_recommendations.UPDATE'"))
        == 1
    )

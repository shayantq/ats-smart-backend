from datetime import date
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError

from app.core.source_analytics import period
from app.models import Application
from tests.integration.test_candidate_merge import MERGE, request_body
from tests.integration.test_sourcing import BASE, team  # noqa:F401
from tests.integration.test_pool_consent import INSERT
from tests.integration.test_candidates_api import MINIMAL_PDF
from tests.integration.conftest import auth_headers
from tests.integration.test_talent_pools import create, member

URL = "/api/v1/analytics/sources"


async def test_report_pages(team, client, db_session):  # noqa:F811
    pool = UUID(team.data["pool_id"])
    await db_session.execute(
        text(
            """INSERT INTO sourcing_imports(tenant_id,user_id,pool_id,kind,state,error_code,due_at,expires_at)
            SELECT :t,:u,:p,'json','failed','invalid_document',NULL,now()+interval '1 day'
            FROM generate_series(1,51)"""
        ),
        dict(t=team.tid, u=team.uid, p=pool),
    )
    await db_session.commit()
    data = await rows(client, team.h)
    assert data["linkedin"]["imports"] == data["linkedin"]["failed"] == 51
    unique = set()
    for offset in (0, 25, 50):
        response = await client.get(URL, headers=team.h, params={"metric": "failed", "offset": offset})
        page = response.json()
        unique.update(item["id"] for item in page["items"])
        assert page["next"] == (offset + 25 if offset < 50 else None)
    assert len(unique) == 51
    recent = await client.get(BASE, headers=team.h, params={"pool_id": str(pool)})
    first = recent.json()
    second = (await client.get(BASE, headers=team.h, params={"pool_id": str(pool), "before": first["next"]})).json()
    assert len({job["job_id"] for job in first["items"] + second["items"]}) == 40


async def test_upload_source(team, client, make_user, make_application, db_session):  # noqa:F811
    _, _, job = await make_application()
    user = await make_user("Candidate")
    headers = auth_headers(user)
    for channel, expected in (("bad", 422), ("referral", 202), ("portal", 202)):
        r = await client.post(
            "/api/v1/resumes/upload",
            data={"job_id": str(job.id), "source": channel},
            files={"file": ("profile.pdf", MINIMAL_PDF, "application/pdf")},
            headers=headers,
        )
        assert r.status_code == expected, r.text
        if expected == 202:
            app = await db_session.get(Application, UUID(r.json()["application_id"]))
            assert app and app.source == channel and app.source_metadata["self_reported"]
    assert await db_session.scalar(text("select source from candidates where user_id=:id"), {"id": user.id}) == "portal"


def test_period():
    lo, hi = period(None, date(2024, 3, 1))
    assert (hi - lo).days == 30 and hi.date() == date(2024, 3, 2)


async def test_pool_details_and_cancel(team, client, db_session):  # noqa:F811
    pool = team.data["pool_id"]
    first = await client.post(BASE, headers=team.h, json=team.data)
    location = first.headers["location"]
    assert first.json()["can_cancel"] is True
    assert (await client.post(location + "cancel/", headers=team.other)).status_code == 403
    assert (await client.post(location + "cancel/", headers=team.peer)).status_code == 404
    assert (await client.post(location + "cancel/", headers=team.h)).status_code == 204
    await team.run(first.json()["job_id"])
    assert (await client.get(location, headers=team.h)).json()["state"] == "erased"
    second = await client.post(BASE, headers=team.h, json=team.data)
    await team.run(second.json()["job_id"])
    url = second.headers["location"]
    assert (await client.post(url + "cancel/", headers=team.h)).status_code == 409
    preview = await client.get(url, headers=team.h)
    assert preview.json()["can_cancel"] is False
    assert "email" in preview.json()["preview"]["fields"] and "example.org" not in preview.text
    assert len((await client.get(BASE, headers=team.h, params={"pool_id": pool})).json()["items"]) == 1
    assert (await client.get(BASE, headers=team.peer, params={"pool_id": pool})).status_code == 404
    params = {"source": "linkedin", "pool_id": pool}
    r = await client.get(URL, headers=team.h, params=params)
    assert r.json()["series"][0]["sourced"] == 1 and r.json()["items"][0]["imports"] == 2
    assert (await client.get(URL, headers=team.peer, params=params)).status_code == 404
    for metric, total in (("imports", 2), ("sourced", 1), ("accepted", 1), ("hires", 0)):
        details = await client.get(URL, headers=team.h, params={**params, "metric": metric})
        assert len(details.json()["items"]) == total and "example.org" not in details.text
    assert (await client.get(URL, headers=team.h, params={"metric": "invalid"})).status_code == 422
    assert (await client.get(URL, headers=team.other, params={"metric": "imports"})).status_code == 403
    assert not await rows(client, team.h, pool_id=(await create(client, team.h, "خالی")).split("/")[-2])


async def test_transfer(team, client, make_application):  # noqa:F811
    app, _, _ = await make_application()
    dest = await create(client, team.h, "مقصد")
    url = team.path + "members/bulk/"
    add = dict(operation="add", members=[dict(member(app), source=" Referral ")])
    assert (await client.post(url, headers=team.h, json=add)).status_code == 200
    move = dict(operation="move", candidate_ids=[str(app.candidate_id)], destination_pool_id=dest.split("/")[-2])
    assert (await client.post(url, headers=team.h, json=move)).status_code == 200
    data = await rows(client, team.h, source="referral")
    assert data["referral"]["memberships"] == 2 and data["referral"]["pool_candidates"] == 1


async def rows(client, h, **params):
    response = await client.get(URL, headers=h, params=params)
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    return {i["source"]: i for i in response.json()["items"]}


async def test_flow(team, client, db_session, make_application):  # noqa:F811
    first = await client.post(BASE, headers=team.h, json=team.data)
    await team.run(first.json()["job_id"])
    item = (await rows(client, team.h))["linkedin"]
    assert item["candidates"] == item["json"] == item["accepted"] == 1
    assert item["application_rate"] == 0 and item["hire_rate"] is None
    app, user, job = await make_application(status="Hired")
    # All fixtures share one outer transaction, hence the same PostgreSQL now().
    await db_session.execute(text("update applications set created_at=clock_timestamp() where id=:id"), dict(id=app.id))
    user.email = "example@example.org"
    await db_session.commit()
    review = await client.post(first.headers["location"] + "review/", headers=team.h)
    assert review.status_code == 409
    body = request_body(review.json())
    for _ in range(2):
        assert (await client.post(MERGE, headers=team.h, json=body)).status_code == 200
    data = await rows(client, team.h, job_id=str(job.id))
    item = data["linkedin"]
    assert (
        item["candidates"] == item["applicants"] == item["merges"] == item["hires"] == item["applications"] == 1
    ), data
    assert item["application_rate"] == item["hire_rate"] == 100
    details = await client.get(URL, headers=team.h, params={"metric": "hires", "source": "linkedin"})
    assert details.status_code == 200 and len(details.json()["items"]) == 1
    row = details.json()["items"][0]
    assert row["name"] == "Sara Ahmadi" and row["person"] == str(app.candidate_id)
    assert "example.org" not in details.text and "gAAAA" not in details.text
    assert not (await client.get(URL, headers=team.peer, params={"metric": "hires"})).json()["items"]
    assert data["unknown"]["submitted"] == 1 and data["unknown"]["candidates"] == 0
    assert not await rows(client, team.peer)
    assert (await client.get(URL, headers=team.peer, params={"job_id": str(job.id)})).status_code == 404
    assert (await client.get(URL, headers=team.other)).status_code == 403
    assert not await rows(client, team.h, source="manual")
    assert not await rows(client, team.h, end="2000-01-01")
    assert (
        await client.get(URL, headers=team.h, params={"start": "2024-02-01", "end": "2024-01-01"})
    ).status_code == 422
    assert await db_session.scalar(text("select count(*) from audit where action='analytics.sources.read'")) >= 4
    assert (await client.delete(first.headers["location"], headers=team.h)).status_code == 204
    erased = (await rows(client, team.h))["linkedin"]
    assert erased["accepted"] == erased["merges"] == 1 and erased["candidates"] == 0


async def test_pool(team, client, db_session, make_application):  # noqa:F811
    app, _, job = await make_application()
    args = dict(c=app.candidate_id, a=app.id, t=team.tid, p=UUID(team.data["pool_id"]))
    mid = await db_session.scalar(text(INSERT), args)
    await db_session.execute(
        text(
            """UPDATE talent_pool_members SET consent_state='granted',
    consent_granted_at=now(),consent_version='v1',consent_expires_at=now()+interval '1 day' WHERE id=:id"""
        ),
        dict(id=mid),
    )
    await db_session.commit()
    other = Application(
        created_at=func.clock_timestamp(),
        tenant_id=team.tid,
        candidate_id=app.candidate_id,
        job_id=job.id,
        current_status="Hired",
        source="portal",
    )
    db_session.add(other)
    await db_session.commit()
    await db_session.execute(text("update talent_pool_members set removed_at=now() where id=:id"), dict(id=mid))
    await db_session.commit()
    data = await rows(client, team.h)
    assert data["manual"]["pool_candidates"] == 1
    assert data["unknown"]["pool_applications"] == data["unknown"]["pool_hires"] == 1
    assert data["unknown"]["applications"] == 2 and data["unknown"]["hire_rate"] == 50
    assert data["portal"]["submitted_hires"] == 1
    trend = await client.get("/api/v1/analytics/applications-trend?days=7", headers=team.h)
    assert trend.status_code == 200 and trend.json()["series"][-1]["count"] == 2
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(text("update applications set source='referral' where id=:id"), dict(id=other.id))
    assert (await client.get(URL, headers=team.h, params={"job_id": str(uuid4())})).status_code == 404

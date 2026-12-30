"""آزمون HTTP با نشست آزمایشی و PostgreSQL واقعی."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.models import Job
from tests.integration.conftest import auth_headers

BASE = "/api/v1/talent-pools/"


def member(a):
    now = datetime.now(timezone.utc)
    return dict(
        application_id=str(a.id),
        candidate_id=str(a.candidate_id),
        source="manual",
        consent_version="v1",
        consent_granted_at=(now - timedelta(days=1)).isoformat(),
        consent_expires_at=(now + timedelta(days=30)).isoformat(),
    )


async def create(client, h, name):
    r = await client.post(BASE, headers=h, json={"name": name})
    assert r.status_code == 201, r.text
    return BASE + r.json()["id"] + "/"


@pytest.fixture
async def team(client, make_user, make_application):
    hr = await make_user("HR_Manager")
    a, _, job = await make_application()
    b, _, _ = await make_application(job=job)
    h = auth_headers(hr)
    pool = await create(client, h, "گروه یک")
    return h, pool, [member(a), member(b)]


async def test_directory_scope_and_selection(client, team, make_tenant, make_user):
    h, path, people = team
    reviewer = auth_headers(await make_user("Interviewer"))

    async def search(**kwargs):
        return await client.post(path + "directory/", headers=h, json=kwargs)

    for person in people:
        assert (await client.post(path + "members/", headers=h, json=person)).status_code == 201
    assert (await client.get(path, headers=h)).json()["member_count"] == 2
    first = (await search(limit=1)).json()
    cursor = first["next_cursor"]
    assert cursor
    row = first["items"][0]
    other = (await search(cursor=cursor)).json()
    assert len(other["items"]) == 1 and other["items"][0]["id"] != row["id"]
    assert (await search(cursor=cursor, sort="highest")).status_code == 400
    assert (await search(cursor=cursor, search="x")).status_code == 400
    assert (await search(sort="highest", source="missing")).json()["items"] == []
    assert len((await search(source="manual")).json()["items"]) == 2
    assert (await search(minimum=80, maximum=60)).status_code == 422
    assert (
        await client.post(
            path + "members/bulk/",
            headers=h,
            json=dict(operation="remove", candidate_ids=[row["candidate_id"]], membership_ids=[str(uuid4())]),
        )
    ).status_code == 409
    _, admin = await make_tenant()
    for headers, code in [(auth_headers(admin), 404), (reviewer, 403)]:
        r = await client.post(path + "directory/", headers=headers, json={})
        assert r.status_code == code


async def test_crud_archive_and_noop(client, db_session, make_tenant):
    _, admin = await make_tenant()
    admin_id, tenant_id = admin.id, admin.tenant_id
    h = auth_headers(admin)
    path = await create(client, h, "  توسعه  ")
    assert (await client.get(path, headers=h)).json()["name"] == "توسعه"
    assert (await client.post(BASE, headers=h, json={"name": "توسعه"})).status_code == 409
    for bad in [{"name": " "}, {"name": None}, {}, {"tenant_id": str(tenant_id)}, {"description": "x" * 4001}]:
        assert (await client.patch(path, headers=h, json=bad)).status_code == 422
    for _ in range(2):
        r = await client.patch(path, headers=h, json={"description": "شرح", "name": "جدید"})
        assert r.status_code == 200 and r.json()["description"] == "شرح"
    assert (await client.get(BASE, headers=h)).json()["items"][0]["name"] == "جدید"
    for _ in range(2):
        assert (await client.delete(path, headers=h)).status_code == 204
    assert (await client.get(path, headers=h)).json()["archived_at"]
    assert not (await client.get(BASE, headers=h)).json()["items"]
    assert len((await client.get(BASE + "?status=archived", headers=h)).json()["items"]) == 1
    assert (await client.patch(path, headers=h, json={"name": "Y"})).status_code == 409
    assert (await client.get(path + "members/", headers=h)).status_code == 409
    assert (await client.delete(path + f"members/{uuid4()}/", headers=h)).status_code == 409
    actions = await db_session.scalars(text("SELECT action FROM audit WHERE user_id=:u"), {"u": admin_id})
    assert sorted(actions) == ["crm.talent_pools.ARCHIVE", "crm.talent_pools.INSERT", "crm.talent_pools.UPDATE"]


async def test_single_history_and_validation(team, client, db_session):
    h, path, (a, b) = team
    url = path + "members/"
    for bad, code in [
        ({"tenant_id": str(uuid4())}, 422),
        ({"candidate_id": b["candidate_id"]}, 404),
        ({"candidate_id": str(uuid4())}, 404),
        ({"consent_expires_at": "2020-01-01T00:00:00Z"}, 422),
        ({"source": "  "}, 422),
    ]:
        assert (await client.post(url, headers=h, json={**a, **bad})).status_code == code
    first = await client.post(url, headers=h, json=a)
    assert first.status_code == 201, first.text
    assert (await client.post(url, headers=h, json=a)).status_code == 409
    target = url + a["candidate_id"] + "/"
    assert (await client.delete(target, headers=h)).status_code == 204
    assert (await client.delete(target, headers=h)).status_code == 404
    assert (await client.post(url, headers=h, json=a)).json()["id"] != first.json()["id"]
    assert (
        await db_session.scalar(
            text("select count(*) from talent_pool_members where candidate_id=:c"), {"c": a["candidate_id"]}
        )
        == 2
    )


async def test_bulk_move_history_audit_and_remove(team, client, db_session):
    h, path, members = team
    dest = await create(client, h, "مقصد")
    ids = [m["candidate_id"] for m in members]
    url = path + "members/bulk/"
    add = await client.post(url, headers=h, json={"operation": "add", "members": members})
    assert add.status_code == 200 and add.json()["affected"] == 2, add.text
    move = {"operation": "move", "candidate_ids": ids, "destination_pool_id": dest.split("/")[-2]}
    result = await client.post(url, headers=h, json=move)
    assert result.status_code == 200, result.text
    events = (
        await db_session.execute(
            text("SELECT action,operation_kind,resource_id FROM audit WHERE operation_id=:id"),
            {"id": result.json()["operation_id"]},
        )
    ).all()
    assert len(events) == 4 and len({e.resource_id for e in events}) == 4
    assert {e.operation_kind for e in events} == {"bulk_move"}
    assert sorted(e.action.split(".")[-1] for e in events) == ["INSERT", "INSERT", "REMOVE", "REMOVE"]
    assert not (await client.get(path + "members/", headers=h)).json()["items"]
    rows = (await client.get(dest + "members/", headers=h)).json()["items"]
    assert {r["candidate_id"] for r in rows} == set(ids)
    assert all(r["consent_state"] == "pending" and r["consent_expires_at"] is None for r in rows)
    remove = {"operation": "remove", "candidate_ids": ids}
    r = await client.post(dest + "members/bulk/", headers=h, json=remove)
    assert r.status_code == 200 and r.json()["affected"] == 2
    assert (await client.post(dest + "members/bulk/", headers=h, json=remove)).status_code == 404


async def test_invalid_bulk_and_atomicity(team, client, db_session):
    h, path, members = team
    a, b = members
    ids = [m["candidate_id"] for m in members]
    url = path + "members/bulk/"
    for data in [
        {"operation": "add", "members": []},
        {"operation": "add", "members": [a, a]},
        {"operation": "remove", "candidate_ids": []},
        {"operation": "remove", "candidate_ids": ids * 2},
        {"operation": "remove", "candidate_ids": [str(uuid4()) for _ in range(201)]},
        {"operation": "move", "candidate_ids": ids},
        {"operation": "move", "candidate_ids": ids, "destination_pool_id": path.split("/")[-2]},
        {"operation": "unknown"},
    ]:
        assert (await client.post(url, headers=h, json=data)).status_code == 422
    assert (
        await client.post(BASE + f"{uuid4()}/members/bulk/", headers=h, json={"operation": "add", "members": members})
    ).status_code == 404
    assert (
        await client.post(
            url, headers=h, json={"operation": "add", "members": [a, {**b, "application_id": str(uuid4())}]}
        )
    ).status_code == 404
    assert (await client.post(path + "members/", headers=h, json=a)).status_code == 201
    assert (await client.post(url, headers=h, json={"operation": "add", "members": members})).status_code == 409
    assert (await client.post(url, headers=h, json={"operation": "remove", "candidate_ids": ids})).status_code == 404
    assert (
        await client.post(
            url, headers=h, json={"operation": "move", "candidate_ids": ids, "destination_pool_id": str(uuid4())}
        )
    ).status_code == 404
    assert len((await client.get(path + "members/", headers=h)).json()["items"]) == 1
    assert await db_session.scalar(text("SELECT count(*) FROM audit WHERE operation_id IS NOT NULL")) == 1


async def test_failure_after_source_update_rolls_back(team, client, db_session):
    h, path, members = team
    dest = await create(client, h, "مقصد")
    url = path + "members/bulk/"
    assert (await client.post(url, headers=h, json={"operation": "add", "members": members})).status_code == 200
    # خطای واقعی قید مقصد پس از اجرای UPDATE و تریگر ممیزی مبدأ
    target = dest.split("/")[-2]
    await db_session.execute(
        text(
            f"ALTER TABLE talent_pool_members ADD CONSTRAINT test_destination "
            f"CHECK (pool_id <> '{target}'::uuid) NOT VALID"
        )
    )
    await db_session.commit()
    data = {"operation": "move", "candidate_ids": [m["candidate_id"] for m in members], "destination_pool_id": target}
    assert (await client.post(url, headers=h, json=data)).status_code == 409
    assert len((await client.get(path + "members/", headers=h)).json()["items"]) == 2
    assert not (await client.get(dest + "members/", headers=h)).json()["items"]
    assert await db_session.scalar(text("SELECT count(*) FROM audit WHERE operation_kind='bulk_move'")) == 0


async def test_rbac_and_foreign_objects(team, client, db_session, make_user, make_tenant, make_application):
    h, path, members = team
    org, owner = await make_tenant()
    other = auth_headers(owner)
    foreign = await create(client, other, "سازمان دوم")
    # ایجاد درخواست مستقل متعلق به سازمان دوم
    job = Job(title="Other", tenant_id=org.id, created_by=owner.id)
    db_session.add(job)
    await db_session.flush()
    other_app, _, _ = await make_application(job=job)
    foreign_member = member(other_app)
    assert (await client.get(BASE)).status_code in (401, 403)
    for role in ["Candidate", "Interviewer"]:
        bad = auth_headers(await make_user(role))
        assert (await client.get(BASE, headers=bad)).status_code == 403
        assert (await client.post(path + "members/", headers=bad, json=members[0])).status_code == 403
    assert (await client.get(path, headers=other)).status_code == 404
    assert (await client.delete(path, headers=other)).status_code == 404
    assert (await client.get(path + "members/", headers=other)).status_code == 404
    url = path + "members/bulk/"
    assert (
        await client.post(url, headers=h, json={"operation": "add", "members": [members[0], foreign_member]})
    ).status_code == 404
    assert not (await client.get(path + "members/", headers=h)).json()["items"]
    assert (
        await client.post(
            url,
            headers=h,
            json={
                "operation": "move",
                "candidate_ids": [members[0]["candidate_id"]],
                "destination_pool_id": foreign.split("/")[-2],
            },
        )
    ).status_code == 404


async def test_pool_cursor_filters_and_changes(client, make_tenant):
    _, owner = await make_tenant()
    h = auth_headers(owner)
    for name in ("CRM1", "CRM2", "CRM3", "Other"):
        await create(client, h, name)
    params = {"name": "crm", "status": "active", "limit": 1, "since": "2020-01-01T00:00:00Z"}
    first = (await client.get(BASE, headers=h, params=params)).json()
    assert first["has_next"] and not first["has_previous"]
    token = first["next_cursor"]
    assert token == (await client.get(BASE, headers=h, params=params)).json()["next_cursor"]
    await client.delete(BASE + first["items"][0]["id"] + "/", headers=h)
    # در تراکنش بیرونی تست now() ثابت است؛ جای درج جدید را UUID تعیین می‌کند.
    new_id = (await create(client, h, "CRM4")).split("/")[-2]
    second = (await client.get(BASE, headers=h, params={**params, "cursor": token, "limit": 5})).json()
    expected = {"CRM1", "CRM2", "CRM3"} - {first["items"][0]["name"]}
    if new_id < first["items"][0]["id"]:
        expected.add("CRM4")
    assert {item["name"] for item in second["items"]} == expected
    assert len(second["items"]) == len(expected) and not second["has_next"]
    assert first["items"][0]["id"] not in {x["id"] for x in second["items"]}
    for bad in [{"cursor": "bad"}, {"cursor": token, "name": "Other"}, {"cursor": token + "x"}, {"cursor": "نامعتبر"}]:
        assert (await client.get(BASE, headers=h, params=bad)).status_code == 400
    for bad in [
        {"limit": 101},
        {"limit": 0},
        {"status": "other"},
        {"tenant_id": "x"},
        {"since": "x"},
        {"since": "2030-01-01T00:00:00Z", "until": "2020-01-01T00:00:00Z"},
    ]:
        assert (await client.get(BASE, headers=h, params=bad)).status_code == 422
    assert not (await client.get(BASE, headers=h, params={"name": "%"})).json()["items"]


async def test_member_cursor_and_filters(team, client):
    h, path, members = team
    url = path + "members/"
    assert (
        await client.post(url + "bulk/", headers=h, json={"operation": "add", "members": members})
    ).status_code == 200
    assert not (await client.get(url, headers=h, params={"consent": "valid"})).json()["items"]
    params = {"source": "manual", "consent": "pending", "limit": 1}
    first = (await client.get(url, headers=h, params=params)).json()
    one = first["items"][0]
    params["cursor"] = first["next_cursor"]
    assert (await client.delete(url + one["candidate_id"] + "/", headers=h)).status_code == 204
    last = (await client.get(url, headers=h, params=params)).json()
    two = last["items"][0]
    assert two["id"] != one["id"] and not last["has_next"]
    filters = {k: two[k] for k in ("source", "candidate_id", "application_id", "added_by")}
    assert (await client.get(url, headers=h, params=filters)).json()["items"] == [two]
    assert not (await client.get(url, headers=h, params={"consent": "expired"})).json()["items"]
    assert (await client.get(url, headers=h, params={"candidate_id": "bad"})).status_code == 422


async def test_destination_conflict_and_archived_pool(team, client, db_session):
    h, path, members = team
    dest = await create(client, h, "دوم")
    url = path + "members/bulk/"
    assert (await client.post(url, headers=h, json={"operation": "add", "members": members})).status_code == 200
    assert (await client.post(dest + "members/", headers=h, json=members[0])).status_code == 201
    move = {
        "operation": "move",
        "candidate_ids": [m["candidate_id"] for m in members],
        "destination_pool_id": dest.split("/")[-2],
    }
    assert (await client.post(url, headers=h, json=move)).status_code == 409
    assert (await client.delete(dest, headers=h)).status_code == 204
    assert (await client.post(url, headers=h, json=move)).status_code == 409
    assert (await client.post(dest + "members/", headers=h, json=members[1])).status_code == 409
    assert len((await client.get(path + "members/", headers=h)).json()["items"]) == 2
    assert await db_session.scalar(text("select count(*) from audit where operation_kind='bulk_move'")) == 0


async def test_maximum_batch_and_query_count(team, client, db_session):
    from sqlalchemy import event

    h, path, (sample, _) = team
    rows = (
        await db_session.execute(
            text(
                """
        WITH people AS (
          INSERT INTO users (id,email,password_hash,role,is_active)
          SELECT gen_random_uuid(),gen_random_uuid()::text || '@crm.test','!','Candidate',true
          FROM generate_series(1,200) RETURNING id
        ), profiles AS (
          INSERT INTO candidates(id,user_id,first_name,last_name)
          SELECT gen_random_uuid(),id,'A','B' FROM people RETURNING id
        )
        INSERT INTO applications(id,tenant_id,job_id,candidate_id,current_status)
        SELECT gen_random_uuid(),a.tenant_id,a.job_id,p.id,'Rejected'
        FROM profiles p CROSS JOIN applications a WHERE a.id=:a RETURNING id,candidate_id
    """
            ),
            {"a": sample["application_id"]},
        )
    ).all()
    assert len(rows) == 200
    data = {"operation": "add", "members": [member(a) for a in rows]}
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if "talent_pool_members" in statement:
            statements.append(statement.split()[0].upper())

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", record)
    try:
        result = await client.post(path + "members/bulk/", headers=h, json=data)
    finally:
        event.remove(bind, "before_cursor_execute", record)
    assert result.status_code == 200 and result.json()["affected"] == 200, result.text
    assert statements == ["SELECT", "INSERT"]
    assert (
        await db_session.scalar(
            text("SELECT count(*) FROM audit WHERE operation_id=:id"), {"id": result.json()["operation_id"]}
        )
        == 200
    )
    page = (await client.get(path + "members/?limit=100", headers=h)).json()
    next_page = (
        await client.get(path + "members/", headers=h, params={"limit": 100, "cursor": page["next_cursor"]})
    ).json()
    assert not next_page["has_next"]
    assert len({m["candidate_id"] for m in page["items"] + next_page["items"]}) == 200


async def test_member_crm(client, db_session, make_user, make_application, make_tenant):
    a, _, _ = await make_application(status="Applied")
    person = member(a)
    manager = await make_user("HR_Manager")
    peer = await make_user("HR_Manager")
    peer_id = str(peer.id)
    other = auth_headers(peer)
    h = auth_headers(manager)
    reviewer = auth_headers(await make_user("Interviewer"))
    _, admin = await make_tenant()
    outsider = auth_headers(admin)
    path = await create(client, h, "استخر آزمون پنل")
    r = await client.post(path + "members/", headers=h, json=person)
    key = r.json()["id"]
    url = path + "crm/" + key + "/"

    async def send(action, headers=h, **fields):
        return await client.post(url, headers=headers, json=dict(action=action, **fields))

    assert not (await client.get(url, headers=h)).json()["visible"]
    assert (await send("create", name="پیش از رضایت")).status_code == 403
    await db_session.execute(
        text(
            """UPDATE talent_pool_members SET consent_state='granted',
    consent_granted_at=now(),consent_version='test',consent_expires_at=now()+interval '1 day' WHERE id=:key"""
        ),
        {"key": key},
    )
    await db_session.commit()
    assert (await client.get(url, headers=reviewer)).status_code == 403
    assert (await client.get(url, headers=outsider)).status_code == 404
    assert (await send("create", headers=outsider, name="محرمانه")).status_code == 404
    profile = await client.get(url, headers=h)
    assert profile.json()["name"] == "Sara Ahmadi" and "no-store" in profile.headers["cache-control"]
    people = await client.get(url + "colleagues/", headers=h)
    assert peer_id in [p["id"] for p in people.json()]
    assert (await send("create", name="اولویت")).status_code == 200
    tag = (await client.get(url, headers=h)).json()["tags"][0]
    assert (await send("detach", link_id=tag["link_id"])).status_code == 200
    assert (await send("assign", tag_id=tag["id"])).status_code == 200
    assert (await send("detach", link_id=tag["link_id"])).status_code == 409
    assert (await send("note", content="خصوصی", is_private=True, mentions=[peer_id])).status_code == 422
    assert (await send("note", content="خصوصی", is_private=True, mentions=[])).status_code == 200
    assert not (await client.get(url + "notes/", headers=other)).json()["items"]
    note = (await client.get(url + "notes/", headers=h)).json()["items"][0]
    version = dict(id=note["id"], expected_updated_at=note["updated_at"])
    assert (await send("delete", headers=other, **version)).status_code == 404
    assert (await send("edit", content="مشترک", is_private=False, mentions=[peer_id], **version)).status_code == 200
    assert (await client.get(url + "notes/", headers=other)).json()["items"][0]["mentions"] == [peer_id]
    assert (await send("edit", content="کهنه", is_private=True, mentions=[], **version)).status_code == 409
    assert (await send("delete", **version)).status_code == 409

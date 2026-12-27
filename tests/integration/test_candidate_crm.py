"""درخواست‌های HTTP، سیاست‌های دسترسی و ممیزی تراکنشی."""

from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.integration.conftest import auth_headers

TAGS = "/api/v1/candidate-tags/"


@pytest.fixture
async def team(client, make_application, make_user, make_tenant):
    a, candidate, job = await make_application()
    author = await make_user("HR_Manager")
    peer = await make_user("Admin")
    _, other = await make_tenant()
    return dict(
        base=f"/api/v1/candidates/{a.candidate_id}/",
        app=str(a.id),
        h=auth_headers(author),
        peer=auth_headers(peer),
        other=auth_headers(other),
        candidate=auth_headers(candidate),
        target=str(peer.id),
        foreign=str(other.id),
        user=str(author.id),
        candidate_user=str(candidate.id),
    )


async def post_note(client, t, **fields):
    response = await client.post(
        t["base"] + "notes/", headers=t["h"], json={"application_id": t["app"], "content": "متن داخلی", **fields}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_private_and_shared_notes(client, team, db_session):
    t = team
    url = t["base"] + "notes/"
    note = await post_note(client, t)
    path = url + note["id"] + "/"
    assert (await client.get(path, headers=t["h"])).json() == note
    assert (await client.get(path, headers=t["peer"])).status_code == 404
    assert not (await client.get(url, headers=t["peer"])).json()["items"]
    assert (await client.get(path, headers=t["other"])).status_code == 404
    assert (await client.delete(path, headers=t["peer"])).status_code == 404
    assert (await client.patch(path, headers=t["h"], json={"mentions": [t["target"]]})).status_code == 422
    shared = await client.patch(
        path,
        headers=t["h"],
        json={
            "is_private": False,
            "mentions": [t["target"]],
            "content": "جدید",
            "expected_updated_at": note["updated_at"],
        },
    )
    assert shared.status_code == 200, shared.text
    assert shared.json()["created_at"] == note["created_at"] and shared.json()["updated_at"] != note["updated_at"]
    assert (await client.get(url + "?mentioned_me=true", headers=t["peer"])).json()["items"] == [shared.json()]
    assert (await client.patch(path, headers=t["peer"], json={"content": "x"})).status_code == 404
    assert (
        await client.patch(path, headers=t["h"], json={"content": "x", "expected_updated_at": note["updated_at"]})
    ).status_code == 409
    assert (await client.delete(path, headers=t["h"])).status_code == 204
    assert (await client.get(path, headers=t["h"])).status_code == 404
    assert await db_session.scalar(text("select count(*) from mention_outbox")) == 0
    actions = (await db_session.scalars(text("select action from audit where user_id=:id"), {"id": t["user"]})).all()
    assert sorted(actions) == sorted(
        ["crm.candidate_notes." + x for x in ("INSERT", "UPDATE", "DELETE")]
        + ["crm.candidate_note_mentions.INSERT", "crm.candidate_note_mentions.DELETE"]
    )


async def test_mention_diff_and_privacy(client, team, make_user, db_session):
    t = team
    second = str((await make_user("HR_Manager")).id)
    note = await post_note(client, t, is_private=False, mentions=[t["target"]])
    path = t["base"] + "notes/" + note["id"] + "/"
    original = await db_session.scalar(text("select mention_id from mention_outbox"))
    for ids in [[t["target"]], [second, t["target"]], [second]]:
        response = await client.patch(path, headers=t["h"], json={"mentions": ids})
        assert response.status_code == 200, response.text
        assert sorted(response.json()["mentions"]) == sorted(ids)
        pending = (await db_session.scalars(text("select mention_id from mention_outbox"))).all()
        assert len(pending) == len(ids) and (original in pending) == (t["target"] in ids)
    r = await client.patch(path, headers=t["h"], json={"is_private": True})
    assert r.status_code == 200 and r.json()["mentions"] == []
    assert await db_session.scalar(text("select count(*) from mention_outbox")) == 0


async def test_invalid_mentions_and_roles(client, team, make_user, db_session):
    t = team
    url = t["base"] + "notes/"
    data = dict(content="محرمانه", application_id=t["app"], is_private=False)
    inactive = await make_user("Admin", is_active=False)
    interviewer = await make_user("Interviewer")
    denied = auth_headers(interviewer)
    for uid in [
        str(inactive.id),
        str(interviewer.id),
        t["candidate_user"],
        t["user"],
        t["foreign"],
        str(uuid4()),
        "bad",
    ]:
        assert (await client.post(url, headers=t["h"], json={**data, "mentions": [uid]})).status_code == 422
    for h in (denied, t["candidate"]):
        for endpoint in [url, TAGS, t["base"] + "tags/"]:
            assert (await client.get(endpoint, headers=h)).status_code == 403
        assert (await client.post(url, headers=h, json=data)).status_code == 403
    assert (await client.post(url, headers=t["other"], json=data)).status_code == 404
    assert (await client.post(url, headers=t["h"], json={**data, "application_id": str(uuid4())})).status_code == 404
    assert await db_session.scalar(text("select count(*) from mention_outbox")) == 0


async def pages(client, h, url, params):
    first = await client.get(url, headers=h, params={"limit": 1, **params})
    assert first.status_code == 200, first.text
    token = first.json()["next_cursor"]
    assert token
    second = (await client.get(url, headers=h, params={**params, "cursor": token})).json()
    assert not second["has_next"]
    assert (await client.get(url, headers=h, params={**params, "cursor": token + "x"})).status_code == 400
    return {i["id"] for i in first.json()["items"] + second["items"]}


async def test_note_pagination(client, team):
    t = team
    notes = [await post_note(client, t) for _ in range(2)]
    await post_note(client, t, is_private=False)
    assert await pages(client, t["h"], t["base"] + "notes/", {"is_private": "true"}) == {n["id"] for n in notes}


async def test_tags_and_links(client, team, db_session):
    t = team
    h = t["h"]
    url = t["base"] + "tags/"
    ids = []
    for name in ("CRM1", "CRM2"):
        r = await client.post(TAGS, headers=h, json={"name": name})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
        body = {"tag_id": ids[-1], "application_id": t["app"]}
        assert (await client.post(url, headers=h, json=body)).status_code == 201
        assert (await client.post(url, headers=h, json=body)).status_code == 409
    assert (await client.post(TAGS, headers=h, json={"name": " crm1 "})).status_code == 409
    assert await pages(client, h, TAGS, {"name": "crm"}) == set(ids)
    assert await pages(client, h, url, {"created_by": t["user"]}) == set(ids)
    path = TAGS + ids[0] + "/"
    assert (await client.get(path, headers=t["other"])).status_code == 404
    assert (await client.get(path + "candidates/", headers=t["other"])).status_code == 404
    result = (await client.get(path + "candidates/", headers=t["peer"], params={"added_by": t["user"]})).json()
    assert [r["application_id"] for r in result["items"]] == [t["app"]]
    foreign = (await client.post(TAGS, headers=t["other"], json={"name": "CRM1"})).json()["id"]
    assert (await client.post(url, headers=h, json={"tag_id": foreign, "application_id": t["app"]})).status_code == 404
    assert (await client.patch(path, headers=h, json={"name": "CRM2"})).status_code == 409
    assert (await client.patch(path, headers=h, json={"name": "مهارت", "description": "داخلی"})).status_code == 200
    assert (await client.get(path, headers=h)).json()["description"] == "داخلی"
    assert (await client.delete(path, headers=h)).status_code == 409
    assert (await client.delete(url + ids[0] + "/", headers=h)).status_code == 204
    assert (await client.delete(path, headers=h)).status_code == 204
    assert (await client.get(path, headers=h)).status_code == 404
    actions = (await db_session.scalars(text("select action from audit where user_id=:id"), {"id": t["user"]})).all()
    assert sorted(actions) == sorted(
        ["crm.candidate_tags." + x for x in ("INSERT", "INSERT", "UPDATE", "DELETE")]
        + ["crm.candidate_tag_links." + x for x in ("INSERT", "INSERT", "DELETE")]
    )


async def test_profile_binding_and_tag_candidate_pages(team, client, make_application):
    t = team
    h = t["h"]
    other, _, _ = await make_application()
    other_id = str(other.id)
    second = f"/api/v1/candidates/{other.candidate_id}/"
    note = await post_note(client, t, is_private=False)
    assert (await client.get(second + "notes/" + note["id"] + "/", headers=h)).status_code == 404
    tag = (await client.post(TAGS, headers=h, json={"name": "گروه"})).json()["id"]
    link = {"tag_id": tag, "application_id": t["app"]}
    assert (await client.post(second + "tags/", headers=h, json=link)).status_code == 404
    assigned = set()
    for path, app_id in ((second, other_id), (t["base"], t["app"])):
        response = await client.post(path + "tags/", headers=h, json={"tag_id": tag, "application_id": app_id})
        assert response.status_code == 201
        assigned.add(response.json()["id"])
    assert await pages(client, h, TAGS + tag + "/candidates/", {"added_by": t["user"]}) == assigned
    assert (await client.delete(t["base"] + "tags/" + tag + "/", headers=t["other"])).status_code == 404
    assert (await client.get(t["base"] + "tags/", headers=t["other"])).status_code == 404
    assert (await client.patch(TAGS + tag + "/", headers=t["other"], json={"name": "x"})).status_code == 404
    assert (await client.delete(TAGS + tag + "/", headers=t["other"])).status_code == 404
    assert (await client.get(TAGS + tag + "/", headers=h)).json()["name"] == "گروه"

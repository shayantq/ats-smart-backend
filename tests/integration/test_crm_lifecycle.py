"""عبور یک پرونده از ماشین وضعیت، اعلان، عضویت و پاک‌سازی در نشست‌های مستقل."""

import pytest
from sqlalchemy import text

from app.db.session import get_db
from app.main import app as api
from app.models import User
from app.tasks import consent, mentions, recommendations
from tests.integration.conftest import auth_headers
from tests.integration.test_mention_delivery import crm_sessions, setup  # noqa: F401
from tests.integration.test_pool_consent import links
from tests.integration.test_recommendations import BASE, POOLS, reject

TAGS = "/api/v1/candidate-tags/"


async def test_crm_lifecycle(client, setup, monkeypatch):  # noqa: F811
    factory, actor, app, recipient = setup

    async def session():
        async with factory() as db:
            yield db

    async def scalar(sql):
        async with factory() as db:
            return await db.scalar(text(sql))

    async def tick():
        async with factory.begin() as db:
            job = (await db.execute(consent.CLAIM)).one()
        await consent.process(factory, job.tenant_id, job.user_id, job.event_id)

    mail = []
    monkeypatch.setattr(consent, "send_email", lambda **kw: mail.append(kw["text_body"]))
    async with factory.begin() as db:
        await db.execute(text("UPDATE applications SET current_status='HR Interview'"))
        await db.execute(
            text("INSERT INTO pool_retention VALUES(:t,'v1','همکاری آینده',30,5,1,0,3,true)"), {"t": actor.tenant}
        )
        h = auth_headers((await db.get(User, actor.user)))
        peer = auth_headers((await db.get(User, recipient)))
    api.dependency_overrides[get_db] = session
    candidate = f"/api/v1/candidates/{app.candidate_id}/"
    assert (await reject(client, h, app.id, "HR Interview")).status_code == 200
    rec = (await client.get(BASE, headers=h)).json()["items"][0]
    event = await scalar(
        "SELECT id FROM recommendation_outbox WHERE user_id=(SELECT id FROM users WHERE role='HR_Manager')"
    )
    await recommendations.deliver(actor.tenant, recipient, event)
    pool = (await client.post(POOLS, headers=h, json={"name": "توسعه"})).json()["id"]
    path = BASE + rec["id"] + "/add/"
    assert (await client.post(path, headers=h, json={"pool_id": pool})).status_code == 200
    assert (await client.post(path, headers=h, json={"pool_id": pool})).status_code == 409
    members = POOLS + pool + "/members/?consent=valid"
    assert not (await client.get(members, headers=h)).json()["items"]
    await tick()
    token, leave = links(mail)

    async def action(kind, key):
        return await client.post(
            "/api/v1/pool-consent/" + kind + "/", content=key, headers={"Content-Type": "text/plain"}
        )

    assert (await action("confirm", token)).status_code == 200
    assert (await client.get(members, headers=h)).json()["items"][0]["id"] == str(
        await scalar("SELECT membership_id FROM talent_recommendations")
    )
    payload = {
        "application_id": str(app.id),
        "content": "یادداشت مشترک",
        "is_private": False,
        "mentions": [str(recipient)],
    }
    for _ in range(2):
        assert (await client.post(candidate + "notes/", json=payload, headers=h)).status_code == 201
    notes = candidate + "notes/?limit=1"
    cursor = (await client.get(notes, headers=h)).json()["next_cursor"]
    assert (await client.get(notes + "&cursor=" + cursor, headers=peer)).status_code == 400
    mention = await scalar("SELECT mention_id FROM mention_outbox LIMIT 1")
    await mentions.deliver(actor.tenant, recipient, mention)
    await mentions.deliver(actor.tenant, recipient, mention)
    notices = "/api/v1/notifications/me"
    assert (await client.get(notices, headers=peer)).json()["unread_count"] == 2
    tag = (await client.post(TAGS, json={"name": "فنی"}, headers=h)).json()["id"]
    assert (
        await client.post(candidate + "tags/", json={"tag_id": tag, "application_id": str(app.id)}, headers=h)
    ).status_code == 201
    assert (await action("withdraw", leave)).status_code == 200
    assert (await client.get(notices, headers=peer)).json()["unread_count"] == 0
    assert not (await client.get(candidate + "notes/", headers=h)).json()["items"]
    await tick()
    assert await scalar("SELECT consent_state FROM talent_pool_members") == "anonymized"
    for table in (
        "notifications",
        "mention_outbox",
        "recommendation_outbox",
        "talent_recommendations",
        "candidate_notes",
        "candidate_tag_links",
    ):
        assert not await scalar(f"SELECT count(*) FROM {table}")
    for table in ("applications", "status_history", "candidate_tags"):
        assert await scalar(f"SELECT count(*) FROM {table}") == 1
    assert await scalar("SELECT count(*) FROM audit WHERE action='crm.consent.anonymized'") == 1


@pytest.mark.parametrize("hold", [True, False])
async def test_account_erasure_and_hold(client, make_application, make_user, db_session, hold):
    a, user, _ = await make_application(status="HR Interview")
    h = auth_headers(await make_user("HR_Manager"))
    person = auth_headers(user)
    assert (await reject(client, h, a.id, "HR Interview")).status_code == 200
    pool = (await client.post(POOLS, headers=h, json={"name": "آزمون"})).json()["id"]
    link = POOLS + pool + "/members/"
    record = {"application_id": str(a.id), "candidate_id": str(a.candidate_id)}
    assert (await client.post(link, headers=h, json=record)).status_code == 201
    await db_session.execute(
        text("UPDATE pool_consent_work SET legal_hold=:hold,lease=gen_random_uuid()"), {"hold": hold}
    )
    response = await client.delete("/api/v1/candidates/me/", headers=person)
    assert response.status_code == (409 if hold else 200)
    for url in (BASE, link):
        assert bool((await client.get(url, headers=h)).json()["items"]) == hold
    assert await db_session.scalar(text("SELECT lease IS NULL FROM pool_consent_work")) == (not hold)
    assert await db_session.scalar(text("SELECT consent_state FROM talent_pool_members")) == (
        "pending" if hold else "withdrawn"
    )

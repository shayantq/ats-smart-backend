"""Personal reports with real PostgreSQL aggregates and tied cursor timestamps."""

import asyncio
from decimal import Decimal
from time import perf_counter
from uuid import uuid4

import pytest

from app.core.application_transition import record_transition
from app.models import Application, Candidate, User
from app.routers.referrals import summary, tracking
from tests.integration.test_referral_foundation import foundation, sessions, VERSION  # noqa: F401
from tests.integration.test_referral_attribution import accepted, apply
from tests.integration.test_referral_progress import linked  # noqa: F401


@pytest.mark.asyncio
async def test_mixed_ledger(linked):  # noqa: F811
    factory, a, run, move = linked
    employee = User(id=a["e"], role="Employee", tenant_id=a["t"])
    path = ["Applied", "Screening", "Technical Interview", "HR Interview", "Offer", "Accepted", "Hired"]
    for stage in path:
        await move(stage)
    await run(VERSION.replace("'USD'", "'EUR'"), n=2, amount=Decimal("789.0123"), days=0)
    async with factory.begin() as db:
        person = User(email=f"{uuid4()}@example.org", password_hash="!", role="Candidate")
        db.add(person)
        await db.flush()
        candidate = Candidate(user_id=person.id, first_name="Test", last_name="Second")
        db.add(candidate)
        await db.flush()
        b = dict(a, person=person.id, c=candidate.id)
    await accepted(factory, b, link=False)
    async with factory.begin() as db:
        assert await apply(factory, b, db) == "verified"
    app_id = await run("SELECT id FROM applications WHERE candidate_id=:second", second=b["c"])
    for stage in path:
        async with factory.begin() as db:
            app = await db.get(Application, app_id)
            assert app
            await record_transition(db, app, a["hr"], stage)
    async with factory() as db:
        metrics = await summary(db, employee)
        assert metrics["applications"] == metrics["hires"] == 2
        assert metrics["direct"] == 1
        assert metrics["totals"] == [
            dict(amount="789.0123", currency="EUR", state="pending", count=1),
            dict(amount="1234.5678", currency="USD", state="pending", count=1),
        ]
        from app.routers.referral_rewards import rewards

        manager = User(id=a["hr"], role="HR_Manager", tenant_id=a["t"])
        financial = await rewards(db, manager, 0, "paid")
        assert not financial["items"]
        assert financial["totals"] == [
            dict(total="789.0123", currency="EUR", state="pending", count=1),
            dict(total="1234.5678", currency="USD", state="pending", count=1),
        ]
        items = (await tracking(db, employee))["items"]
        assert len(items) == 2 and {x["days"] for x in items} == {0, 3}
    await run(
        """INSERT INTO referral_requests(tenant_id,actor,job_id,kind,state,created_at)
      SELECT :t,:e,:j,'direct','expired',now() FROM generate_series(1,5000)"""
    )

    async def fetch(cursor=""):
        async with factory() as db:
            start = perf_counter()
            page = await tracking(db, employee, stage="expired", cursor=cursor)
            return page, (perf_counter() - start) * 1000

    page, _ = await fetch()
    cursor = page["next"]
    assert cursor is not None
    results = await asyncio.gather(*(fetch(cursor) for _ in range(8)))
    ids = {i["id"] for i in page["items"]}
    assert len(ids) == 15
    for current, _ in results:
        assert len(current["items"]) == 15 and not ids.intersection(i["id"] for i in current["items"])
        assert current == results[0][0]
    print("ledger_5000_ms", [round(ms, 1) for _, ms in results])
    async with factory() as db:
        assert (await summary(db, employee))["direct"] == 5001

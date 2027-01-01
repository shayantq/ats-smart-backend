import asyncio
from app.models import User
from uuid import uuid4
from time import perf_counter

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from app.routers.referral_rewards import change, Command, reward_status, rewards, leaderboard
from app.tasks.referrals import qualify, dispatch_probation, progress
from tests.integration.test_referral_progress import linked  # noqa:F401
from tests.integration.test_referral_foundation import foundation, sessions, VERSION  # noqa:F401

pytestmark = pytest.mark.asyncio


async def hire(linked, early=False):  # noqa:F811
    factory, a, run, move = linked
    await run(VERSION, n=2, days=80, amount=8000)
    for target in ["Applied", "Screening", "Technical Interview", "HR Interview", "Offer", "Accepted"]:
        await move(target)
    if early:
        await move("Hired")
    else:
        from app.core.application_transition import record_transition
        from app.models import Application
        from app.models.security import StatusHistory
        from sqlalchemy import event

        async with factory.begin() as db:
            app = await db.get(Application, a["app"])
            assert app
            hired_at = await db.scalar(text("SELECT now()-interval '72 hours'"))

            @event.listens_for(db.sync_session, "before_flush")
            def age(session, *args):
                for obj in session.new:
                    if isinstance(obj, StatusHistory):
                        obj.changed_at = hired_at

            await record_transition(db, app, a["hr"], "Hired")
    a["r"] = await run("SELECT id FROM referrals")
    a["w"] = await run("SELECT id FROM referral_rewards")
    assert await run("SELECT amount FROM referral_rewards") == a["amount"]
    assert await run("SELECT due_at-hired_at=interval '72 hours' FROM referral_rewards")

    def actor(role):
        return User(
            id=a[role],
            tenant_id=a["outside"] if role == "other" else a["t"],
            role={"hr": "HR_Manager", "admin": "Admin", "other": "Admin", "f": "Finance", "e": "Employee"}[role],
        )

    async def send(status, who="hr", op=None, **kw):
        async with factory() as db:
            return await reward_status(
                a["r"], Command(operation_id=op or uuid4(), status=status, confirmed=True, **kw), db, actor(who)
            )

    return actor, send


async def test_payment(linked, monkeypatch):  # noqa:F811
    factory, a, run, _ = linked
    actor, send = await hire(linked)
    for who in ("other", "e", "f"):
        with pytest.raises(HTTPException):
            await send("confirm", who)
    for us, expected in [(-1, False), (0, True), (1, True)]:
        assert (
            await run(
                """SELECT due_at<=hired_at+interval '72 hours'+:n*interval '1 microsecond'
                       FROM referral_rewards""",
                n=us,
            )
            == expected
        )
    op = uuid4()
    await send("confirm", op=op)
    assert (await send("confirm", op=op))["replayed"]

    async def dropped(*args, **kw):
        return "lost"

    monkeypatch.setattr("app.tasks.mentions.enqueue_task", dropped)
    counts = await asyncio.gather(*(task_count(factory) for _ in range(8)))
    assert sum(counts) == 1
    assert await task_count(factory) == 0
    await run("UPDATE referral_checks SET due_at=now()")
    assert await task_count(factory) == 1

    async def work():
        await qualify(factory, a["t"], a["w"], op)

    start = perf_counter()
    await asyncio.gather(*(work() for _ in range(24)))
    print("scheduler24", perf_counter() - start)
    assert await run("SELECT state FROM referral_rewards") == "eligible"
    with pytest.raises(RuntimeError):
        async with factory.begin() as db:
            await change(db, actor("hr"), a["r"], Command(operation_id=uuid4(), status="approved", confirmed=True))
            raise RuntimeError("abort")
    assert await run("SELECT state FROM referral_rewards") == "eligible"
    for status, who, extra in [("approved", "hr", {}), ("paid", "f", {"reference": "ref-231"})]:
        if status == "paid":
            with pytest.raises(RuntimeError):
                async with factory.begin() as db:
                    await change(
                        db, actor(who), a["r"], Command(operation_id=uuid4(), status="paid", confirmed=True, **extra)
                    )
                    raise RuntimeError("abort")
            assert not await run("SELECT count(*) FROM referral_payments")
            assert await run("SELECT state FROM referral_rewards") == "approved"
        results = await asyncio.gather(*(send(status, who, **extra) for _ in range(8)), return_exceptions=True)
        assert sum(isinstance(x, dict) for x in results) == 1
        assert sum(isinstance(x, HTTPException) and x.status_code == 409 for x in results) == 7
    assert await run("SELECT count(*) FROM referral_payments") == 1
    paid_op = await run("SELECT operation_id FROM referral_payments")
    assert (await send("paid", "f", op=paid_op, reference="REF-231"))["replayed"]
    with pytest.raises(HTTPException):
        await send("paid", "f", op=paid_op, reference="REF-232")
    assert await run("SELECT count(*) FROM referral_reward_history") == 4
    assert await run("SELECT count(*) FROM referral_outbox") == 14
    with pytest.raises(IntegrityError):
        await run("UPDATE referral_payments SET reference='oops'")
    await send("disputed", "f", reason="review")
    with pytest.raises(HTTPException) as stale:
        await send("reconciled", "f", reason="checked", expected_actions=0, expected_state="paid")
    assert stale.value.status_code == 409
    await send("reconciled", "f", reason="checked")
    async with factory() as db:
        data = await rewards(db, actor("f"), 0, None)
        items = data["items"]
        assert isinstance(items, list) and len(items) == 1
        assert items[0]["reference"] == "REF-231"
        assert items[0]["application_id"] is None
        assert data["totals"] == [dict(currency="USD", state="paid", total=str(a["amount"]), count=1)]
        assert "REF-231" not in str(await rewards(db, actor("e"), 0, None))
        from app.routers.referrals import tracking, summary

        ledger = await tracking(db, actor("e"), reward="paid")
        paid = ledger["items"][0]
        assert paid["paid_at"] and paid["confirmed_at"] and paid["days"] == 0
        assert "REF-231" not in str(ledger) and "checked" not in str(ledger)
        assert (await summary(db, actor("e")))["totals"] == [
            dict(currency=paid["currency"], amount=paid["amount"], count=1, state="paid")
        ]
        assert not (await rewards(db, actor("other"), 0, None))["items"]
        board = await leaderboard(db, actor("e"))
        assert board[0]["hires"] == 1 and board[0]["employee_id"] is None
        assert not await leaderboard(db, actor("other"))
    async with factory.begin() as db:
        ids = (
            await db.scalars(
                text(
                    """SELECT o.id FROM referral_outbox o JOIN referral_stream s ON s.event_id=o.event_id
             WHERE channel='in_app' ORDER BY seq"""
                )
            )
        ).all()
    for i in ids:
        await progress(factory, a["t"], a["e"], i)
    assert await run("SELECT count(*) FROM notifications WHERE user_id=:e") == 7


async def task_count(factory):
    return await dispatch_probation(factory)


@pytest.mark.parametrize("case", ["early", "race", "terminated", "revoked", "hr_revoked", "separation"])
async def test_controls(linked, case):  # noqa:F811
    from app.routers.referrals import tracking

    factory, a, run, _ = linked
    actor, send = await hire(linked, case == "early")
    async with factory() as db:
        record = (await tracking(db, actor("e")))["items"][0]
        assert record["days"] == (3 if case == "early" else 0)
        assert not record["confirmed_at"]
    if case == "early":
        with pytest.raises(HTTPException):
            await send("confirm")
        return
    op = uuid4()
    await send("confirm", op=op)
    if case == "terminated":
        await send("terminated", reason="employment ended")
    if case == "hr_revoked":
        await run("UPDATE users SET is_active=false WHERE id=:hr")
        await qualify(factory, a["t"], a["w"], op)
        assert await run("SELECT state FROM referral_rewards") == "pending"
        assert not await run("SELECT count(*) FROM referral_checks")
        async with factory() as db:
            assert not (await tracking(db, actor("e")))["items"][0]["confirmed_at"]
        await send("confirm", "admin")
        return
    await qualify(factory, a["t"], a["w"], op)
    if case == "terminated":
        assert await run("SELECT state FROM referral_rewards") == "cancelled"
        return
    await send("approved")
    if case == "separation":
        await run(
            "INSERT INTO referral_grants(tenant_id,user_id,capability,granted_by) VALUES(:t,:hr,'finance',:admin)"
        )
        with pytest.raises(HTTPException):
            await send("paid", "hr", reference="TEST-001")
        assert not await run("SELECT count(*) FROM referral_payments")
        return
    if case == "revoked":
        await run("UPDATE referral_grants SET revoked_by=:admin WHERE user_id=:f")
        with pytest.raises(HTTPException):
            await send("paid", "f", reference="TEST-001")
        return
    result = await asyncio.gather(
        send("paid", "f", reference="TEST-002"), send("cancelled", reason="ended"), return_exceptions=True
    )
    assert sum(isinstance(x, dict) for x in result) == 1
    assert await run("SELECT count(*) FROM referral_payments") == int(
        await run("SELECT state='paid' FROM referral_rewards")
    )


async def test_manager_feed(linked):  # noqa:F811
    from datetime import date
    from app.routers.referrals import management

    factory, a, run, _ = linked
    actor, send = await hire(linked)
    async with factory() as db:
        data = await management(db, actor("hr"), stage="hired", reward="pending")
        assert data["stats"] == dict(total=1, hires=1, direct=0, rewarded=1)
        item = data["items"][0]
        assert item["progress"][-1]["state"] == "hired"
        assert item["financial"][0]["state"] == "pending"
        assert item["amount"] == "1234.5678"
        assert not (await management(db, actor("other")))["items"]
        assert not await leaderboard(db, actor("hr"), end=date(2000, 1, 1))
        assert (await leaderboard(db, actor("hr")))[0]["employee"] == item["employee"]
        for role in ("e", "f"):
            with pytest.raises(HTTPException):
                await management(db, actor(role))
    await run(
        """INSERT INTO referral_requests(tenant_id,actor,job_id,kind,state,created_at)
             SELECT :t,:e,:j,'direct','expired',now()-n*interval '1 minute' FROM generate_series(1,10000) n"""
    )
    times = []
    async with factory() as db:
        for offset in range(0, 10000, 1000):
            start = perf_counter()
            result = await management(db, actor("hr"), search=item["employee"], job=a["j"], offset=offset, sort="first")
            times.append((perf_counter() - start) * 1000)
            assert result["stats"]["total"] == 10001 and len(result["items"]) == 50
        assert not (await management(db, actor("hr"), offset=10001))["items"]
    print("management 10k ms", sorted(round(x, 1) for x in times))


async def test_report_volume(foundation):  # noqa:F811
    """Exercise real read queries on synthetic snapshots, isolated from the write constraints."""
    from datetime import date
    from sqlalchemy.ext.asyncio import AsyncSession

    factory, a, _ = foundation
    manager = User(id=a["hr"], role="HR_Manager", tenant_id=a["t"])
    async with factory.kw["bind"].connect() as connection, connection.begin():
        async with AsyncSession(bind=connection, join_transaction_mode="create_savepoint") as db:
            for statement in (
                """CREATE TEMP TABLE referrals ON COMMIT DROP AS
                SELECT gen_random_uuid() id, CAST(:t AS uuid) tenant_id, md5((i%100)::text)::uuid employee_id,
                'hired'::text state, '2026-03-01 23:59:59+00'::timestamptz created_at, gen_random_uuid() application_id
                FROM generate_series(1,10000) i""",
                """CREATE TEMP TABLE referral_decisions ON COMMIT DROP AS
                SELECT tenant_id,id referral_id,'verified'::text reason FROM referrals""",
                """CREATE TEMP TABLE referral_rewards ON COMMIT DROP AS
                SELECT gen_random_uuid() id,tenant_id,id referral_id,employee_id,'pending'::text state,
                'EUR'::text currency,0.0123::numeric amount,created_at hired_at,created_at due_at,
                NULL::uuid approved_by FROM referrals""",
                """CREATE TEMP TABLE users ON COMMIT DROP AS
                SELECT DISTINCT employee_id id,tenant_id,'Employee'::text role,true is_active,
                NULL::timestamptz anonymized_at,'sample@example.org'::text email FROM referrals
                UNION ALL SELECT CAST(:hr AS uuid),CAST(:t AS uuid),'HR_Manager',true,NULL,'hr@example.org'""",
                "CREATE UNIQUE INDEX ON referrals(tenant_id,id)",
                "CREATE UNIQUE INDEX ON users(tenant_id,id)",
                "CREATE INDEX ON referral_rewards(tenant_id,due_at DESC,id)",
                "ANALYZE pg_temp.referrals",
                "ANALYZE pg_temp.users",
                "ANALYZE pg_temp.referral_rewards",
                "ANALYZE pg_temp.referral_decisions",
            ):
                await db.execute(text(statement), a)
            day = date(2026, 3, 1)
            assert not await leaderboard(db, manager, start=date(2026, 3, 2))
            timings = []
            for _ in range(6):
                before = perf_counter()
                board = await leaderboard(db, manager, start=day, end=day)
                middle = perf_counter()
                page = await rewards(db, manager, 0, "pending")
                timings.append((round((middle - before) * 1000, 1), round((perf_counter() - middle) * 1000, 1)))
                assert len(board) == 100 and all(
                    r["position"] == 1 and r["hires"] == 100 and r["volume"] == 10000 for r in board
                )
                assert isinstance(page["items"], list)
                assert page["more"] and len(page["items"]) == 50
                assert page["totals"] == [dict(currency="EUR", state="pending", total="123.0000", count=10000)]
            print("board_rewards_10k_ms", timings)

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
    await send("reconciled", "f", reason="checked")
    async with factory() as db:
        data = await rewards(db, actor("f"), 0, None)
        items = data["items"]
        assert isinstance(items, list) and len(items) == 1
        assert items[0]["reference"] == "REF-231"
        assert items[0]["application_id"] is None
        assert data["totals"] == [dict(currency="USD", state="paid", total=str(a["amount"]), count=1)]
        assert "REF-231" not in str(await rewards(db, actor("e"), 0, None))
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
    factory, a, run, _ = linked
    actor, send = await hire(linked, case == "early")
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

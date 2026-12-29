import asyncio
import socket
from redis import Redis
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from fastapi import HTTPException
from app.models import Application
from app.core.application_transition import record_transition
from app.core.tenancy import TenantContext, use_tenant_context
from app.tasks import referrals as task
from tests.integration.test_referral_attribution import accepted, apply
from tests.integration.test_referral_foundation import foundation, sessions  # noqa:F401

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def linked(foundation):  # noqa:F811
    factory, a, run = foundation
    await run("UPDATE applications SET created_at=now()-interval '91 days'")
    await accepted(factory, a)
    async with factory.begin() as db:
        assert await apply(factory, a, db) == "verified"
    a["app"] = await run("SELECT application_id FROM referrals")

    async def move(target, abort=False):
        async with factory.begin() as db:
            app = await db.scalar(select(Application).where(Application.id == a["app"]).with_for_update())
            assert app
            await record_transition(db, app, a["hr"], target)
            if abort:
                raise RuntimeError("abort")

    return factory, a, run, move


async def test_order(linked):
    factory, a, run, move = linked
    with pytest.raises(RuntimeError):
        await move("Applied", True)
    for table in ["referral_milestones", "referral_outbox", "status_history"]:
        assert not await run(f"SELECT count(*) FROM {table}")
    assert await run("SELECT state FROM referrals") == "attributed"
    with pytest.raises(IntegrityError):
        await run("UPDATE applications SET current_status='Hired' WHERE id=:app")
    results = await asyncio.gather(move("Applied"), move("Applied"), return_exceptions=True)
    assert results.count(None) == 1 and sum(isinstance(r, HTTPException) for r in results) == 1
    for target in ["Screening", "Technical Interview", "HR Interview", "Offer", "Accepted", "Hired"]:
        await move(target)
    assert await run("SELECT state FROM referrals") == "hired"
    for role, expected in [("admin", 1), ("hr", 1), ("e", 0), ("f", 0), ("other", 0)]:
        tenant = a["outside"] if role == "other" else a["t"]
        with use_tenant_context(TenantContext("tenant", tenant, a[role])):
            assert await run("SELECT count(*) FROM verified_referral_sources") == expected
    assert await run("SELECT count(*) FROM referral_outbox") == 8
    assert (
        await run(
            """SELECT count(*) FROM referral_milestones m JOIN status_history h ON h.id=m.history_id
       WHERE h.old_status='Accepted' AND h.new_status='Hired' AND m.stage='hired' AND h.application_id=:app"""
        )
        == 1
    )
    assert await run("SELECT count(*) FROM referral_rewards WHERE state='pending'") == 1
    async with factory.begin() as db:
        ids = (
            await db.scalars(
                text(
                    """SELECT o.id FROM referral_outbox o JOIN referral_milestones m
          ON m.event_id=o.event_id WHERE channel='in_app' ORDER BY seq"""
                )
            )
        ).all()

    async def deliver(i):
        await task.progress(factory, a["t"], a["e"], i)

    await deliver(ids[-1])
    assert not await run("SELECT count(*) FROM notifications")
    for i in ids:
        await asyncio.gather(deliver(i), deliver(i))
    assert await run("SELECT count(*) FROM notifications WHERE user_id=:e AND category='referral'") == 4


async def test_failure(linked, monkeypatch):
    factory, a, run, move = linked
    with use_tenant_context(TenantContext("tenant", a["t"], a["hr"])):
        await move("Rejected")

    with socket.socket() as blocked:
        blocked.bind(("127.0.0.1", 0))
        unavailable = Redis(host="127.0.0.1", port=blocked.getsockname()[1], socket_connect_timeout=0.2)
        monkeypatch.setattr("app.core.queue._redis_sync_client", unavailable)
        monkeypatch.setattr("app.core.queue._task_queues", {})
        assert await task.dispatch_progress(factory) == 2
    assert await run("SELECT count(*) FROM referral_outbox WHERE completed_at IS NULL AND due_at>now()") == 2
    i = await run("SELECT id FROM referral_outbox WHERE channel='email'")
    sent = []

    def mock(**kw):
        sent.append(kw)
        if len(sent) == 1:
            raise ConnectionRefusedError()
        raise TimeoutError()

    monkeypatch.setattr(task, "send_email", mock)
    await task.progress(factory, a["outside"], a["e"], i)
    await task.progress(factory, a["t"], a["hr"], i)
    assert not sent
    await task.progress(factory, a["t"], a["e"], i)
    assert await run("SELECT outcome FROM referral_outbox WHERE id=:i", i=i) == "queued"
    await task.progress(factory, a["t"], a["e"], i)
    assert len(sent) == 1
    await run("UPDATE referral_outbox SET due_at=now(),retry_after=now()")
    await asyncio.gather(*(task.progress(factory, a["t"], a["e"], i) for _ in range(5)))
    assert len(sent) == 2
    assert await run("SELECT outcome FROM referral_outbox WHERE id=:i", i=i) == "uncertain"
    assert (
        sent[0]["text_body"]
        == f"معرفی با شناسهٔ {str(await run('SELECT id FROM referrals'))[:8]} به مرحلهٔ «پایان فرایند» رسید."
    )
    await run("UPDATE users SET data_consent_at=NULL WHERE id=:person")
    await task.progress(factory, a["t"], a["e"], await run("SELECT id FROM referral_outbox WHERE channel='in_app'"))
    assert not await run("SELECT count(*) FROM notifications")


async def test_crash(linked, monkeypatch):
    factory, a, run, move = linked
    await move("Applied")
    with pytest.raises(IntegrityError):
        await run("UPDATE status_history SET changed_at=now() WHERE application_id=:app")
    await run(
        """UPDATE referral_outbox SET outcome='sending',due_at=now()-interval '10 minutes'
      WHERE channel='email'"""
    )
    await run("UPDATE referral_outbox SET due_at=now()+interval '10 minutes' WHERE channel='in_app'")
    assert await task.dispatch_progress(factory) == 0
    assert await run("SELECT outcome FROM referral_outbox WHERE channel='email'") == "uncertain"
    await task.progress(factory, a["t"], a["e"], await run("SELECT id FROM referral_outbox WHERE channel='in_app'"))
    assert await run("SELECT count(*) FROM notifications") == 1

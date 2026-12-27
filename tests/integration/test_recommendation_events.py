"""تراکنش‌های مستقل، بازپخش صف واقعی و بار محدود محلی."""

import asyncio
import os
import subprocess
import sys
from time import perf_counter
from uuid import uuid4

import pytest
from fastapi import HTTPException
from redis import Redis
from rq import Queue
from sqlalchemy import select, text

from app.core import queue
from app.core.application_transition import record_transition
from app.core.config import settings
from app.core.state_machine import ApplicationStatus
from app.core.tenancy import TenantContext, use_tenant_context
from app.models import Application, Job, User
from app.routers import applications
from app.schemas.applications import ApplicationStatusUpdateRequest
from app.tasks.recommendations import CLAIM, deliver, dispatch_recommendations
from tests.integration.test_mention_delivery import crm_sessions, setup  # noqa: F401


@pytest.fixture
async def event_case(setup, monkeypatch):  # noqa: F811
    factory, actor, app, recipient = setup

    async def no_email(**kwargs):
        pass

    monkeypatch.setattr(applications, "trigger_status_change_email", no_email)
    async with factory.begin() as db:
        await db.execute(text("update applications set current_status='HR Interview' where id=:id"), {"id": app.id})
        db.add(User(email="interviewer@unit.test", role="Interviewer", tenant_id=actor.tenant, password_hash="!"))
        db.add(
            User(
                email="inactive@unit.test",
                role="HR_Manager",
                tenant_id=actor.tenant,
                is_active=False,
                password_hash="!",
            )
        )
    return factory, actor, app, recipient


async def reject(factory, actor, app_id, barrier=None):
    payload = ApplicationStatusUpdateRequest(
        current_status=ApplicationStatus.HR_INTERVIEW, new_status=ApplicationStatus.REJECTED
    )
    with use_tenant_context(TenantContext("tenant", actor.tenant, actor.user)):
        async with factory() as db:
            if barrier:
                await barrier.wait()
            try:
                await applications.update_application_status(app_id, payload, db, User(id=actor.user))
                return 200
            except HTTPException as error:
                return error.status_code


async def test_rollback_concurrent_reject_and_rls(event_case):
    factory, actor, app, recipient = event_case
    with use_tenant_context(TenantContext("tenant", actor.tenant, actor.user)):
        async with factory() as db:
            row = (await db.scalars(select(Application).where(Application.id == app.id).with_for_update())).one()
            await record_transition(db, row, actor.user, "Rejected")
            assert await db.scalar(text("select count(*) from talent_recommendations")) == 1
            await db.rollback()
    async with factory() as db:
        for table in ("status_history", "talent_recommendations", "recommendation_outbox", "audit"):
            assert await db.scalar(text(f"select count(*) from {table}")) == 0
        assert await db.scalar(text("select current_status from applications")) == "HR Interview"
    barrier = asyncio.Barrier(2)
    result = await asyncio.wait_for(asyncio.gather(*(reject(factory, actor, app.id, barrier) for _ in range(2))), 15)
    assert sorted(result) == [200, 400]
    async with factory() as db:
        assert await db.scalar(text("select count(*) from status_history")) == 1
        assert await db.scalar(text("select count(*) from talent_recommendations")) == 1
        assert set(await db.scalars(text("select user_id from recommendation_outbox"))) == {actor.user, recipient}
        assert await db.scalar(text("select count(*) from audit where action='crm.talent_recommendations.INSERT'")) == 1
    with use_tenant_context(TenantContext("tenant", uuid4(), recipient)):
        async with factory.begin() as db:
            for table in ("talent_recommendations", "recommendation_outbox", "talent_thresholds"):
                assert await db.scalar(text(f"select count(*) from {table}")) == 0
            assert (await db.execute(text("update talent_recommendations set status='dismissed'"))).rowcount == 0


async def test_batched_rejection_load(event_case):
    factory, actor, app, _ = event_case
    async with factory.begin() as db:
        jobs = [Job(title=f"J{i}", tenant_id=actor.tenant, created_by=actor.user) for i in range(99)]
        db.add_all(jobs)
        await db.flush()
        rows = [
            Application(
                job_id=j.id, candidate_id=app.candidate_id, tenant_id=actor.tenant, current_status="HR Interview"
            )
            for j in jobs
        ]
        db.add_all(rows)
    ids = [app.id] + [a.id for a in rows]
    started = perf_counter()
    results = await asyncio.gather(*(reject(factory, actor, key) for key in ids))
    elapsed = perf_counter() - started
    assert results == [200] * 100
    async with factory() as db:
        assert await db.scalar(text("select count(*) from talent_recommendations")) == 100
        assert await db.scalar(text("select count(*) from recommendation_outbox")) == 200
        assert await db.scalar(text("select count(*) from talent_pool_members")) == 0
        assert await db.scalar(text("select count(*) from status_history")) == 100
        plan = await db.scalar(
            text(
                "EXPLAIN (ANALYZE,FORMAT JSON) SELECT id FROM recommendation_outbox "
                "WHERE due_at<=now() ORDER BY due_at,id LIMIT 32"
            )
        )
        assert plan[0]["Plan"]["Actual Rows"] == 32

    async def claim():
        async with factory.begin() as db:
            return (await db.execute(CLAIM)).scalars().all()

    start = perf_counter()
    batches = await asyncio.gather(*(claim() for _ in range(8)))
    claimed = [event for batch in batches for event in batch]
    assert len(set(claimed)) == len(claimed) == 200
    print(f"rejections=100 seconds={elapsed:.3f} pool=2 outbox=200 claim_seconds={perf_counter()-start:.3f}")
    print(plan[0]["Plan"]["Plans"][0]["Node Type"], plan[0]["Execution Time"])


async def test_real_queue_recovery_and_redelivery(event_case, monkeypatch):
    url = os.getenv("TEST_CRM_REDIS_URL")
    if not url:
        pytest.skip("به Redis آزمایشی مستقل نیاز است.")
    factory, actor, app, recipient = event_case
    name = "test-recommendations-" + uuid4().hex
    redis = Redis.from_url(url)
    live = Queue(name, connection=redis)
    offline = Queue(name, connection=Redis(host="127.0.0.1", port=1, socket_connect_timeout=1))
    monkeypatch.setattr(queue, "_task_queues", {queue.QUEUE_NOTIFICATIONS: offline})
    assert await reject(factory, actor, app.id) == 200
    assert await dispatch_recommendations(factory) == 2 and len(live) == 0
    async with factory.begin() as db:
        event = await db.scalar(text("select id from recommendation_outbox where user_id=:r"), {"r": recipient})
        assert await db.scalar(text("select count(*) from recommendation_outbox where due_at>now()")) == 2
        await db.execute(text("update recommendation_outbox set due_at=now()"))
    await deliver(uuid4(), recipient, event)
    await deliver(actor.tenant, actor.user, event)
    monkeypatch.setitem(queue._task_queues, queue.QUEUE_NOTIFICATIONS, live)
    assert sum(await asyncio.gather(dispatch_recommendations(factory), dispatch_recommendations(factory))) == 2
    assert len(live) == 2

    def work():
        cmd = """from redis import Redis
from app.worker import WindowsCompatibleWorker
import os,sys
worker=WindowsCompatibleWorker([sys.argv[1]],connection=Redis.from_url(os.environ['TEST_CRM_REDIS_URL']))
worker.work(burst=True)
worker.refresh()
print(worker.successful_job_count,worker.failed_job_count)
"""
        result = subprocess.run(
            [sys.executable, "-c", cmd, name],
            capture_output=True,
            timeout=60,
            check=True,
            env={**os.environ, "DATABASE_URL": settings.DATABASE_URL},
        )
        return result.stdout.decode().strip().splitlines()[-1]

    async with factory.begin() as db:
        await db.execute(text("alter table notifications add constraint transient_failure check(false) not valid"))
    assert work() == "0 2"
    async with factory.begin() as db:
        assert await db.scalar(text("select count(*) from notifications")) == 0
        assert await db.scalar(text("select count(*) from recommendation_outbox")) == 2
        await db.execute(text("alter table notifications drop constraint transient_failure"))
        await db.execute(text("update recommendation_outbox set due_at=now()"))
    assert await dispatch_recommendations(factory) == 2
    # دو نسخهٔ یک پیام پیش از تحویل، شبیه پایان مهلت در زمان توقف کارگر
    async with factory.begin() as db:
        await db.execute(text("update recommendation_outbox set due_at=now()"))
    assert await dispatch_recommendations(factory) == 2
    assert work() == "4 0"
    await deliver(actor.tenant, recipient, event)
    async with factory() as db:
        notices = (await db.execute(text("select user_id,recommendation_id from notifications"))).all()
        assert len(notices) == 2 and {r.user_id for r in notices} == {actor.user, recipient}
        assert len({r.recommendation_id for r in notices}) == 1
        assert await db.scalar(text("select count(*) from recommendation_outbox")) == 0
    for tenant, expected in [(actor.tenant, 1), (uuid4(), 0)]:
        with use_tenant_context(TenantContext("tenant", tenant, recipient)):
            async with factory() as db:
                assert await db.scalar(text("select count(*) from notifications")) == expected
    redis.close()

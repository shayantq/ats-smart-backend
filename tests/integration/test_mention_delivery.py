"""تراکنش واقعی و دو نشست مستقل؛ صف آزمایش به‌صورت مجزا نام‌گذاری می‌شود."""

import asyncio
import os
import subprocess
import sys
from uuid import uuid4

import pytest
from fastapi import HTTPException
from redis import Redis
from rq import Queue
from sqlalchemy import text

from app.core import queue
from app.core.candidate_crm import create_note, edit_note, note_row
from app.core.config import settings
from app.core.talent_pools import Actor
from app.core.tenancy import TenantContext, use_tenant_context
from app.models import Application, Candidate, Company, Job, User
from app.schemas.candidate_crm import NoteCreate, NotePatch
from app.tasks.mentions import deliver, dispatch_once
from tests.integration.test_talent_concurrency import sessions as crm_sessions  # noqa: F401


@pytest.fixture
async def setup(crm_sessions, monkeypatch):  # noqa: F811
    factory = crm_sessions
    monkeypatch.setattr(settings, "DATABASE_URL", factory.kw["bind"].url.render_as_string(hide_password=False))
    async with factory.begin() as db:
        owner = User(email="owner@test", role="Admin", password_hash="!")
        colleague = User(email="hr@test", role="HR_Manager", password_hash="!")
        person = User(email="person@test", role="Candidate", password_hash="!")
        db.add_all([owner, person, colleague])
        await db.flush()
        company = Company(name="A", owner_id=owner.id)
        db.add(company)
        await db.flush()
        owner.tenant_id = colleague.tenant_id = company.id
        job = Job(tenant_id=company.id, title="J", created_by=owner.id)
        candidate = Candidate(user_id=person.id, first_name="A", last_name="B")
        db.add_all([candidate, job])
        await db.flush()
        app = Application(tenant_id=company.id, candidate_id=candidate.id, job_id=job.id, current_status="Rejected")
        db.add(app)
    return factory, Actor(company.id, owner.id), app, colleague.id


async def seed(setup):
    factory, actor, app, recipient = setup
    data = NoteCreate(content="متن محرمانه", application_id=app.id, is_private=False, mentions=[recipient])
    with use_tenant_context(TenantContext("tenant", actor.tenant, actor.user)):
        async with factory.begin() as db:
            note = await create_note(db, actor, app.candidate_id, data)
    async with factory() as db:
        event = await db.scalar(text("select mention_id from mention_outbox"))
        assert event
    return note, event


async def test_concurrent_edits_and_revocation(setup):
    factory, actor, app, recipient = setup
    note, event = await seed(setup)
    gate = asyncio.Barrier(2)

    async def patch(value):
        with use_tenant_context(TenantContext("tenant", actor.tenant, actor.user)):
            async with factory.begin() as db:
                await gate.wait()
                row = await note_row(db, actor, app.candidate_id, note.id, edit=True)
                return await edit_note(db, actor, row, NotePatch(content=value, expected_updated_at=note.updated_at))

    results = await asyncio.wait_for(asyncio.gather(patch("A"), patch("B"), return_exceptions=True), 15)
    assert sum(isinstance(x, HTTPException) and x.status_code == 409 for x in results) == 1
    assert sum(not isinstance(x, BaseException) for x in results) == 1
    await deliver(uuid4(), recipient, event)
    await deliver(actor.tenant, actor.user, event)
    async with factory.begin() as db:
        assert await db.scalar(text("select count(*) from mention_outbox")) == 1
        await db.execute(text("update users set is_active=false where id=:u"), {"u": recipient})
    await deliver(actor.tenant, recipient, event)
    async with factory() as db:
        assert await db.scalar(text("select count(*) from notifications")) == 0
        assert await db.scalar(text("select count(*) from mention_outbox")) == 0


async def test_real_redis_delivery_and_recovery(setup, monkeypatch):
    redis_url = os.getenv("TEST_CRM_REDIS_URL")
    if not redis_url:
        pytest.skip("برای این آزمون، Redis محلی مستقل لازم است.")
    factory, actor, app, recipient = setup
    name = "test-mentions-" + uuid4().hex
    broker = Redis.from_url(redis_url)
    live = Queue(name, connection=broker)
    broken = Queue(name, connection=Redis(host="127.0.0.1", port=1, socket_connect_timeout=1))
    monkeypatch.setattr(queue, "_task_queues", {queue.QUEUE_NOTIFICATIONS: broken})
    with use_tenant_context(TenantContext("tenant", actor.tenant, actor.user)):
        async with factory() as db:
            await create_note(
                db,
                actor,
                app.candidate_id,
                NoteCreate(content="بازگشت", application_id=app.id, is_private=False, mentions=[recipient]),
            )
            await db.rollback()
    assert await dispatch_once(factory) == 0
    note, event = await seed(setup)
    assert await dispatch_once(factory) == 1
    assert len(live) == 0

    async def expire_lease():
        async with factory.begin() as db:
            assert await db.scalar(text("select count(*) from mention_outbox")) == 1
            await db.execute(text("update mention_outbox set due_at=now()"))

    def run_worker():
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
            timeout=45,
            env={**os.environ, "DATABASE_URL": settings.DATABASE_URL},
            check=True,
        )
        counters = result.stdout.decode().strip().splitlines()[-1]
        if counters == "0 1":
            assert b"transient_failure" in result.stderr + result.stdout
        return counters

    await expire_lease()
    monkeypatch.setitem(queue._task_queues, queue.QUEUE_NOTIFICATIONS, live)
    assert sum(await asyncio.gather(dispatch_once(factory), dispatch_once(factory))) == 1
    assert len(live) == 1
    async with factory.begin() as db:
        await db.execute(text("alter table notifications add constraint transient_failure check(false) not valid"))
    assert run_worker() == "0 1"
    async with factory.begin() as db:
        await db.execute(text("alter table notifications drop constraint transient_failure"))
        assert await db.scalar(text("select count(*) from notifications")) == 0
    await expire_lease()
    assert await dispatch_once(factory) == 1
    assert run_worker() == "1 0"
    await deliver(actor.tenant, recipient, event)
    async with factory() as db:
        assert await db.scalar(text("select count(*) from mention_outbox")) == 0
        row = (await db.execute(text("select user_id,title,content from notifications"))).one()
        assert row.user_id == recipient and note.content not in row.content + row.title
    for user, expected in [(actor.user, 0), (recipient, 1)]:
        with use_tenant_context(TenantContext("tenant", actor.tenant, user)):
            async with factory.begin() as db:
                assert await db.scalar(text("select count(*) from notifications")) == expected
                if expected:
                    await db.execute(text("update notifications set is_read=true"))
    with use_tenant_context(TenantContext("tenant", actor.tenant, actor.user)):
        async with factory.begin() as db:
            row = await note_row(db, actor, app.candidate_id, note.id, edit=True)
            await edit_note(db, actor, row, NotePatch(is_private=True))
    async with factory() as db:
        assert await db.scalar(text("select count(*) from notifications")) == 0
    broker.close()

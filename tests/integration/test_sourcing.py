import asyncio
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from redis import Redis
from rq import Queue
from sqlalchemy import text

from app.core import queue, sourcing, crypto
from app.core.config import settings
from app.core.tenancy import TenantContext, use_tenant_context
from app.models import TalentPool
from app.tasks import linkedin_import as worker
from tests.integration.conftest import auth_headers
from tests.integration.test_mention_delivery import setup, crm_sessions  # noqa:F401
from tests.integration.test_talent_pools import create
from tests.unit.test_linkedin_parser import document

BASE = "/api/v1/sourcing/import/linkedin/"


@pytest.fixture
async def team(client, make_user, make_tenant, db_session):
    user = await make_user("HR_Manager")
    h = auth_headers(user)
    other = auth_headers(await make_user("Interviewer"))
    _, outside = await make_tenant()
    peer = auth_headers(outside)
    path = await create(client, h, "استخر توسعه")
    pool = path.split("/")[-2]
    data = {"pool_id": pool, "profile": {"full_name": "سارا رضایی", "email": "example@example.org", "skills": ["SQL"]}}

    @asynccontextmanager
    async def begin():
        await db_session.commit()
        async with db_session.begin():
            yield db_session

    async def run(job):
        await worker.process(SimpleNamespace(begin=begin), tid, uid, UUID(job))

    uid, tid = user.id, user.tenant_id
    return SimpleNamespace(h=h, other=other, peer=peer, data=data, path=path, run=run, uid=uid, tid=tid)


async def test_ingest(team, client, db_session):
    async def send():
        return await client.post(BASE, headers=team.h, json=team.data)

    submitted = await send()
    assert submitted.status_code == 202, submitted.text
    job = submitted.json()["job_id"]
    location = submitted.headers["location"]
    assert (await send()).json()["job_id"] == job
    raw = await db_session.scalar(text("select payload from sourcing_imports"))
    assert crypto.is_encrypted(raw) and "example.org" not in raw
    await team.run(job)
    await team.run(job)
    status = await client.get(location, headers=team.h)
    assert status.json()["state"] == "completed" and status.json()["consent_state"] == "pending"
    assert status.json()["source"] == "linkedin" and "example.org" not in status.text
    drawer = team.path + "crm/" + status.json()["sourced_candidate_id"] + "/"
    preview = await client.get(drawer, headers=team.h)
    assert preview.status_code == 200 and preview.json()["external"] and not preview.json()["visible"]
    assert "example.org" not in preview.text and "profile" not in preview.json()
    assert (await client.get(drawer + "notes/", headers=team.h)).status_code == 404
    assert (await send()).json()["job_id"] == job
    items = (await client.get(team.path + "sourced/", headers=team.h)).json()["items"]
    assert len(items) == 1 and items[0]["job_id"] == job
    assert (await client.get(team.path + "members/", headers=team.h)).json()["items"] == []
    assert await db_session.scalar(text("select payload is null from sourcing_imports"))
    encrypted = await db_session.scalar(text("select profile from sourced_candidates"))
    assert "example.org" not in encrypted
    profile = json.loads(crypto.decrypt_text(encrypted) or "")
    assert profile["name"] == "سارا رضایی" and profile["provenance"]["email"] == "json.email"
    for table in ("applications", "resumes", "candidates", "talent_pool_members", "pool_consent_events"):
        assert not await db_session.scalar(text(f"SELECT count(*) FROM {table}"))
    assert await db_session.scalar(text("select count(*) from audit where action='linkedin.import.completed'")) == 1
    assert (await client.delete(location, headers=team.h)).status_code == 204
    assert not await db_session.scalar(text("select count(*) from sourced_candidates"))
    assert (await client.get(location, headers=team.h)).json()["state"] == "erased"


async def test_denial(team, client, db_session):
    assert (await client.post(BASE, json=team.data)).status_code == 401
    assert (await client.post(BASE, headers=team.other, json=team.data)).status_code == 403
    assert (await client.post(BASE, headers=team.peer, json=team.data)).status_code == 404
    response = await client.post(BASE, headers=team.h, json=team.data)
    url = response.headers["location"]
    for method in (client.get, client.delete):
        assert (await method(url, headers=team.peer)).status_code == 404
    await db_session.execute(text("update users set role='Interviewer' where id=:u"), {"u": team.uid})
    await team.run(response.json()["job_id"])
    assert await db_session.scalar(text("select error_code from sourcing_imports")) == "unavailable"


async def test_upload_and_validation(team, client, db_session):
    async def upload(body, mime="application/pdf"):
        return await client.post(
            BASE,
            headers=team.h,
            data={"pool_id": team.data["pool_id"]},
            files={"file": ("../../private.pdf", body, mime)},
        )

    assert (await upload(b"broken")).status_code == 422
    assert (await upload(b"broken", "image/jpeg")).status_code == 415
    assert (await upload(b"x" * (5 * 1024**2 + 1))).status_code == 413
    for extra in ({"consent_state": "granted"}, {"user_id": "x"}, {"email": "private-error"}):
        result = await client.post(BASE, headers=team.h, json={**team.data, "profile": extra})
        assert result.status_code == 422 and "private-error" not in result.text
    for content, state in [(b"%PDF-1.6\nbroken\n%%EOF", "failed"), (document(), "completed")]:
        result = await upload(content)
        assert result.status_code == 202, result.text
        await team.run(result.json()["job_id"])
        assert (await client.get(result.headers["location"], headers=team.h)).json()["state"] == state
    assert not await db_session.scalar(text("select count(*) from sourcing_imports where payload is not null"))


async def test_retry_and_cleanup(team, client, db_session, monkeypatch):
    result = await client.post(BASE, headers=team.h, json=team.data)
    job = result.json()["job_id"]

    def broken(*args):
        raise RuntimeError("private-error")

    with monkeypatch.context() as m:
        m.setattr(worker, "parse", broken)
        await team.run(job)
    status = await client.get(result.headers["location"], headers=team.h)
    assert status.json()["state"] == "retrying" and "private-error" not in status.text
    await team.run(job)
    assert await db_session.scalar(text("select attempts from sourcing_imports")) == 1
    await db_session.execute(text("update sourcing_imports set due_at=now()"))
    await db_session.execute(worker.CLAIM)
    await team.run(job)
    assert await db_session.scalar(text("select count(*) from sourced_candidates")) == 1
    await db_session.execute(
        text(
            """update sourcing_imports set created_at=now()-interval '2 days',
        expires_at=now()-interval '1 day'"""
        )
    )
    await db_session.execute(worker.CLEAN)
    assert not await db_session.scalar(text("select count(*) from sourced_candidates"))
    assert await db_session.scalar(text("select state from sourcing_imports")) == "erased"


async def test_retry_exhausted_and_resubmit(team, client, db_session, monkeypatch):
    def broken(*args):
        raise RuntimeError()

    monkeypatch.setattr(worker, "parse", broken)
    job = (await client.post(BASE, headers=team.h, json=team.data)).json()["job_id"]
    for _ in range(3):
        await db_session.execute(text("update sourcing_imports set due_at=now()"))
        await db_session.execute(worker.CLAIM)
        await team.run(job)
    assert await db_session.scalar(text("select state='failed' and payload is null from sourcing_imports"))
    assert (await client.post(BASE, headers=team.h, json=team.data)).json()["job_id"] != job


async def test_cancel_before_delivery(team, client, db_session):
    result = await client.post(BASE, headers=team.h, json=team.data)
    assert (await client.delete(result.headers["location"], headers=team.h)).status_code == 204
    await team.run(result.json()["job_id"])
    assert await db_session.scalar(text("select state='erased' and payload is null from sourcing_imports"))
    assert not await db_session.scalar(text("select count(*) from sourced_candidates"))


async def test_concurrent_queue_and_recovery(setup, monkeypatch):  # noqa:F811
    url = os.getenv("TEST_CRM_REDIS_URL")
    if not url:
        pytest.skip("ردیس آزمایشی در دسترس نیست")
    factory, actor, _, _ = setup
    pool = uuid4()
    async with factory.begin() as db:
        db.add(TalentPool(id=pool, tenant_id=actor.tenant, name="تست", created_by=actor.user))
    pdf = document()

    async def send():
        with use_tenant_context(TenantContext("tenant", actor.tenant, actor.user)):
            async with factory() as db:
                return await sourcing.submit(db, actor, pool, "pdf", pdf)

    first, second = await asyncio.gather(send(), send())
    assert first["job_id"] == second["job_id"]
    name = "test-import-" + uuid4().hex
    live = Queue(name, connection=Redis.from_url(url))
    broken = Queue(name, connection=Redis(host="127.0.0.1", port=1, socket_connect_timeout=1))
    monkeypatch.setattr(queue, "_task_queues", {queue.QUEUE_RESUMES: broken})
    assert await worker.dispatch_imports(factory) == 1
    assert not len(live)
    async with factory.begin() as db:
        await db.execute(text("update sourcing_imports set due_at=now()"))
    monkeypatch.setattr(queue, "_task_queues", {queue.QUEUE_RESUMES: live})
    assert await worker.dispatch_imports(factory) == 1
    assert len(live) == 1 and len(live.jobs[0].args) == 3
    async with factory.begin() as db:
        await db.execute(text("update sourcing_imports set state='processing',attempts=1,due_at=now()"))
    assert await worker.dispatch_imports(factory) == 1
    assert len(live) == 2
    code = """from redis import Redis
from app.worker import WindowsCompatibleWorker
import os,sys
worker=WindowsCompatibleWorker([sys.argv[1]],connection=Redis.from_url(os.environ['TEST_CRM_REDIS_URL']))
worker.work(burst=True)
worker.refresh()
print(worker.successful_job_count,worker.failed_job_count)
"""
    result = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", code, name],
        capture_output=True,
        timeout=90,
        env={**os.environ, "DATABASE_URL": settings.DATABASE_URL},
        check=True,
    )
    assert result.stdout.decode().strip().splitlines()[-1] == "2 0"
    async with factory.begin() as db:
        assert await db.scalar(text("select count(*) from sourced_candidates")) == 1
        assert await db.scalar(text("select attempts from sourcing_imports")) == 2
        assert await db.scalar(text("select method from recruitment_origins")) == "pdf"
        assert await db.scalar(text("select source_metadata->>'method' from sourced_candidates")) == "pdf"
        profile = await db.scalar(text("select profile from sourced_candidates"))
        assert json.loads(crypto.decrypt_text(profile) or "")["name"] == "Jane Smith"
    async with factory() as db:
        assert await crypto._rotate_private(db, 1, "sourced_candidates", "profile") == 1
        updated = await db.scalar(text("select profile from sourced_candidates"))
        assert profile != updated and crypto.decrypt_text(profile) == crypto.decrypt_text(updated)
    for tid, count in ((actor.tenant, 1), (uuid4(), 0)):
        with use_tenant_context(TenantContext("tenant", tid, actor.user)):
            async with factory.begin() as db:
                for table, column in (("sourcing_imports", "payload"), ("sourced_candidates", "profile")):
                    assert await db.scalar(text(f"SELECT count(id) FROM {table}")) == count
                    assert not await db.scalar(
                        text(f"SELECT has_column_privilege(current_user,'{table}','{column}','SELECT')")
                    )
                    assert not await db.scalar(text(f"SELECT has_table_privilege(current_user,'{table}','UPDATE')"))

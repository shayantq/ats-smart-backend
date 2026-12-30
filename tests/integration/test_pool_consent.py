"""رضایت و پاک‌سازی با تراکنش و قفل واقعی PostgreSQL."""

import asyncio
import os
import re
import subprocess
import sys
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from redis import Redis
from rq import Queue
from sqlalchemy import text

from app.core import queue, pool_retention
from app.core.config import settings
from app.core.limiter import limiter
from app.core.security import create_access_token
from app.core.storage import LocalStorageBackend, resolve_local_media_path
from app.core.tenancy import TenantContext, use_tenant_context
from app.db.session import get_db
from app.main import app as api
from app.tasks import consent
from tests.integration.test_mention_delivery import crm_sessions, setup, seed  # noqa: F401

BASE = "/api/v1/pool-consent/"
INSERT = """INSERT INTO talent_pool_members(id,tenant_id,pool_id,candidate_id,application_id,source,added_by)
    SELECT gen_random_uuid(),tenant_id,id,:c,:a,'manual',created_by FROM talent_pools
    WHERE tenant_id=:t AND id=:p RETURNING id"""


@pytest.fixture
async def case(setup, monkeypatch):  # noqa: F811
    factory, actor, app, _ = setup
    args = dict(c=app.candidate_id, a=app.id, t=actor.tenant, p=uuid4(), u=actor.user)
    async with factory.begin() as db:
        await db.execute(text("INSERT INTO pool_retention VALUES(:t,'v1','فرصت‌های شغلی آینده',30,7,2,0,4,true)"), args)
        await db.execute(text("INSERT INTO talent_pools(id,tenant_id,name,created_by) VALUES(:p,:t,'A',:u)"), args)
        args["m"] = await db.scalar(text(INSERT), args)

    async def session():
        async with factory() as db:
            yield db

    monkeypatch.setitem(api.dependency_overrides, get_db, session)
    monkeypatch.setattr(limiter, "enabled", False)
    messages = []
    monkeypatch.setattr(consent, "send_email", lambda **kw: messages.append(kw["text_body"]))
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:

        async def post(action, token, auth=None):
            headers = {"Content-Type": "text/plain"}
            if auth:
                headers["Authorization"] = "Bearer " + auth
            return await client.post(BASE + action + "/", content=token, headers=headers)

        yield factory, args, messages, post, setup


async def sql(case, statement):
    factory, args, *_ = case
    async with factory.begin() as db:
        result = await db.execute(text(statement), args)
        if result.returns_rows:
            return result.scalar()


async def run(case):
    factory, args, *_ = case
    lease = await sql(case, "UPDATE pool_consent_work SET lease=gen_random_uuid() WHERE member_id=:m RETURNING lease")
    await consent.process(factory, args["t"], args["m"], lease)


def links(messages):
    return re.findall(r"#([\w-]{43})", messages[-1])


async def test_confirm_renew_withdraw(case):
    factory, args, messages, post, _ = case
    await run(case)
    token, exit_token = links(messages)
    assert (await post("confirm", "x" * 43)).status_code == 400
    for subject, tenant in ((args["u"], args["t"]), (uuid4(), None), (uuid4(), uuid4())):
        auth, _ = create_access_token(str(subject), tenant)
        assert (await post("confirm", token, auth)).status_code == 400
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
        assert (await client.get(BASE + "confirm/")).status_code == 405
    assert (await post("review", token)).json()["version"] == "v1"
    assert (await post("confirm", exit_token)).status_code == 400
    assert await sql(case, "SELECT consent_state FROM talent_pool_members") == "pending"
    results = await asyncio.gather(post("confirm", token), post("confirm", token))
    assert sorted(x.status_code for x in results) == [200, 400]
    assert (await post("confirm", token)).status_code == 400
    await sql(case, "UPDATE talent_pool_members SET consent_expires_at=now()+interval '2 days'")
    await run(case)
    assert await sql(case, "SELECT consent_state FROM talent_pool_members") == "expiring"
    new, leave = links(messages)
    assert (await post("confirm", new)).status_code == 200
    assert await sql(case, "SELECT count(*) FROM pool_consent_events WHERE event IN ('granted','renewed')") == 2
    assert (await post("withdraw", leave)).status_code == 200
    assert (await post("withdraw", leave)).status_code == 400
    assert await sql(case, "SELECT consent_state FROM talent_pool_members") == "withdrawn"
    with use_tenant_context(TenantContext("tenant", args["t"], args["u"])):
        assert await sql(case, "SELECT count(*) FROM talent_pool_members") == 0
    await run(case)
    assert await sql(case, "SELECT candidate_id IS NULL AND application_id IS NULL FROM talent_pool_members")
    assert await sql(case, "SELECT count(*) FROM applications WHERE candidate_id=:c") == 1
    await consent.process(factory, args["t"], args["m"], uuid4())
    assert await sql(case, "SELECT count(*) FROM pool_consent_events WHERE event='anonymized'") == 1


async def test_cleanup_protection_retry(case, monkeypatch, tmp_path):
    factory, args, messages, post, fixture = case
    await seed(fixture)
    await sql(case, "UPDATE candidate_notes SET is_private=true")
    await run(case)
    token, _ = links(messages)
    assert (await post("confirm", token)).status_code == 200
    await sql(
        case,
        """UPDATE talent_pool_members SET consent_granted_at=now()-interval '30 days',
        consent_expires_at=now()""",
    )
    with use_tenant_context(TenantContext("tenant", args["t"], args["u"])):
        assert await sql(case, "SELECT count(*) FROM candidate_notes") == 0
    await run(case)
    assert await sql(case, "SELECT consent_state FROM talent_pool_members") == "expired"
    await sql(case, "UPDATE applications SET current_status='Applied'")
    await run(case)
    assert await sql(case, "SELECT reason FROM pool_consent_work") == "application"
    await sql(case, "UPDATE applications SET current_status='Rejected'")
    await sql(case, "UPDATE pool_consent_work SET legal_hold=true")
    await run(case)
    assert await sql(case, "SELECT reason FROM pool_consent_work") == "hold"
    assert await sql(case, "SELECT count(*) FROM candidate_notes") == 1
    monkeypatch.setattr(settings, "MEDIA_ROOT", str(tmp_path))
    backend = LocalStorageBackend()
    args["url"] = await backend.save_file(
        candidate_id=args["c"], filename="a.pdf", content=b"test", content_type="application/pdf"
    )
    args["rid"] = uuid4()
    await sql(case, "INSERT INTO resumes(id,tenant_id,candidate_id,file_url) VALUES(:rid,:t,:c,:url)")
    await sql(case, "UPDATE pool_consent_work SET legal_hold=false,exclusive_resume=:rid")
    await sql(case, "UPDATE applications SET resume_id=:rid")
    await run(case)
    assert await sql(case, "SELECT reason FROM pool_consent_work") == "shared_resume"
    await sql(case, "UPDATE applications SET resume_id=NULL")
    await run(case)
    for table in ("candidate_notes", "candidate_note_mentions", "mention_outbox", "resumes"):
        assert not await sql(case, f"SELECT count(*) FROM {table}")

    def offline():
        raise OSError()

    monkeypatch.setattr(pool_retention, "get_storage_backend", offline)
    await run(case)
    assert await sql(case, "SELECT reason FROM pool_consent_work") == "storage"
    monkeypatch.setattr(pool_retention, "get_storage_backend", lambda: backend)
    await run(case)
    path = resolve_local_media_path(args["url"])
    assert path and not path.exists()
    assert await sql(case, "SELECT count(*) FROM audit WHERE action='crm.consent.anonymized'") == 1


async def test_expired_link_legacy_multiple_and_failure(case, monkeypatch):
    factory, args, messages, post, _ = case

    def fail(**kw):
        raise OSError()

    with monkeypatch.context() as patch:
        patch.setattr(consent, "send_email", fail)
        await run(case)
    assert await sql(case, "SELECT failures FROM pool_consent_work") == 1
    await run(case)
    token, leave = links(messages)
    with monkeypatch.context() as patch:
        patch.setattr(consent, "send_email", fail)
        await run(case)
    assert (await post("review", token)).status_code == 200
    await sql(case, "UPDATE pool_consent_work SET token_until=clock_timestamp()")
    assert (await post("confirm", token)).status_code == 400
    assert (await post("withdraw", leave)).status_code == 200
    args["p"] = uuid4()
    await sql(case, "INSERT INTO talent_pools(id,tenant_id,name,created_by) VALUES(:p,:t,'B',:u)")
    other = await sql(case, INSERT)
    await sql(case, "UPDATE talent_pool_members SET consent_state='legacy' WHERE id<>:m")
    await run(case)
    assert await sql(case, "SELECT reason FROM pool_consent_work WHERE member_id=:m") == "other_membership"
    args["m"] = other
    await run(case)
    assert await sql(case, "SELECT reason FROM pool_consent_work WHERE member_id=:m") == "legacy"
    assert len(messages) == 1


async def test_claim_queue_mail(case, monkeypatch):
    factory, args, *_ = case
    url = os.getenv("TEST_CRM_REDIS_URL")
    if not url or not os.getenv("TEST_CRM_SMTP_PORT"):
        pytest.skip("سرویس آزمایشی ایمیل و صف لازم است")
    name = "test-consent-" + uuid4().hex
    redis = Redis.from_url(url)
    live = Queue(name, connection=redis)
    offline = Queue(name, connection=Redis(host="127.0.0.1", port=1, socket_connect_timeout=1))
    monkeypatch.setitem(queue._task_queues, queue.QUEUE_NOTIFICATIONS, offline)
    assert await consent.dispatch_consents(factory) == 1
    assert await sql(case, "SELECT lease IS NULL AND due_at>now() FROM pool_consent_work")
    await sql(case, "UPDATE pool_consent_work SET due_at=now()")
    monkeypatch.setitem(queue._task_queues, queue.QUEUE_NOTIFICATIONS, live)
    monkeypatch.setattr(consent, "CONSENT_HIGH_WATER", 1)
    sentinel = live.enqueue(len, [])
    try:
        assert await consent.dispatch_consents(factory) == 0
        assert await sql(case, "SELECT lease IS NULL AND due_at<=now() FROM pool_consent_work")
    finally:
        sentinel.delete()
    assert live.count == 0
    assert sum(await asyncio.gather(consent.dispatch_consents(factory), consent.dispatch_consents(factory))) == 1
    lease = await sql(case, "SELECT lease FROM pool_consent_work")
    await consent.process(factory, uuid4(), args["m"], lease)
    await sql(
        case,
        """UPDATE talent_pool_members SET consent_state='granted',consent_version='v1',
        consent_granted_at=now()-interval '29 days',consent_expires_at=now()+interval '1 day'""",
    )
    script = """from redis import Redis
from app.worker import WindowsCompatibleWorker
import os,sys,tracemalloc
tracemalloc.start()
worker=WindowsCompatibleWorker([sys.argv[1]],connection=Redis.from_url(os.environ['TEST_CRM_REDIS_URL']))
worker.work(burst=True)
worker.refresh()
print(tracemalloc.get_traced_memory()[1],worker.successful_job_count,worker.failed_job_count)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, name],
        capture_output=True,
        check=True,
        timeout=75,
        env={
            **os.environ,
            "DATABASE_URL": settings.DATABASE_URL,
            "SMTP_HOST": "127.0.0.1",
            "SMTP_USERNAME": "",
            "SMTP_PASSWORD": "",
            "SMTP_USE_TLS": "false",
            "SMTP_PORT": os.environ["TEST_CRM_SMTP_PORT"],
        },
    )
    peak, ok, failed = result.stdout.decode().strip().splitlines()[-1].split()
    print("Consent peak", peak)
    assert (ok, failed) == ("1", "0")
    await consent.process(factory, args["t"], args["m"], lease)
    assert await sql(case, "SELECT count(*) FROM pool_consent_events WHERE event='email_delivered'") == 1
    assert await sql(case, "SELECT consent_state FROM talent_pool_members") == "expiring"
    redis.close()


async def test_batch_and_due_index(case):
    factory, args, *_ = case
    await sql(
        case,
        """INSERT INTO talent_pools(id,tenant_id,name,created_by)
        SELECT gen_random_uuid(),:t,concat('pool-',i),:u FROM generate_series(1,3000) i""",
    )
    await sql(case, INSERT.replace("id=:p", "id<>:p").replace("RETURNING id", ""))
    await sql(case, "ANALYZE pool_consent_work")
    plan = await sql(
        case,
        """EXPLAIN (ANALYZE,FORMAT JSON) SELECT member_id FROM pool_consent_work
        WHERE due_at<=now() ORDER BY due_at,member_id LIMIT 32 FOR UPDATE SKIP LOCKED""",
    )
    assert plan
    print("Consent peak batch_ms", plan[0]["Execution Time"])
    assert "ix_consent_due" in str(plan)

    async def claim():
        async with factory.begin() as db:
            return {r.user_id for r in await db.execute(consent.CLAIM)}

    left, right = await asyncio.gather(claim(), claim())
    assert len(left) == len(right) == 32 and not left.intersection(right)
    assert await sql(case, "SELECT count(*) FROM pool_consent_work WHERE due_at<=now()") == 2937


async def test_policy_change_held_membership_and_account_binding(case):
    factory, args, messages, post, _ = case
    await run(case)
    token, leave = links(messages)
    await sql(case, "UPDATE users SET email='replacement@example.test' WHERE role='Candidate'")
    assert (await post("confirm", token)).status_code == 400
    await sql(case, "UPDATE users SET email='person@test' WHERE role='Candidate'")
    await sql(case, "UPDATE pool_retention SET version='v2'")
    assert (await post("confirm", token)).status_code == 400
    assert (await post("withdraw", leave)).status_code == 200
    first = args["m"]
    args["p"] = uuid4()
    await sql(case, "INSERT INTO talent_pools(id,tenant_id,name,created_by) VALUES(:p,:t,'B',:u)")
    args["m"] = await sql(case, INSERT)
    await run(case)
    assert (await post("confirm", links(messages)[0])).status_code == 200
    args["m"] = first
    await run(case)
    assert await sql(case, "SELECT reason FROM pool_consent_work WHERE member_id=:m") == "other_membership"
    assert await sql(case, "SELECT consent_state FROM talent_pool_members WHERE id<>:m") == "granted"
    with use_tenant_context(TenantContext("tenant", uuid4(), args["u"])):
        assert await sql(case, "SELECT count(*) FROM talent_pool_members") == 0


async def test_grace_and_missing_policy(case):
    await sql(case, "DELETE FROM pool_retention")
    await run(case)
    assert await sql(case, "SELECT reason FROM pool_consent_work") == "missing_policy"
    assert not case[2]
    await sql(case, "INSERT INTO pool_retention VALUES(:t,'v1','هدف',30,7,2,3,4,true)")
    await run(case)
    await sql(case, "UPDATE pool_consent_work SET deadline=now()")
    await run(case)
    assert await sql(case, "SELECT erase_after>now()+interval '2 days' FROM pool_consent_work")
    assert await sql(case, "SELECT consent_state FROM talent_pool_members") == "expired"


async def test_backfill_and_evidence_guard(setup):  # noqa: F811
    factory, actor, app, _ = setup
    args = dict(c=app.candidate_id, a=app.id, t=actor.tenant, p=uuid4(), u=actor.user)

    def migrate(action, revision):
        return subprocess.run(
            [sys.executable, "-m", "alembic", action, revision],
            env={**os.environ, "DATABASE_URL": settings.DATABASE_URL},
            capture_output=True,
            timeout=60,
        )

    assert migrate("downgrade", "b9f0e528dc73").returncode == 0
    async with factory.begin() as db:
        await db.execute(text("SELECT set_config('app.user_id',:actor,true)"), {"actor": str(actor.user)})
        await db.execute(text("INSERT INTO talent_pools(id,tenant_id,name,created_by) VALUES(:p,:t,'A',:u)"), args)
        await db.execute(
            text(
                """INSERT INTO talent_pool_members(id,tenant_id,pool_id,candidate_id,application_id,source,
                added_by,consent_granted_at,consent_expires_at,consent_version)
                VALUES(gen_random_uuid(),:t,:p,:c,:a,'manual',:u,now(),now()+interval '1 year','legacy')"""
            ),
            args,
        )
    assert migrate("upgrade", "head").returncode == 0
    result = migrate("downgrade", "b9f0e528dc73")
    assert result.returncode and b"downgrade refused" in result.stderr
    async with factory() as db:
        assert await db.scalar(text("SELECT consent_state FROM talent_pool_members")) == "legacy"
        assert await db.scalar(text("SELECT event FROM pool_consent_events")) == "legacy"

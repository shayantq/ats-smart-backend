"""انتشار، اعتبار رضایت و تحویل تکراری در پایگاه مستقل."""

import asyncio
import os
import subprocess
import sys
from uuid import uuid4

import pytest
from redis import Redis
from rq import Queue
from sqlalchemy import text

from app.core import queue
from app.core.config import settings
from app.core.crypto import encrypt_text
from app.core.rediscovery import suggestions, apply_verified_receipt, revoke_source_receipt
from datetime import timedelta
from app.core.semantic_matching import cache_key
from app.core.tenancy import TenantContext, use_tenant_context
from app.models import Application, Candidate, Job, Resume, User
from app.tasks import rediscovery as worker
from tests.integration.test_pool_consent import case, crm_sessions, setup, links, run, sql  # noqa: F401


async def publish(data, matching=True):
    factory, args, messages, post, _ = data
    await run(data)
    token, leave = links(messages)
    assert (await post("confirm-matching" if matching else "confirm", token)).status_code == 200
    await sql(data, "UPDATE candidates SET skills=ARRAY['FastAPI'] WHERE id=:c")
    with use_tenant_context(TenantContext("tenant", args["t"], args["u"])):
        async with factory.begin() as db:
            job = Job(tenant_id=args["t"], created_by=args["u"], title="Backend", skills_required=["Python"])
            db.add(job)
    args["j"] = job.id
    return leave


REV = "SELECT revision FROM talent_matching_runs WHERE job_id=:j"
COUNT = "SELECT count(*) FROM job_talent_suggestions WHERE job_id=:j"


async def test_applied_sourced_profile_is_not_ranked(case):  # noqa: F811
    factory, args, *_ = case
    await publish(case, False)
    args.update(src=uuid4(), imp=uuid4(), payload=encrypt_text('{"skills":["Python"],"email":"PERSON@test"}'))
    await sql(
        case,
        """INSERT INTO sourcing_imports(id,tenant_id,user_id,pool_id,kind,state,fingerprint,expires_at,due_at)
        VALUES(:imp,:t,:u,:p,'json','completed','test',now()+interval '1 day',NULL)""",
    )
    await sql(
        case,
        """INSERT INTO sourced_candidates(id,tenant_id,pool_id,import_id,profile,indexed)
        VALUES(:src,:t,:p,:imp,:payload,true)""",
    )
    now = await sql(case, "SELECT clock_timestamp()")
    assert now is not None
    async with factory.begin() as db:
        assert await apply_verified_receipt(db, args["t"], args["src"], uuid4(), now, now + timedelta(hours=1))
        db.add(Application(candidate_id=args["c"], tenant_id=args["t"], job_id=args["j"], current_status="Applied"))
    await worker.process(factory, args["t"], args["j"], await sql(case, REV))
    assert await sql(case, COUNT) == 0


async def test_source_permission_and_erasure(case):  # noqa: F811
    factory, args, *_ = case
    await publish(case, False)
    args.update(src=uuid4(), imp=uuid4(), payload=encrypt_text('{"skills":["Python"],"full_name":"private"}'))
    await sql(
        case,
        """INSERT INTO sourcing_imports(id,tenant_id,user_id,pool_id,kind,state,fingerprint,expires_at,due_at)
        VALUES(:imp,:t,:u,:p,'json','completed','test',now()+interval '1 day',NULL)""",
    )
    await sql(
        case,
        """INSERT INTO sourced_candidates(id,tenant_id,pool_id,import_id,profile,indexed)
        VALUES(:src,:t,:p,:imp,:payload,true)""",
    )
    await worker.process(factory, args["t"], args["j"], await sql(case, REV))
    assert await sql(case, COUNT) == 0
    now = await sql(case, "SELECT clock_timestamp()")
    assert now is not None
    receipt = uuid4()
    async with factory.begin() as db:
        assert (
            await apply_verified_receipt(db, args["t"], args["src"], receipt, now, now + timedelta(hours=1)) == receipt
        )
        version = await worker.recalculate(db, args["t"], args["j"])
    await worker.process(factory, args["t"], args["j"], version)
    for t, expected in [(args["t"], 1), (uuid4(), 0)]:
        with use_tenant_context(TenantContext("tenant", t, args["u"])):
            async with factory() as db:
                results = await suggestions(db, args["j"])
                assert len(results) == expected
                if results:
                    assert results[0].sourced_id == args["src"] and results[0].candidate_id is None
                    assert "private" not in str(results[0].evidence)
    async with factory.begin() as db:
        assert await revoke_source_receipt(db, args["t"], args["src"], receipt) == receipt
        assert await apply_verified_receipt(db, args["t"], args["src"], receipt, now, now + timedelta(hours=1)) is None
    assert await sql(case, COUNT) == 0
    await sql(case, "DELETE FROM sourced_candidates WHERE id=:src")
    assert await sql(case, "SELECT count(*) FROM audit WHERE action LIKE 'crm.matching.source.%'") == 2
    assert await sql(case, COUNT) == 0


async def test_local_semantic_grant(case, monkeypatch):  # noqa: F811
    url = os.getenv("TEST_CRM_REDIS_URL")
    if not url:
        pytest.skip("ردیس آزمایشی لازم است")
    factory, args, _, post, _ = case
    leave = await publish(case)
    model = "gpt-test-" + uuid4().hex + ":free"
    monkeypatch.setattr(settings, "REDIS_URL", url)
    monkeypatch.setattr(settings, "GAPGPT_LOCAL_RERANK", True)
    monkeypatch.setattr(settings, "GAPGPT_MODEL", model)
    await sql(case, "UPDATE jobs SET skills_required=ARRAY['Python','Django'] WHERE id=:j")
    with Redis.from_url(url) as cache:
        cache.set(cache_key(model), '[["FastAPI","Django"]]', ex=60)
        try:
            await worker.process(factory, args["t"], args["j"], await sql(case, REV))
            evidence = await sql(case, "SELECT evidence FROM job_talent_suggestions WHERE job_id=:j")
            assert evidence is not None
            assert evidence["semantic_bonus"] == 2
            assert evidence["matched_skills"] == ["Python"]
            assert (await post("stop-matching", leave)).status_code == 200
            assert await sql(case, COUNT) == 0
        finally:
            cache.delete(cache_key(model))


async def test_publication_concurrency_and_access(case):  # noqa: F811
    factory, args, _, post, _ = case
    leave = await publish(case)
    old = await sql(case, REV)
    await sql(case, "UPDATE jobs SET title='Engineer' WHERE id=:j")
    current = await sql(case, REV)
    assert current != old

    async def process(version, tenant=args["t"]):
        await worker.process(factory, tenant, args["j"], version)

    await process(old)
    await process(current, uuid4())
    assert await sql(case, COUNT) == 0
    await asyncio.gather(process(current), process(current))
    await process(current)
    assert await sql(case, COUNT) == 1
    for t, u, expected in [(args["t"], args["u"], 1), (uuid4(), args["u"], 0), (args["t"], uuid4(), 0)]:
        with use_tenant_context(TenantContext("tenant", t, u)):
            async with factory() as db:
                results = await suggestions(db, args["j"])
                assert len(results) == expected
                if results:
                    assert results[0].candidate_id == args["c"]
                    assert results[0].evidence["matched_skills"] == ["Python"]
    assert (await post("review", leave)).json()["matching"]
    assert (await post("stop-matching", leave)).status_code == 200
    assert await sql(case, COUNT) == 0
    assert await sql(case, "SELECT consent_state FROM talent_pool_members WHERE id=:m") == "granted"
    async with factory.begin() as db:
        await worker.recalculate(db, args["t"], args["j"])
    await process(await sql(case, REV))
    assert await sql(case, COUNT) == 0
    await sql(case, "UPDATE jobs SET status='Closed' WHERE id=:j")
    assert await sql(case, REV) is None


async def test_retention_alone_is_insufficient(case):  # noqa: F811
    factory, args, *_ = case
    await publish(case, False)
    await worker.process(factory, args["t"], args["j"], await sql(case, REV))
    assert await sql(case, COUNT) == 0
    assert await sql(case, "SELECT completed_at IS NOT NULL FROM talent_matching_runs WHERE job_id=:j")


async def test_atomic_retry_and_superseded_work(case, monkeypatch):  # noqa: F811
    factory, args, *_ = case
    await publish(case)
    revision = await sql(case, REV)
    with monkeypatch.context() as patch:
        patch.setattr(worker, "SAVE", text("SELECT 1/0"))
        with pytest.raises(RuntimeError, match="talent_matching_failed"):
            await worker.execute(args["t"], args["j"], revision)
    assert await sql(case, COUNT) == 0
    assert await sql(
        case,
        """SELECT completed_at IS NULL AND due_at>now() AND attempts=1
        FROM talent_matching_runs WHERE job_id=:j""",
    )
    await worker.execute(args["t"], args["j"], revision)
    assert await sql(case, COUNT) == 1
    async with factory.begin() as db:
        newer = await worker.recalculate(db, args["t"], args["j"])
    original = worker.top_profiles

    async def close_during_scan(db, params, job):
        ranked = await original(db, params, job)
        await sql(case, "UPDATE jobs SET status='Closed' WHERE id=:j")
        return ranked

    monkeypatch.setattr(worker, "top_profiles", close_during_scan)
    await worker.process(factory, args["t"], args["j"], newer)
    assert await sql(case, COUNT) == 0
    assert await sql(case, REV) is None


async def test_real_queue(case, monkeypatch):  # noqa: F811
    url = os.getenv("TEST_CRM_REDIS_URL")
    if not url:
        pytest.skip("نیاز به ردیس مستقل")
    factory, args, _, post, _ = case
    leave = await publish(case)
    name = "test-discovery-" + uuid4().hex
    redis = Redis.from_url(url)
    offline = Queue(name, connection=Redis(host="127.0.0.1", port=1, socket_connect_timeout=1))
    monkeypatch.setitem(queue._task_queues, queue.QUEUE_RESUMES, offline)
    assert await worker.dispatch_matching(factory) == 2
    assert await sql(
        case, "SELECT due_at BETWEEN now() AND now()+interval '31 seconds' FROM talent_matching_runs WHERE job_id=:j"
    )
    await sql(case, "UPDATE talent_matching_runs SET due_at=now()")
    monkeypatch.setitem(queue._task_queues, queue.QUEUE_RESUMES, Queue(name, connection=redis))
    assert sum(await asyncio.gather(worker.dispatch_matching(factory), worker.dispatch_matching(factory))) == 2
    script = """from redis import Redis
from app.worker import WindowsCompatibleWorker
import os,sys
w=WindowsCompatibleWorker([sys.argv[1]], connection=Redis.from_url(os.environ['TEST_CRM_REDIS_URL']))
w.work(burst=True)
w.refresh()
assert w.successful_job_count==2 and not w.failed_job_count
"""
    subprocess.run(
        [sys.executable, "-c", script, name],
        capture_output=True,
        check=True,
        timeout=75,
        env={**os.environ, "DATABASE_URL": settings.DATABASE_URL},
    )
    redis.close()
    assert await sql(case, COUNT) == 1
    assert await sql(case, "SELECT count(*) FROM job_talent_suggestions") == 1
    await sql(
        case,
        """UPDATE talent_pool_members SET consent_granted_at=now()-interval '2 days',
        consent_expires_at=now()-interval '1 day'""",
    )
    assert await sql(case, COUNT) == 0
    assert (await post("review", leave)).status_code == 400


async def test_ranked_resume_evidence_and_live_filters(case):  # noqa: F811
    factory, args, _, _, fixture = case
    await publish(case)
    async with factory.begin() as db:
        candidate = app = None
        for i in range(25):
            user = User(email=f"match-{i}@test.invalid", password_hash="!", role="Candidate")
            db.add(user)
            await db.flush()
            candidate = Candidate(user_id=user.id, first_name="A", last_name="B")
            db.add(candidate)
            await db.flush()
            resume = Resume(
                candidate_id=candidate.id,
                tenant_id=args["t"],
                file_url="private",
                skill_analysis={
                    "skills": ["Python"],
                    "experience_entries": (
                        [{"job_title": "Backend", "is_valid": True, "company": "private"}] if i == 24 else []
                    ),
                },
            )
            db.add(resume)
            await db.flush()
            app = Application(
                candidate_id=candidate.id,
                tenant_id=args["t"],
                job_id=fixture[2].job_id,
                resume_id=resume.id,
                current_status="Rejected",
            )
            db.add(app)
            await db.flush()
            await db.execute(
                text(
                    """INSERT INTO talent_pool_members(id,tenant_id,pool_id,candidate_id,
                application_id,source,added_by) VALUES(gen_random_uuid(),:t,:p,:person,:app,'manual',:u)"""
                ),
                dict(args, person=candidate.id, app=app.id),
            )
        await db.execute(
            text(
                """UPDATE talent_pool_members SET consent_granted_at=now(),
            consent_expires_at=now()+interval '1 day',consent_state='granted',consent_version='v1'
            WHERE consent_state='pending'"""
            )
        )
        await db.execute(
            text(
                """INSERT INTO talent_matching_grants
            SELECT tenant_id,id,candidate_id,application_id,consent_granted_at FROM talent_pool_members
            WHERE id<>:m"""
            ),
            args,
        )
        assert candidate is not None and app is not None
        # یک عضویت مجاز دوم برای همان فرد
        await db.execute(
            text(
                """INSERT INTO talent_pools(id,tenant_id,name,created_by)
            VALUES(:pool,:t,'other',:u)"""
            ),
            dict(args, pool=(other := uuid4())),
        )
        await db.execute(
            text(
                """INSERT INTO talent_pool_members(id,tenant_id,pool_id,candidate_id,
            application_id,source,added_by) VALUES(:member,:t,:pool,:person,:app,'manual',:u)"""
            ),
            dict(args, member=(member := uuid4()), pool=other, person=candidate.id, app=app.id),
        )
        await db.execute(
            text(
                """UPDATE talent_pool_members SET consent_granted_at=now(),
            consent_expires_at=now()+interval '1 day',consent_state='granted',consent_version='v1'
            WHERE id=:member"""
            ),
            dict(member=member),
        )
        await db.execute(
            text(
                """INSERT INTO talent_matching_grants
            SELECT tenant_id,id,candidate_id,application_id,consent_granted_at FROM talent_pool_members
            WHERE id=:member"""
            ),
            dict(member=member),
        )
    await worker.process(factory, args["t"], args["j"], await sql(case, REV))

    async def read():
        with use_tenant_context(TenantContext("tenant", args["t"], args["u"])):
            async with factory() as db:
                return await suggestions(db, args["j"])

    ranked = await read()
    assert len({r.candidate_id for r in ranked}) == 20
    assert ranked[0].candidate_id == candidate.id
    assert ranked[0].score == 100 > ranked[1].score
    assert "private" not in str(ranked[0].evidence)
    async with factory.begin() as db:
        db.add(Application(candidate_id=candidate.id, tenant_id=args["t"], job_id=args["j"]))
    assert len(await read()) == 19
    await sql(case, "UPDATE talent_pool_members SET consent_expires_at=clock_timestamp()")
    assert not await read()

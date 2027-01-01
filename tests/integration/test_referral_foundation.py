"""PostgreSQL constraints, role boundaries and races on independent connections."""

import asyncio
import os
import sys
from decimal import Decimal
from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.application_transition import record_transition
from app.core.tenancy import TenantContext, use_tenant_context
from app.models import Application, Candidate, Company, Job, ReferralLink, User
from app.models.referrals import referral_code
from tests.integration.test_talent_concurrency import sessions  # noqa:F401

VERSION = """INSERT INTO referral_policy_versions(tenant_id,policy_id,version,created_by,amount,currency,probation_days)
             VALUES(:t,:p,:n,:hr,:amount,'USD',:days) RETURNING id"""
ATTRIBUTE = """INSERT INTO referrals(tenant_id,employee_id,job_id,application_id,candidate_id,link_id,version_id)
               VALUES(:t,:e,:j,:a,:c,:l,:v) RETURNING id"""
REWARD = """INSERT INTO referral_rewards(tenant_id,referral_id,employee_id,hire_event_id)
            VALUES(:t,:r,:e,:h) RETURNING id"""
PAY = """INSERT INTO referral_payments(tenant_id,reward_id,operation_id,reference,recorded_by,paid_at)
         VALUES(:t,:w,:op,:ref,:f,clock_timestamp()) RETURNING id"""
CHANGE = """UPDATE referral_rewards SET state=:state,actor_id=:actor,operation_id=:op WHERE id=:w RETURNING id"""


@pytest.fixture
async def foundation(sessions):  # noqa:F811
    async with sessions.begin() as db:

        def user(role):
            return User(email=f"{uuid4()}@example.org", password_hash="!", role=role)

        admin, hr, employee, finance, person, other = map(
            user, ("Admin", "HR_Manager", "Employee", "Finance", "Candidate", "Admin")
        )
        db.add_all([admin, hr, employee, finance, person, other])
        await db.flush()
        company = Company(name="A", owner_id=admin.id)
        outside = Company(name="B", owner_id=other.id)
        db.add_all([company, outside])
        await db.flush()
        t = company.id
        admin.tenant_id = employee.tenant_id = hr.tenant_id = finance.tenant_id = t
        other.tenant_id = outside.id
        job = Job(tenant_id=t, title="Backend", required_seniority="Senior", created_by=hr.id)
        candidate = Candidate(user_id=person.id, first_name="A", last_name="B")
        db.add_all([job, candidate])
        await db.flush()
        app = Application(tenant_id=t, candidate_id=candidate.id, job_id=job.id, current_status="Accepted")
        db.add(app)
        await db.flush()
        args = dict(
            t=t,
            hr=hr.id,
            e=employee.id,
            f=finance.id,
            admin=admin.id,
            c=candidate.id,
            j=job.id,
            a=app.id,
            outside=outside.id,
            other=other.id,
            person=person.id,
            n=1,
            days=3,
            amount=Decimal("1234.5678"),
        )
        await db.execute(
            text(
                """INSERT INTO referral_grants(tenant_id,user_id,capability,granted_by)
          VALUES(:t,:e,'employee',:admin),(:t,:f,'finance',:admin)"""
            ),
            args,
        )
        link = ReferralLink(tenant_id=t, employee_id=employee.id, job_id=job.id)
        db.add(link)
        await db.flush()
        assert len(link.code) == 22
        args["l"] = link.id
        args["p"] = await db.scalar(
            text("INSERT INTO referral_policies(tenant_id,created_by) VALUES(:t,:hr) RETURNING id"), args
        )
        args["v"] = await db.scalar(text(VERSION), args)

    async def run(sql, **kwargs):
        async with sessions.begin() as db:
            result = await db.execute(text(sql), {**args, **kwargs})
            return result.scalar() if result.returns_rows else None

    return sessions, args, run


async def race(*commands):
    outcomes = await asyncio.gather(*commands, return_exceptions=True)
    successes = [value for value in outcomes if not isinstance(value, BaseException)]
    assert len(successes) == 1, outcomes
    assert all(isinstance(value, DBAPIError) or value == successes[0] for value in outcomes)
    return successes[0]


async def hire(args, run):
    await run("UPDATE applications SET current_status='Hired' WHERE id=:a")
    args["h"] = await run(
        """INSERT INTO status_history(id,tenant_id,application_id,changed_by,old_status,new_status,changed_at)
         VALUES(gen_random_uuid(),:t,:a,:hr,'Accepted','Hired',now()-interval '4 days') RETURNING id"""
    )
    await run("UPDATE referrals SET state='hired' WHERE id=:r")


async def test_atomic_payment_and_snapshot(foundation):
    factory, a, run = foundation
    a["r"] = await race(*(run(ATTRIBUTE) for _ in range(8)))
    await race(run(VERSION, n=2, amount=100), run(VERSION, n=2, amount=200))
    await hire(a, run)
    a["w"] = await race(run(REWARD), run(REWARD))
    assert await run("SELECT amount FROM referral_rewards") == a["amount"]
    assert await run("SELECT due_at-hired_at=interval '72 hours' FROM referral_rewards")
    for sql in (
        "UPDATE referral_policy_versions SET amount=5",
        "DELETE FROM referrals",
        "UPDATE referral_rewards SET amount=5",
        "UPDATE referral_events SET kind='paid'",
    ):
        with pytest.raises(DBAPIError):
            await run(sql)
    for state, actor in [("approved", "hr"), ("eligible", "e"), ("eligible", "f")]:
        with pytest.raises(DBAPIError):
            await run(CHANGE, state=state, actor=a[actor], op=uuid4())
    await run(CHANGE, state="eligible", actor=a["hr"], op=uuid4())
    await race(*(run(CHANGE, state="approved", actor=a["hr"], op=uuid4()) for _ in range(4)))
    with pytest.raises(DBAPIError):
        await run(CHANGE, state="paid", actor=a["f"], op=uuid4())
    with pytest.raises(DBAPIError):
        await run(PAY, f=a["hr"], op=uuid4(), ref="unauthorized")
    with pytest.raises(RuntimeError):
        async with factory.begin() as db:
            await db.execute(text(PAY), dict(a, op=uuid4(), ref="rollback"))
            raise RuntimeError("abort")
    assert await run("SELECT state FROM referral_rewards") == "approved"
    assert await run("SELECT count(*) FROM referral_payments") == 0
    await race(*(run(PAY, op=uuid4(), ref=f"payment-{i}") for i in range(12)))
    assert await run("SELECT count(*) FROM referral_payments") == 1
    assert await run("SELECT state FROM referral_rewards") == "paid"
    assert await run("SELECT count(*) FROM referral_reward_history") == 4

    assert await run("SELECT count(*) FROM referral_events WHERE kind='paid'") == 1
    for sql in (
        "DELETE FROM referral_payments",
        "UPDATE referral_reward_history SET state='approved'",
        "DELETE FROM referral_policy_versions",
        "UPDATE referral_payments SET reference='x'",
    ):
        with pytest.raises(DBAPIError):
            await run(sql)


async def test_permissions_and_integrity(foundation):
    factory, a, run = foundation
    with pytest.raises(IntegrityError):
        await run("INSERT INTO referral_policies(tenant_id,created_by) VALUES(:t,:hr)")
    with pytest.raises(IntegrityError):
        await run("INSERT INTO referral_policies(tenant_id,created_by,job_id) VALUES(:outside,:other,:j)")
    with pytest.raises(IntegrityError):
        await run(ATTRIBUTE, c=uuid4())
    for invalid in [0, -1, Decimal("1.23456"), Decimal("NaN")]:
        with pytest.raises(IntegrityError):
            await run(VERSION, n=2, amount=invalid)
    policy = await run(
        """INSERT INTO referral_policies(tenant_id,created_by,job_id,seniority)
                          VALUES(:t,:hr,:j,'senior') RETURNING id"""
    )
    v = await run(VERSION, p=policy, days=30)
    with pytest.raises(DBAPIError, match="stale policy"):
        await run(ATTRIBUTE)
    a["r"] = await run(ATTRIBUTE, v=v)
    await hire(a, run)
    a["w"] = await run(REWARD)
    with pytest.raises(DBAPIError, match="Invalid reward transition"):
        await run(CHANGE, actor=a["hr"], state="eligible", op=uuid4())
    for role, links, rewards, policies in [
        ("e", 1, 1, 0),
        ("hr", 0, 1, 2),
        ("f", 0, 1, 0),
        ("other", 0, 0, 0),
        ("person", 0, 0, 0),
    ]:
        t = a["outside"] if role == "other" else a["t"]
        with use_tenant_context(TenantContext("tenant", t, a[role])):
            assert await run("SELECT current_user") == "ats_app"
            assert await run("SELECT count(*) FROM referral_links") == links
            assert await run("SELECT count(id) FROM referral_rewards") == rewards
            assert await run("SELECT count(*) FROM referral_policies") == policies
            assert await run("SELECT count(*) FROM referrals") == int(role == "hr")
            if role in ("e", "f", "hr"):
                for table in ("applications", "status_history", "candidates"):
                    assert await run(f"SELECT count(*) FROM {table}") == int(role == "hr")
            for sql in (
                "SELECT reason FROM referral_rewards",
                "DELETE FROM referral_links",
                "SELECT * FROM referral_outbox",
            ):
                with pytest.raises(DBAPIError, match="permission denied"):
                    await run(sql)
    await run("UPDATE referral_grants SET revoked_by=:admin WHERE user_id=:e")
    with use_tenant_context(TenantContext("tenant", a["t"], a["e"])):
        assert await run("SELECT count(id) FROM referral_rewards") == 0
        assert await run("SELECT count(*) FROM referral_links") == 0


async def test_outbox_load_and_replay(foundation):
    factory, a, run = foundation
    a["r"] = await run(ATTRIBUTE)
    start = perf_counter()
    await run(
        """WITH events AS (
        INSERT INTO referral_events(tenant_id,referral_id,kind,operation_id)
        SELECT :t,:r,'applied',gen_random_uuid() FROM generate_series(1,10000) RETURNING id,tenant_id)
        INSERT INTO referral_outbox(tenant_id,event_id,channel)
        SELECT tenant_id,id,'in_app' FROM events"""
    )
    elapsed = perf_counter() - start
    with pytest.raises(IntegrityError):
        await run(
            """INSERT INTO referral_outbox(tenant_id,event_id,channel)
                     SELECT tenant_id,event_id,channel FROM referral_outbox LIMIT 1"""
        )
    await run("ANALYZE referral_outbox")
    query = """SELECT id FROM referral_outbox WHERE completed_at IS NULL AND due_at<=now()
               ORDER BY due_at,id LIMIT 100 FOR UPDATE SKIP LOCKED"""
    async with factory.begin() as db, factory.begin() as other:
        plan = await db.scalars(text("EXPLAIN ANALYZE " + query))
        print("10000 events + outbox seconds", elapsed, *plan.all(), sep="\n")
        first = set(await db.scalars(text(query)))
        second = set(await other.scalars(text(query)))
        assert len(first) == len(second) == 100 and not first.intersection(second)
    assert len({referral_code() for _ in range(10000)}) == 10000


async def test_revocation_and_payment_cancellation_race(foundation):
    factory, a, run = foundation
    with pytest.raises(DBAPIError, match="permission denied"):
        await run("INSERT INTO referral_grants(tenant_id,user_id,capability,granted_by) VALUES(:t,:e,'finance',:hr)")
    with pytest.raises(DBAPIError, match="Self grant"):
        await run(
            "INSERT INTO referral_grants(tenant_id,user_id,capability,granted_by) VALUES(:t,:admin,'finance',:admin)"
        )
    with pytest.raises(IntegrityError):
        await run(
            "INSERT INTO referral_links(tenant_id,employee_id,job_id,code) VALUES(:t,:e,:j,:code)", code=referral_code()
        )
    await run("UPDATE referral_links SET revoked_at=now()")
    with pytest.raises(DBAPIError, match="Invalid link"):
        await run(ATTRIBUTE)
    with pytest.raises(IntegrityError):
        await run(
            """INSERT INTO referral_links(tenant_id,employee_id,job_id,code)
                     SELECT tenant_id,employee_id,job_id,code FROM referral_links"""
        )
    a["r"] = await run(ATTRIBUTE, l=None)
    await hire(a, run)
    a["w"] = await run(REWARD)
    op = uuid4()
    await run(CHANGE, state="eligible", actor=a["hr"], op=op)
    with pytest.raises(DBAPIError):
        await run(CHANGE, state="approved", actor=a["hr"], op=op)
    await run(CHANGE, state="approved", actor=a["hr"], op=uuid4())
    with pytest.raises(DBAPIError, match="History must"):
        await run(
            """INSERT INTO referral_reward_history(tenant_id,reward_id,operation_id,state)
                     VALUES(:t,:w,gen_random_uuid(),'paid')"""
        )
    await race(
        run(PAY, op=uuid4(), ref="transfer"),
        run(
            """UPDATE referral_rewards SET state='cancelled',actor_id=:hr,operation_id=gen_random_uuid(),
                      reason='reconciliation' WHERE id=:w RETURNING id"""
        ),
    )
    state = await run("SELECT state FROM referral_rewards")
    assert state in ("cancelled", "paid")
    assert await run("SELECT count(*) FROM referral_payments") == int(state == "paid")
    assert await run("SELECT count(*) FROM referral_reward_history") == 4


async def test_nonempty_downgrade_is_atomic(foundation):
    factory, a, run = foundation
    await run(ATTRIBUTE)
    original_revision = await run("SELECT version_num FROM alembic_version")
    url = factory.kw["bind"].url.render_as_string(hide_password=False)
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alembic",
        "downgrade",
        "c857d92b4ef1",
        env={**os.environ, "DATABASE_URL": url},
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    assert proc.returncode != 0 and b"Referral data present" in err
    assert await run("SELECT count(*) FROM referrals") == 1
    assert await run("SELECT version_num FROM alembic_version") == original_revision


async def test_real_hire_and_zero_probation(foundation):
    factory, a, run = foundation
    a["v"] = await run(VERSION, n=2, days=0)
    a["r"] = await run(ATTRIBUTE)
    async with factory.begin() as db:
        application = await db.get(Application, a["a"])
        assert application is not None
        await record_transition(db, application, a["hr"], "Hired")
    a["h"] = await run("SELECT id FROM status_history WHERE application_id=:a AND new_status='Hired'")
    await run("UPDATE referrals SET state='hired' WHERE id=:r")
    a["w"] = await run(REWARD)
    assert await run("SELECT due_at=hired_at FROM referral_rewards")
    with use_tenant_context(TenantContext("tenant", a["t"], a["hr"])):
        with pytest.raises(IntegrityError, match="Referenced hiring event"):
            await run("UPDATE status_history SET changed_at=now() WHERE id=:h")
    await run(CHANGE, state="eligible", actor=a["hr"], op=uuid4())
    assert await run("SELECT verified_by FROM referral_rewards") == a["hr"]

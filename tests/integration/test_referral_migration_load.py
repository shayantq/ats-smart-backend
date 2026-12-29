"""Opt-in lock sampling on a disposable pre-referral PostgreSQL database."""

import asyncio
import os
import sys
from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import User, Company, Job, Candidate
from tests.integration.conftest import _run_on_maintenance_db


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("RUN_REFERRAL_LOAD") != "1", reason="isolated scale test")
async def test_migration_load(test_database_url):
    server = make_url(test_database_url)
    name = "ref_bench_" + uuid4().hex
    url = server.set(database=name).render_as_string(hide_password=False)
    await _run_on_maintenance_db(server, f'CREATE DATABASE "{name}"')
    engine = create_async_engine(url)
    try:

        async def migrate(target):
            p = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "alembic", "upgrade", target, env=dict(os.environ, DATABASE_URL=url)
            )
            assert await p.wait() == 0

        await migrate("c857d92b4ef1")
        async with async_sessionmaker(engine).begin() as db:
            admin = User(email="admin@example.org", password_hash="!", role="Admin")
            person = User(email="candidate@example.org", password_hash="!", role="Candidate")
            db.add_all([admin, person])
            await db.flush()
            tenant = Company(owner_id=admin.id, name="Load")
            db.add(tenant)
            await db.flush()
            admin.tenant_id = tenant.id
            job = Job(tenant_id=tenant.id, created_by=admin.id, title="Load")
            candidate = Candidate(user_id=person.id, first_name="A", last_name="B")
            db.add_all([job, candidate])
            await db.flush()
            args = dict(t=tenant.id, c=candidate.id, j=job.id, u=admin.id)
            await db.execute(
                text(
                    """WITH people AS (
              INSERT INTO users(id,email,password_hash,is_active,role)
                SELECT gen_random_uuid(),i::text||'@example.org','!',true,'Candidate'
                FROM generate_series(1,19999) i RETURNING id)
              INSERT INTO candidates(id,user_id,first_name,last_name)
                SELECT gen_random_uuid(),id,'Load','Test' FROM people"""
                )
            )
            for i in range(4):
                db.add(Job(tenant_id=tenant.id, created_by=admin.id, title=f"Load {i}"))
            await db.flush()
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    """CREATE TABLE bench_seed AS SELECT c.id AS c,j.id AS j,
               row_number() over () AS i FROM candidates c CROSS JOIN jobs j"""
                )
            )
            await conn.execute(text("CREATE INDEX bench_batch ON bench_seed(i)"))
        for i in range(0, 100000, 1000):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        """INSERT INTO applications(id,tenant_id,job_id,candidate_id,current_status,created_at)
                  SELECT gen_random_uuid(),:t,j,c,'Screening',now()-i*interval '1 minute'
                  FROM bench_seed WHERE i>:lo AND i<=:hi"""
                    ),
                    dict(args, lo=i, hi=i + 1000),
                )
        async with engine.begin() as db:
            await db.execute(text("DROP TABLE bench_seed"))
            await db.execute(
                text(
                    """INSERT INTO status_history(id,tenant_id,application_id,changed_by,old_status,
                new_status,changed_at) SELECT gen_random_uuid(),tenant_id,id,:u,
                CASE i WHEN 1 THEN 'Draft' ELSE 'Applied' END,CASE i WHEN 1 THEN 'Applied' ELSE 'Screening' END,
                created_at+i*interval '1 second' FROM applications CROSS JOIN generate_series(1,2) i"""
                ),
                args,
            )
        async with engine.connect() as conn:
            tables = (
                await conn.scalars(text("SELECT oid FROM pg_class WHERE relname IN ('applications','status_history')"))
            ).all()
            await conn.commit()
            start = perf_counter()
            task = asyncio.create_task(migrate("head"))
            exclusive = []
            while not task.done():
                locked = await conn.scalar(
                    text(
                        """SELECT bool_or(granted AND mode='AccessExclusiveLock')
                   FROM pg_locks WHERE relation=ANY(CAST(:tables AS oid[])) AND database=(SELECT oid FROM pg_database
                   WHERE datname=current_database())"""
                    ),
                    dict(tables=tables),
                )
                await conn.commit()
                if locked:
                    exclusive.append(perf_counter())
                await asyncio.sleep(0.005)
            await task
            print(
                "migration_seconds",
                round(perf_counter() - start, 3),
                "exclusive_samples",
                len(exclusive),
                "observed_span_ms",
                round(1000 * (exclusive[-1] - exclusive[0]), 2) if exclusive else 0,
            )
            assert await conn.scalar(text("SELECT count(*) FROM status_history")) == 200000
            assert await conn.scalar(text("SELECT count(*) FROM applications")) == 100000
            print(
                "index_bytes",
                await conn.scalar(
                    text(
                        """SELECT pg_relation_size('uq_ref_app')
                    +pg_relation_size('uq_ref_hire')"""
                    )
                ),
            )
    finally:
        await engine.dispose()
        await _run_on_maintenance_db(server, f'DROP DATABASE "{name}" WITH (FORCE)')

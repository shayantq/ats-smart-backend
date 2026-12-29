"""رقابت دو نشست مستقل و استفادهٔ مجدد از اتصال محدود PostgreSQL."""

import asyncio
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.talent_pools import Actor, change_members
from app.core.tenancy import TenantContext, use_tenant_context
from app.models import Application, Candidate, Company, Job, TalentPool, User
from app.routers.talent_pools import manager
from app.schemas.talent_pools import BulkAdd, BulkMove, MemberAdd
from tests.integration.conftest import PROJECT_ROOT, _run_on_maintenance_db


async def test_missing_context():
    user = User(id=uuid4(), tenant_id=uuid4(), is_active=True, role="Admin")
    with use_tenant_context(TenantContext("tenant", user_id=user.id)), pytest.raises(HTTPException) as exc:
        await manager(Response(), user)
    assert exc.value.status_code == 403


@pytest.fixture
async def sessions(test_database_url):
    server = make_url(test_database_url)
    name = "crm_api_" + uuid4().hex
    url = server.set(database=name).render_as_string(hide_password=False)
    await _run_on_maintenance_db(server, f'CREATE DATABASE "{name}"')
    engine = create_async_engine(url, pool_size=int(os.getenv("TEST_CRM_POOL_SIZE", "2")), max_overflow=0)
    try:
        for command, rev in [("upgrade", "head"), ("downgrade", "e4a719c85b32"), ("upgrade", "head")]:
            subprocess.run(
                [sys.executable, "-m", "alembic", command, rev],
                cwd=PROJECT_ROOT,
                env={**os.environ, "DATABASE_URL": url},
                check=True,
            )
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        await _run_on_maintenance_db(server, f'DROP DATABASE "{name}" WITH (FORCE)')


async def test_competing_adds_and_transfers(sessions):
    async with sessions.begin() as db:
        owner = User(email="owner@test", role="Admin", password_hash="!")
        person = User(email="person@test", role="Candidate", password_hash="!")
        db.add_all([owner, person])
        await db.flush()
        company = Company(name="A", owner_id=owner.id)
        db.add(company)
        await db.flush()
        owner.tenant_id = company.id
        job = Job(tenant_id=company.id, title="J", created_by=owner.id)
        candidate = Candidate(user_id=person.id, first_name="A", last_name="B")
        db.add_all([candidate, job])
        await db.flush()
        app = Application(tenant_id=company.id, candidate_id=candidate.id, job_id=job.id, current_status="Rejected")
        db.add(app)

    actor = Actor(company.id, owner.id)
    context = TenantContext("tenant", company.id, owner.id)
    with use_tenant_context(context):
        async with sessions.begin() as db:
            pools = [TalentPool(name=n, created_by=owner.id) for n in ("A", "B", "C")]
            db.add_all(pools)
    source, left, right = [p.id for p in pools]
    now = datetime.now(timezone.utc)
    add = BulkAdd(
        operation="add",
        members=[
            MemberAdd(
                candidate_id=candidate.id,
                application_id=app.id,
                consent_granted_at=now - timedelta(hours=1),
                consent_expires_at=now + timedelta(days=1),
                consent_version="v1",
            )
        ],
    )

    async def race(*commands):
        gate = asyncio.Barrier(2)

        async def run(command):
            with use_tenant_context(context):
                async with sessions() as db:
                    assert await db.scalar(text("select current_user")) == "ats_app"
                    await gate.wait()
                    try:
                        await change_members(db, actor, source, command)
                        return 200
                    except HTTPException as error:
                        return error.status_code

        return sorted(await asyncio.wait_for(asyncio.gather(*(run(c) for c in commands)), timeout=15))

    assert await race(add, add) == [200, 409]
    moves = [BulkMove(operation="move", candidate_ids=[candidate.id], destination_pool_id=p) for p in (left, right)]
    assert await race(*moves) == [200, 404]
    with use_tenant_context(context):
        async with sessions() as db:
            assert await db.scalar(text("SELECT count(*) FROM talent_pool_members")) == 2
            assert await db.scalar(text("SELECT pool_id FROM talent_pool_members WHERE removed_at IS NULL")) in (
                left,
                right,
            )
            assert await db.scalar(text("SELECT count(*) FROM audit WHERE operation_id IS NOT NULL")) == 3
            assert await db.scalar(text("SELECT count(DISTINCT operation_id) FROM audit")) == 2
    # هر دو اتصال قبلاً با سازمان اول استفاده شده‌اند. SQL خام فیلتر ORM ندارد.
    with use_tenant_context(TenantContext("tenant", uuid4(), owner.id)):
        async with sessions() as db:
            assert await db.scalar(text("SELECT count(*) FROM talent_pool_members")) == 0
            assert await db.scalar(text("SELECT count(*) FROM talent_pools")) == 0
            assert not await db.scalar(text("SELECT current_setting('app.crm_operation_id',true)"))

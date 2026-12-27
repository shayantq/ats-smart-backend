"""آزمون واقعی PostgreSQL با نقش محدود برنامه و داده‌های موقت."""

import asyncio
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.core.tenancy import TenantContext, apply_current_context, use_tenant_context
from app.models import CandidateNote, CandidateNoteMention, CandidateTag, CandidateTagLink, TalentPool
from tests.integration.conftest import PROJECT_ROOT, _run_on_maintenance_db


@asynccontextmanager
async def scope(db, tenant, actor, kind="tenant"):
    with use_tenant_context(TenantContext(kind, tenant, actor)):
        await apply_current_context(db)
        assert await db.scalar(text("select current_user")) == "ats_app"
        yield
    await apply_current_context(db)


async def denied(db, query, code="42501", /, **params):
    with pytest.raises(DBAPIError) as error:
        async with db.begin_nested():
            await db.execute(text(query), params)
    assert getattr(error.value.orig, "sqlstate", None) == code


LEGACY_MEMBER = """INSERT INTO talent_pool_members
    (id,tenant_id,pool_id,candidate_id,application_id,source,added_by,consent_granted_at,consent_version,consent_expires_at)
    VALUES(gen_random_uuid(),app_current_tenant(),:pool,:candidate,:application,'manual',app_current_user_id(),
    now(),'v1',now()+interval '1 day')"""

MEMBER = """INSERT INTO talent_pool_members
    (id,tenant_id,pool_id,candidate_id,application_id,source,added_by)
    VALUES(gen_random_uuid(),app_current_tenant(),:pool,:candidate,:application,'manual',app_current_user_id())"""


async def test_history_consent_and_atomic_audit(db_session, make_application, make_tenant):
    db = db_session
    a, _, job = await make_application()
    other, owner = await make_tenant()
    async with scope(db, a.tenant_id, job.created_by):
        pool = TalentPool(name="برنامه‌نویسان", created_by=job.created_by)
        db.add(pool)
        await db.flush()
        assert pool.tenant_id == a.tenant_id
        pool.name = "توسعه‌دهندگان"
        await db.flush()
        params = dict(pool=pool.id, candidate=a.candidate_id, application=a.id)
        async with db.begin_nested() as savepoint:
            await db.execute(text(MEMBER), params)
            await savepoint.rollback()
        count = text("SELECT count(*) FROM audit WHERE action LIKE 'crm.talent_pool_members.%'")
        assert await db.scalar(count) == 0
        await denied(db, LEGACY_MEMBER.replace("+interval", "-interval"), **params)
        await denied(db, LEGACY_MEMBER, **params)
        await denied(db, "SELECT token_hash FROM pool_consent_work")
        await denied(db, "UPDATE talent_pool_members SET consent_state='granted'")
        await db.execute(text(MEMBER), params)
        await denied(db, MEMBER, "23505", **params)
        async with scope(db, other.id, owner.id):
            assert await db.scalar(text("SELECT count(*) FROM talent_pool_members")) == 0
            await denied(db, MEMBER, **params)
            assert (await db.execute(text("UPDATE talent_pools SET archived_at=now()"))).rowcount == 0
        await denied(db, "DELETE FROM talent_pool_members")
        await db.execute(text("UPDATE talent_pool_members SET removed_at=now(),removed_by=app_current_user_id()"))
        await db.execute(text(MEMBER), params)
        assert await db.scalar(text("SELECT count(*) FROM talent_pool_members")) == 2
        assert await db.scalar(count) == 3
        await denied(db, "UPDATE talent_pool_members SET removed_at=NULL,removed_by=NULL")
        assert (await db.execute(text("DELETE FROM audit WHERE tenant_id IS NOT NULL"))).rowcount == 0
        await db.execute(text("UPDATE talent_pools SET archived_at=now()"))
        await denied(db, MEMBER, **params)


async def test_scope_and_private_notes(db_session, make_application, make_user, make_tenant):
    db = db_session
    a, candidate, job = await make_application()
    other, owner = await make_tenant()
    peer = await make_user("HR_Manager")
    interviewer = await make_user("Interviewer")
    inactive = await make_user("Admin", is_active=False)
    ref = dict(candidate_id=a.candidate_id, application_id=a.id)
    async with scope(db, a.tenant_id, job.created_by):
        note = CandidateNote(
            **ref,
            author_id=job.created_by,
            content="یادداشت محرمانه",
            is_private=False,
            mentions=[CandidateNoteMention(user_id=peer.id)],
        )
        tag = CandidateTag(name="Python", created_by=job.created_by)
        db.add_all([note, tag, TalentPool(name="گروه", created_by=job.created_by)])
        await db.flush()
        assert await db.scalar(text("SELECT content FROM candidate_notes")) != note.content
        db.add(CandidateTagLink(**ref, added_by=job.created_by, tag_id=tag.id))
        await db.flush()
        await denied(
            db,
            "INSERT INTO candidate_tags(id,tenant_id,name,created_by) "
            "VALUES(gen_random_uuid(),app_current_tenant(),' python ',app_current_user_id())",
            "23505",
        )
        await denied(
            db,
            "INSERT INTO candidate_tag_links (id,tenant_id,application_id,candidate_id,tag_id,added_by)"
            " SELECT gen_random_uuid(),tenant_id,application_id,candidate_id,tag_id,added_by FROM candidate_tag_links",
            "23505",
        )
        mention = (
            "INSERT INTO candidate_note_mentions(id,tenant_id,note_id,user_id) "
            "VALUES(gen_random_uuid(),app_current_tenant(),:n,:u)"
        )
        for target in (owner.id, interviewer.id, inactive.id, candidate.id):
            await denied(db, mention, n=note.id, u=target)
        await denied(db, "UPDATE candidate_notes SET author_id=:u", u=peer.id)
    async with scope(db, a.tenant_id, peer.id):
        assert await db.scalar(text("SELECT count(*) FROM candidate_notes")) == 1
        assert (await db.execute(text("DELETE FROM candidate_notes"))).rowcount == 0
    async with scope(db, a.tenant_id, job.created_by):
        note.is_private = True
        await db.flush()
    async with scope(db, a.tenant_id, peer.id):
        for table in ("candidate_notes", "candidate_note_mentions"):
            assert await db.scalar(text(f"SELECT count(*) FROM {table}")) == 0
    for tenant, actor, kind in [
        (other.id, owner.id, "tenant"),
        (a.tenant_id, owner.id, "tenant"),
        (a.tenant_id, interviewer.id, "tenant"),
        (a.tenant_id, inactive.id, "tenant"),
        (None, candidate.id, "candidate"),
        (a.tenant_id, None, "tenant"),
    ]:
        async with scope(db, tenant, actor, kind):
            for table in (
                "talent_pools",
                "candidate_notes",
                "candidate_note_mentions",
                "candidate_tags",
                "candidate_tag_links",
                "audit",
            ):
                assert await db.scalar(text(f"SELECT count(*) FROM {table} WHERE tenant_id IS NOT NULL")) == 0
            await denied(
                db,
                "INSERT INTO talent_pools(id,tenant_id,name,created_by) VALUES(gen_random_uuid(),:t,'X',:u)",
                t=a.tenant_id,
                u=job.created_by,
            )
    async with scope(db, other.id, owner.id):
        await denied(
            db,
            "INSERT INTO candidate_notes(id,tenant_id,application_id,candidate_id,content,author_id) "
            "VALUES(gen_random_uuid(),app_current_tenant(),:a,:c,'x',app_current_user_id())",
            "42501",
            a=a.id,
            c=a.candidate_id,
        )
    async with scope(db, a.tenant_id, job.created_by):
        await denied(
            db,
            "INSERT INTO candidate_notes(id,tenant_id,application_id,candidate_id,content,author_id) "
            "VALUES(gen_random_uuid(),app_current_tenant(),gen_random_uuid(),:c,'x',app_current_user_id())",
            "23503",
            c=a.candidate_id,
        )
        await db.execute(text("DELETE FROM candidate_notes"))
        assert await db.scalar(text("SELECT count(*) FROM candidate_note_mentions")) == 0
        assert (
            await db.scalar(text("SELECT count(*) FROM audit WHERE action='crm.candidate_note_mentions.DELETE'")) == 1
        )


async def test_roundtrip_and_concurrent_membership(test_database_url):
    server = make_url(test_database_url)
    name = "crm_" + uuid4().hex
    url = server.set(database=name)
    await _run_on_maintenance_db(server, f'CREATE DATABASE "{name}"')

    def migrate(direction, target):
        subprocess.run(
            [sys.executable, "-m", "alembic", direction, target],
            cwd=PROJECT_ROOT,
            check=True,
            env={**os.environ, "DATABASE_URL": url.render_as_string(hide_password=False)},
        )

    try:
        migrate("upgrade", "e4a719c85b32")
        migrate("downgrade", "c28f7ab641e3")
        migrate("upgrade", "e4a719c85b32")
        async with asyncpg.create_pool(
            url.set(drivername="postgresql").render_as_string(hide_password=False), min_size=2, max_size=2
        ) as pool:
            actor, tenant, job, candidate, application, group, person = [uuid4() for _ in range(7)]
            async with pool.acquire() as db:
                await db.execute(
                    "INSERT INTO users(id,email,password_hash,role,is_active) "
                    "VALUES($1,'a@test','!','Admin',true),($2,'b@test','!','Candidate',true)",
                    actor,
                    person,
                )
                await db.execute("INSERT INTO companies(id,name,owner_id) VALUES($1,'A',$2)", tenant, actor)
                await db.execute("UPDATE users SET tenant_id=$1 WHERE id=$2", tenant, actor)
                await db.execute(
                    "INSERT INTO jobs(id,tenant_id,created_by,title,status) VALUES($1,$2,$3,'J','Active')",
                    job,
                    tenant,
                    actor,
                )
                await db.execute(
                    "INSERT INTO candidates(id,user_id,first_name,last_name) VALUES($1,$2,'x','y')", candidate, person
                )
                await db.execute(
                    "INSERT INTO applications(id,tenant_id,job_id,candidate_id,current_status) "
                    "VALUES($1,$2,$3,$4,'Rejected')",
                    application,
                    tenant,
                    job,
                    candidate,
                )
            barrier = asyncio.Barrier(2)

            async def write(create=False):
                async with pool.acquire() as db, db.transaction():
                    await db.execute("SET LOCAL ROLE ats_app")
                    await db.execute(
                        "SELECT set_config('app.scope','tenant',true),set_config('app.tenant_id',$1,true),"
                        "set_config('app.user_id',$2,true)",
                        str(tenant),
                        str(actor),
                    )
                    if create:
                        return await db.execute(
                            "INSERT INTO talent_pools(id,tenant_id,name,created_by) VALUES($1,$2,'A',$3)",
                            group,
                            tenant,
                            actor,
                        )
                    await barrier.wait()
                    sql = LEGACY_MEMBER.replace(":pool", "$1").replace(":candidate", "$2").replace(":application", "$3")
                    return await db.execute(sql, group, candidate, application)

            await write(True)
            results = await asyncio.gather(write(), write(), return_exceptions=True)
            assert results.count("INSERT 0 1") == 1, results
            assert sum(isinstance(x, asyncpg.UniqueViolationError) for x in results) == 1
            assert await pool.fetchval("SELECT count(*) FROM audit WHERE action='crm.talent_pool_members.INSERT'") == 1
    finally:
        await _run_on_maintenance_db(server, f'DROP DATABASE "{name}" WITH (FORCE)')

"""اجرای مستقل آزمون مرورگر فقط روی دیتابیس موقت محلی و Redis ویژه آزمون."""

import asyncio
import sys
import os
import subprocess
import secrets
import time
import tempfile
import socket
import tests.conftest  # noqa: F401
from sqlalchemy import select
from pathlib import Path
from tests.integration.test_talent_concurrency import sessions
from tests.integration.conftest import settings, TEST_PASSWORD, hash_password, make_url
from app.models import User, Company, Job, Candidate, Application, TalentPool
from sqlalchemy import text
from redis import Redis


async def run(tmp):
    url = os.getenv("TEST_DATABASE_URL") or settings.DATABASE_URL
    if make_url(url).host not in ["localhost", "127.0.0.1"]:
        raise RuntimeError("فقط پایگاه داده محلی")
    for port in (17653, 17654):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
    subprocess.run(
        ["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(tmp / "newbuild")],
        cwd="frontend",
        check=True,
        env={**os.environ, "VITE_API_BASE_URL": "http://127.0.0.1:17654/api/v1"},
    )
    gen = getattr(sessions, "__wrapped__")(url)
    session = await anext(gen)
    ps = []
    try:
        async with session.begin() as db:
            ph = hash_password(TEST_PASSWORD)
            users = {
                r: User(role=r, email=r.lower() + "@example.org", password_hash=ph)
                for r in ["Admin", "HR_Manager", "Finance", "Employee", "Candidate", "Interviewer"]
            }
            db.add_all(users.values())
            await db.flush()
            a = users["Admin"]
            org = Company(name="شرکت آزمایشی آبان", owner_id=a.id)
            db.add(org)
            await db.flush()
            for r, u in users.items():
                if r != "Candidate":
                    u.tenant_id = org.id
            await db.flush()
            for r in ["Finance", "Employee"]:
                await db.execute(
                    text("INSERT INTO referral_grants(tenant_id,user_id,capability,granted_by) VALUES(:t,:u,:c,:a)"),
                    dict(t=org.id, u=users[r].id, c=r.lower(), a=a.id),
                )
            j = Job(
                title="توسعه‌دهنده ارشد Backend", tenant_id=org.id, created_by=a.id, skills_required=["Python", "SQL"]
            )
            db.add(j)
            db.add(TalentPool(tenant_id=org.id, name="مهندسان نرم‌افزار", created_by=a.id))
            for i, n in enumerate(["رها", "مانی", "باران", "پرهام", "آرزو", "مهتاب", "سپهر", "سارا"]):
                u = (
                    users["Candidate"]
                    if not i
                    else User(role="Candidate", email=f"test{i}@example.org", password_hash=ph)
                )
                db.add(u)
                await db.flush()
                c = Candidate(user_id=u.id, first_name=n, last_name="آزمایشی")
                db.add(c)
                await db.flush()
                db.add(
                    Application(
                        tenant_id=org.id,
                        job_id=j.id,
                        candidate_id=c.id,
                        current_status=["Applied", "Applied", "Applied", "Rejected"][i % 4],
                    )
                )
            await db.flush()
            from app.models.talent import TalentPoolMember, CandidateTag, CandidateTagLink
            from datetime import datetime, timezone, timedelta

            pool = await db.scalar(select(TalentPool))
            db.add(TalentPool(tenant_id=org.id, name="طراحان محصول", created_by=a.id))
            tag = CandidateTag(tenant_id=org.id, name="پایتون", created_by=a.id)
            db.add(tag)
            await db.flush()
            now = datetime.now(timezone.utc)
            for start in range(0, 5000, 500):
                people = [
                    User(role="Candidate", email=f"person{i}@example.org", password_hash="!")
                    for i in range(start, start + 500)
                ]
                db.add_all(people)
                await db.flush()
                cs = [
                    Candidate(
                        user_id=u.id,
                        first_name=["نیلوفر", "رضا", "آرش", "سارا", "کیان", "رها", "مانی"][i % 7],
                        last_name=["کریمی", "رضایی", "هاشمی", "میرزایی", "احمدی", "صالحی", "راستگار", "صادقی"][i % 8],
                    )
                    for i, u in enumerate(people)
                ]
                db.add_all(cs)
                await db.flush()
                apps = [
                    Application(
                        tenant_id=org.id,
                        job_id=j.id,
                        candidate_id=c.id,
                        current_status=["Applied", "Screening", "Technical Interview", "HR Interview", "Rejected"][
                            i % 5
                        ],
                        score_ai=i % 99,
                    )
                    for i, c in enumerate(cs)
                ]
                db.add_all(apps)
                await db.flush()
                for i, x in enumerate(apps):
                    attrs = dict(tenant_id=org.id, candidate_id=x.candidate_id, application_id=x.id, added_by=a.id)
                    db.add(
                        TalentPoolMember(
                            **attrs,
                            pool_id=pool.id,
                            source=["manual", "referral", "linkedin"][i % 3],
                            added_at=now - timedelta(minutes=start + i),
                            consent_state="granted",
                            consent_granted_at=now - timedelta(days=5),
                            consent_expires_at=now + timedelta(days=30),
                            consent_version="test",
                        )
                    )
                    if i % 3 == 0:
                        db.add(CandidateTagLink(**attrs, tag_id=tag.id))
                await db.flush()
        env = dict(
            os.environ,
            DATABASE_URL=session.kw["bind"].url.render_as_string(hide_password=False),
            REDIS_URL="redis://127.0.0.1:17651/0",
            SMTP_HOST="127.0.0.1",
            SMTP_PORT="17652",
            SMTP_USERNAME="",
            SMTP_PASSWORD="",
            FRONTEND_ORIGIN="http://127.0.0.1:17653",
            SECRET_KEY=secrets.token_hex(32),
            ENVIRONMENT="development",
            GAPGPT_API_KEY="",
            CAMPAIGN_DELIVERY="false",
        )
        assert Redis.from_url(env["REDIS_URL"]).ping()
        ps.append(
            subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "17654"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
        ps.append(
            subprocess.Popen(
                [
                    "node",
                    "node_modules/vite/bin/vite.js",
                    "preview",
                    "--outDir",
                    str(tmp / "newbuild"),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "17653",
                    "--strictPort",
                ],
                cwd="frontend",
            )
        )
        for _ in range(120):
            if any(p.poll() is not None for p in ps):
                raise RuntimeError("سرویس آزمایش متوقف شد")
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", 17654)) == 0:
                    break
            time.sleep(0.5)
        else:
            raise RuntimeError("بک‌اند آماده نشد")
        subprocess.run(
            ["node", "frontend/e2e/pool-workspace.local.cjs"], input=TEST_PASSWORD.encode(), check=True, timeout=240
        )
    finally:
        for p in ps:
            p.terminate()
            p.wait()
        await gen.aclose()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory)))

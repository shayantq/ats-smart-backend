"""Opt-in real browser + RQ smoke. Requires disposable local Redis and Playwright."""

import asyncio
import email
import os
import queue
import re
import secrets
import socket
import socketserver
import subprocess
import sys
import threading
from email.policy import default
from pathlib import Path
from urllib.parse import urlsplit

import fitz
import httpx
import pytest
from redis import Redis
from sqlalchemy import text
from app.core.security import hash_password
from app.models import Company, Job, User
from tests.integration.test_talent_concurrency import sessions  # noqa:F401


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Mailbox(socketserver.StreamRequestHandler):
    """Loopback-only SMTP sink. Never persist messages or print verification links."""

    def handle(self):
        self.wfile.write(b"220 localhost\r\n")
        while line := self.rfile.readline():
            if line.startswith(b"quit") or line.startswith(b"QUIT"):
                self.wfile.write(b"221 bye\r\n")
                return
            if line.lower().startswith(b"data"):
                self.wfile.write(b"354 go\r\n")
                data = b"".join(iter(self.rfile.readline, b".\r\n"))
                mail = email.message_from_bytes(data, policy=default)
                for part in mail.walk():
                    if part.get_content_type() == "text/plain":
                        match = re.search(r"#ref-invite=([a-f0-9.]+)", part.get_content())
                        if match:
                            getattr(self.server, "tickets").put(match[1])
            self.wfile.write(b"250 OK\r\n")


@pytest.mark.skipif(os.getenv("RUN_REFERRAL_E2E") != "1", reason="dedicated browser infrastructure")
async def test_browser(sessions, tmp_path):  # noqa:F811
    redis_url = os.environ["TEST_CRM_REDIS_URL"]
    assert urlsplit(redis_url).hostname == "127.0.0.1" and Redis.from_url(redis_url).dbsize() == 0
    password = secrets.token_urlsafe(16)
    async with sessions.begin() as db:
        admin = User(email="admin@example.org", password_hash=hash_password(password), role="Admin")
        db.add(admin)
        await db.flush()
        org = Company(name="فناوری آفتاب", owner_id=admin.id)
        db.add(org)
        await db.flush()
        admin.tenant_id = org.id
        finance = User(
            email="finance@example.org", password_hash=hash_password(password), role="Finance", tenant_id=org.id
        )
        db.add(finance)
        await db.flush()
        await db.execute(
            text(
                """INSERT INTO referral_grants(tenant_id,user_id,capability,granted_by)
          VALUES(:t,:f,'finance',:a)"""
            ),
            dict(t=org.id, f=finance.id, a=admin.id),
        )
        db.add(
            Job(
                title="توسعه‌دهندهٔ بک‌اند",
                tenant_id=org.id,
                created_by=admin.id,
                department="تیم محصول",
                description=(
                    "در تیم محصول، مسئول طراحی و توسعهٔ سرویس‌های استخدام خواهید بود. "
                    "در کنار تیم طراحی و داده، روی بهبود تجربهٔ کارجویان و پایداری سرویس‌ها کار می‌کنید.\n\n"
                    "تجربهٔ ساخت API، نوشتن آزمون و بهینه‌سازی پرس‌وجوهای پایگاه داده برای این نقش مهم است."
                ),
                skills_required=["Python", "PostgreSQL", "FastAPI", "Redis"],
            )
        )
    cv = tmp_path / "synthetic.pdf"
    with fitz.open() as pdf:
        getattr(pdf, "new_page")().insert_text((50, 50), "Synthetic candidate")
        pdf.save(str(cv))
    api, ui = port(), port()
    mailbox = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Mailbox)
    tickets = queue.Queue()
    setattr(mailbox, "tickets", tickets)
    threading.Thread(target=mailbox.serve_forever, daemon=True).start()
    env = dict(
        os.environ,
        DATABASE_URL=sessions.kw["bind"].url.render_as_string(hide_password=False),
        REDIS_URL=redis_url,
        FRONTEND_ORIGIN=f"http://127.0.0.1:{ui}",
        SMTP_HOST="127.0.0.1",
        SMTP_PORT=str(mailbox.server_address[1]),
        SMTP_USERNAME="",
        SMTP_PASSWORD="",
        SMTP_USE_TLS="false",
        SMTP_FROM_EMAIL="no-reply@example.org",
        ENVIRONMENT="development",
        SECRET_KEY=secrets.token_hex(32),
    )
    frontend = Path("frontend").resolve()
    processes = []
    mail_url = ""
    container = None
    try:
        if os.getenv("REF_MAILPIT"):
            http_port = port()
            mail_url = f"http://127.0.0.1:{http_port}/api/v1"
            env["SMTP_PORT"] = str(port())
            if os.environ["REF_MAILPIT"] == "docker":
                container = subprocess.check_output(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "-d",
                        "-p",
                        f"127.0.0.1:{http_port}:8025",
                        "-p",
                        "127.0.0.1:" + env["SMTP_PORT"] + ":1025",
                        "axllent/mailpit:v1.31.6",
                        "--smtp-disable-rdns",
                    ],
                    text=True,
                ).strip()
            else:
                processes.append(
                    subprocess.Popen(
                        [
                            os.environ["REF_MAILPIT"],
                            "--listen",
                            f"127.0.0.1:{http_port}",
                            "--smtp",
                            "127.0.0.1:" + env["SMTP_PORT"],
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                )
        for command in (
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(api)],
            [sys.executable, "-m", "app.worker", "notifications"],
            [sys.executable, "-m", "app.worker", "notifications"],
        ):
            processes.append(subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        processes.append(
            subprocess.Popen(
                ["node", "node_modules/vite/bin/vite.js", "--host", "127.0.0.1", "--port", str(ui), "--strictPort"],
                cwd=frontend,
                env=dict(os.environ, VITE_API_BASE_URL=f"http://127.0.0.1:{api}/api/v1"),
                stdout=subprocess.DEVNULL,
            )
        )
        async with httpx.AsyncClient(trust_env=False) as http:
            for _ in range(90):
                assert all(p.poll() is None for p in processes)
                try:
                    result = await http.get(f"http://127.0.0.1:{api}/api/v1/jobs/")
                    assert result.status_code == 200
                    break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.35)
            else:
                pytest.fail("API did not start")
        browser = await asyncio.create_subprocess_exec(
            "node",
            "e2e/referral-flow.cjs",
            cwd=frontend,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            env=dict(os.environ, REF_UI=env["FRONTEND_ORIGIN"], REF_CV=str(cv)),
        )
        assert browser.stdin and browser.stdout
        try:
            browser.stdin.write((password + "\n").encode())
            used = set()
            while line := await asyncio.wait_for(browser.stdout.readline(), 120):
                if line.strip() == b"ticket":
                    if os.getenv("REF_MAILPIT"):
                        async with httpx.AsyncClient(trust_env=False) as mail:
                            async with asyncio.timeout(35):
                                while True:
                                    messages = (await mail.get(mail_url + "/messages")).json()["messages"]
                                    mid = next((m["ID"] for m in messages if m["ID"] not in used), None)
                                    if not mid:
                                        await asyncio.sleep(0.2)
                                        continue
                                    used.add(mid)
                                    body = (await mail.get(mail_url + "/message/" + mid)).json()["Text"]
                                    match = re.search(r"#ref-invite=([a-f0-9.]+)", body)
                                    if match:
                                        ticket = match.group(1)
                                        break
                    else:
                        ticket = await asyncio.to_thread(tickets.get, True, 35)
                    browser.stdin.write((ticket + "\n").encode())
                else:
                    print(line.decode().strip())
            assert await browser.wait() == 0
        finally:
            if browser.returncode is None:
                browser.kill()
                await browser.wait()
        async with asyncio.timeout(180):
            while True:
                async with sessions.begin() as check:
                    if await check.scalar(text("SELECT count(*) FROM referral_outbox WHERE outcome='sent'")) == 14:
                        break
                await asyncio.sleep(0.5)
        async with sessions.begin() as db:
            assert (
                await db.scalar(
                    text("SELECT count(*) FROM referral_requests WHERE state='accepted' AND delivery='sent'")
                )
                == 3
            )
            assert await db.scalar(text("SELECT count(*) FROM applications")) == 2
            assert await db.scalar(text("SELECT count(*) FROM referrals")) == 2
            assert await db.scalar(text("SELECT count(*) FROM referral_payments")) == 1
            assert await db.scalar(text("SELECT count(*) FROM referral_actions WHERE action='reconciled'")) == 1
            assert (
                await db.scalar(
                    text(
                        """SELECT count(*) FROM referral_rewards w
                JOIN referral_payments p ON p.tenant_id=w.tenant_id AND p.reward_id=w.id
                JOIN referrals f ON f.id=w.referral_id AND f.tenant_id=w.tenant_id
                JOIN applications a ON a.id=f.application_id AND a.tenant_id=f.tenant_id
                WHERE w.amount=1200000 AND w.currency='IRR' AND p.reference='TEST-REF-4231'
                 AND f.state='hired' AND a.current_status='Hired' AND w.state='paid'"""
                    )
                )
                == 1
            )
            assert await db.scalar(text("""SELECT count(*) FROM referral_decisions WHERE reason='verified'""")) == 2
            assert await db.scalar(text("SELECT count(*) FROM referral_reward_history")) == 4
            assert (
                await db.scalar(text("SELECT count(*) FROM notifications WHERE category='referral' AND is_read")) == 1
            )
            if os.getenv("REF_MAILPIT"):
                async with httpx.AsyncClient(trust_env=False) as mail:
                    messages = (await mail.get(mail_url + "/messages")).json()["messages"]
                    notices = [m for m in messages if m["Subject"] == "به‌روزرسانی معرفی کارکنان"]
                    assert len(notices) == 7 and all(n["To"][0]["Address"] == "employee@example.org" for n in notices)
                    notices.reverse()
                    content = (await mail.get(mail_url + "/message/" + notices[0]["ID"])).json()["Text"]
                    assert re.fullmatch(r"معرفی با شناسهٔ [a-f0-9]{8} به مرحلهٔ «ثبت درخواست» رسید\.", content.strip())
            assert await db.scalar(text("SELECT count(*) FROM referral_rewards WHERE state='paid'")) == 1
            assert (
                await db.scalar(
                    text("SELECT count(*) FROM referral_links WHERE clicks=3 AND registrations=1 AND applications=1")
                )
                == 1
            )
    finally:
        if container:
            subprocess.run(["docker", "stop", container], check=True, stdout=subprocess.DEVNULL)
        for p in processes:
            p.terminate()
            p.wait(timeout=12)
        mailbox.shutdown()
        mailbox.server_close()

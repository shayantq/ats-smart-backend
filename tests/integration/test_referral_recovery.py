"""Interrupt a disposable RQ worker at the SMTP handoff. No external SMTP."""

import asyncio
import os
import sys
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from redis import Redis
from rq import Queue
from app.tasks.referrals import dispatch_progress, run_progress
from tests.integration.test_referral_progress import linked  # noqa:F401
from tests.integration.test_referral_foundation import foundation, sessions  # noqa:F401


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("RUN_REFERRAL_RECOVERY") != "1", reason="requires disposable loopback Redis")
async def test_worker_exit(linked):  # noqa:F811
    factory, a, run, move = linked
    await move("Applied")
    url = os.environ["TEST_CRM_REDIS_URL"]
    assert urlsplit(url).hostname == "127.0.0.1"
    connection = Redis.from_url(url)
    assert connection.dbsize() == 0
    queue = Queue("referral-test-" + uuid4().hex, connection=connection)
    event = await run("SELECT id FROM referral_outbox WHERE channel='email'")

    async def execute():
        queue.enqueue(run_progress, str(a["t"]), str(a["e"]), str(event))
        worker = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            """
import os,sys
from redis import Redis
from app.worker import WindowsCompatibleWorker
from app.tasks import referrals
def interrupt(**kwargs):
    os._exit(73)
referrals.send_email=interrupt
worker=WindowsCompatibleWorker([sys.argv[1]], connection=Redis.from_url(os.environ['TEST_CRM_REDIS_URL']))
worker.work(burst=True,logging_level='WARNING')
""",
            queue.name,
            env=dict(os.environ, DATABASE_URL=factory.kw["bind"].url.render_as_string(hide_password=False)),
        )
        return await asyncio.wait_for(worker.wait(), 40)

    assert await execute() == 73
    assert await run("SELECT outcome FROM referral_outbox WHERE id=:i", i=event) == "sending"
    await run("UPDATE referral_outbox SET due_at=now()+interval '1 hour' WHERE channel='in_app'")
    await run("UPDATE referral_outbox SET due_at=now()-interval '1 second' WHERE channel='email'")
    assert await dispatch_progress(factory) == 0
    assert await execute() == 0
    assert await run("SELECT outcome FROM referral_outbox WHERE id=:i", i=event) == "uncertain"
    assert await run("SELECT attempts FROM referral_outbox WHERE id=:i", i=event) == 1

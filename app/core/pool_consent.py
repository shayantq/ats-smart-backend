"""گذارهای رضایت. فقط در تراکنش قفل‌شده و با شناسه‌های استخراج‌شده از پایگاه داده."""

import hashlib
import json
from datetime import timedelta

from sqlalchemy import text

ACTIVE = ("granted", "expiring")


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


async def locked(db, tenant, member):
    row = (
        (
            await db.execute(
                text(
                    """
        SELECT w.*,m.pool_id,m.candidate_id,m.consent_state,m.removed_at,m.added_at,
           m.consent_granted_at,m.consent_expires_at,m.consent_version,p.archived_at,
           u.email,u.id AS account,u.is_active AND u.anonymized_at IS NULL AND u.role='Candidate' AS eligible,
           co.name AS organization
        FROM pool_consent_work w JOIN talent_pool_members m ON (m.tenant_id,m.id)=(w.tenant_id,w.member_id)
        JOIN talent_pools p ON (p.tenant_id,p.id)=(m.tenant_id,m.pool_id)
        JOIN companies co ON co.id=m.tenant_id
        JOIN candidates c ON c.id=m.candidate_id JOIN users u ON u.id=c.user_id
        WHERE w.tenant_id=:t AND w.member_id=:m
        FOR UPDATE OF m,w,c FOR SHARE OF u,p
    """
                ),
                {"t": tenant, "m": member},
            )
        )
        .mappings()
        .one_or_none()
    )
    if not row:
        return None
    policy = await db.scalar(
        text("SELECT to_jsonb(p)-'tenant_id' FROM pool_retention p WHERE tenant_id=:t FOR SHARE"), {"t": tenant}
    )
    return dict(row, policy=policy, now=await db.scalar(text("SELECT clock_timestamp()")))


async def execute(db, r, sql, **params):
    return await db.execute(text(sql), dict(t=r["tenant_id"], m=r["member_id"], c=r["candidate_id"], **params))


async def event(db, r, name, **evidence):
    await execute(
        db,
        r,
        """INSERT INTO pool_consent_events(tenant_id,member_id,event,evidence)
        VALUES(:t,:m,:name,CAST(:data AS jsonb))""",
        name=name,
        data=json.dumps(evidence, default=str),
    )


async def state(db, r, value):
    await execute(
        db, r, "UPDATE talent_pool_members SET consent_state=:value WHERE tenant_id=:t AND id=:m", value=value
    )
    r["consent_state"] = value


async def schedule(db, r, due, reason=None):
    await execute(
        db,
        r,
        """UPDATE pool_consent_work SET due_at=:due,lease=NULL,reason=:reason
        WHERE tenant_id=:t AND member_id=:m""",
        due=due,
        reason=reason,
    )


async def close(db, r, kind):
    policy = r["accepted"] or r["offer"] or r["policy"]
    now = r["now"]
    end = r["consent_expires_at"] if r["consent_state"] in ACTIVE else r["deadline"]
    erase = (end or now) + timedelta(days=policy["grace_days"]) if policy and kind == "expired" else now
    await state(db, r, "expired" if kind == "removed" else kind)
    await execute(
        db,
        r,
        """UPDATE pool_consent_work SET erase_after=:erase,token_hash=NULL,exit_hash=NULL,
        offer=NULL,address_hash=NULL,exit_address=NULL WHERE tenant_id=:t AND member_id=:m""",
        erase=erase,
    )
    await event(db, r, kind)
    await event(db, r, "anonymization_scheduled", after=erase)
    await schedule(db, r, erase)


async def grant(db, r):
    policy = r["policy"]
    now = r["now"]
    end = now + timedelta(days=policy["duration_days"])
    renewal = r["consent_state"] in ACTIVE
    await execute(
        db,
        r,
        """UPDATE talent_pool_members SET consent_state='granted',consent_granted_at=:now,
        consent_expires_at=:end,consent_version=:version WHERE tenant_id=:t AND id=:m""",
        now=now,
        end=end,
        version=policy["version"],
    )
    await execute(
        db,
        r,
        """UPDATE pool_consent_work SET token_hash=NULL,accepted=offer,offer=NULL,address_hash=NULL,
        exit_until=:end,deadline=NULL,failures=0 WHERE tenant_id=:t AND member_id=:m""",
        end=end,
    )
    await event(
        db, r, "renewed" if renewal else "granted", policy=policy, granted_at=now, expires_at=end, method="email_post"
    )
    await schedule(db, r, end - timedelta(days=policy["lead_days"]))

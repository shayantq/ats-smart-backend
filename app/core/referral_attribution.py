"""Synchronous, tenant-bound attribution. The caller owns commit and the application."""

import hashlib
import re

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core import candidate_identity as identity
from app.core.crypto import _decrypt_stored, blind_index_token
from app.core.invitations import one
from app.core.referrals import POLICY, audit, available, issue, live_link, rows
from app.core.tenancy import system_scope

CODE = re.compile(r"[A-Za-z0-9_-]{22}")
WINDOW = text(
    """
 SELECT EXISTS(SELECT FROM applications a
   WHERE a.tenant_id=:t AND a.id<>:a AND a.candidate_id=ANY(CAST(:owners AS uuid[]))
   AND a.created_at>CAST(:at AS timestamptz)-interval '2160 hours')
 OR EXISTS(SELECT FROM referral_application_keys k
   WHERE k.tenant_id=:t AND k.application_id<>:a AND k.token=ANY(CAST(:keys AS text[]))
   AND k.created_at>CAST(:at AS timestamptz)-interval '2160 hours')
"""
)


def public_message(reason):
    if reason == "verified":
        return "معرفی معتبر ثبت شد."
    if reason == "verification_required":
        return "معرفی تأیید نشده است. درخواست شغلی مستقل ثبت شد."
    return "معرفی قابل اعمال نبود. درخواست شغلی مستقل ثبت شد." if reason else ""


async def registration(db, user, code, job_id=None, tenant_id=None):
    """Registration is not proof of mailbox possession. Defer counting until signed consent."""
    if user.role != "Candidate" or not code or not CODE.fullmatch(code):
        return
    async with system_scope(db):
        try:
            async with db.begin_nested():
                link = await live_link(db, code)
                if (job_id and link.job_id != job_id) or (tenant_id and link.tenant_id != tenant_id):
                    return
                rid = await issue(db, link.tenant_id, link.employee_id, "link", user.email, link.job_id, link.id)
                await db.execute(
                    text(
                        """UPDATE referral_requests SET registration_account=:u
                   WHERE tenant_id=:t AND id=:i AND state='pending' AND registration_account IS NULL"""
                    ),
                    dict(u=user.id, t=link.tenant_id, i=rid),
                )
        except HTTPException:
            return


def fingerprint(user, job, data):
    return upload_key(user, job, hashlib.sha256(data).hexdigest())


def upload_key(user, job, digest):
    return blind_index_token(f"resume:v1:{user}:{job}:{digest}")


def public_outcome(reason):
    if reason in ("verified", "verification_required"):
        return reason
    return "rejected" if reason else "independent"


async def replay(db, args):
    async with system_scope(db):
        old = await one(
            db,
            """SELECT x.application_id,x.fingerprint,a.current_status,d.reason,
             r.processing_state->>'error_code' AS failure
          FROM referral_replays x JOIN applications a ON a.id=x.application_id AND a.tenant_id=x.tenant_id
          JOIN resumes r ON r.id=a.resume_id AND r.tenant_id=a.tenant_id
          LEFT JOIN referral_decisions d ON d.application_id=a.id AND d.tenant_id=a.tenant_id
          WHERE x.tenant_id=:t AND x.job_id=:j AND x.candidate_id=:c AND x.nonce=:nonce""",
            **args,
        )
        if old and old.fingerprint != args["fp"]:
            raise HTTPException(409, "شناسهٔ ارسال قبلاً برای پروندهٔ دیگری استفاده شده است.")
        return old


async def contacts(db, t, c):
    person = await one(
        db,
        """SELECT u.id,u.email,u.data_consent_at,u.anonymized_at,u.is_active,c.phone
       FROM candidates c JOIN users u ON u.id=c.user_id WHERE c.id=:c AND u.role='Candidate' FOR SHARE""",
        c=c,
    )
    if not person or not person.is_active or person.anonymized_at:
        return None, {}
    return person, identity.tokens(t, dict(email=person.email, phone=_decrypt_stored(person.phone)))


async def employee_keys(db, t, employee):
    row = await one(
        db,
        """SELECT u.email,s.phone_key FROM users u LEFT JOIN referral_staff_identity s
      ON s.tenant_id=u.tenant_id AND s.employee_id=u.id WHERE u.tenant_id=:t AND u.id=:e""",
        t=t,
        e=employee,
    )
    if not row:
        return set()
    keys = set(identity.tokens(t, dict(email=row.email)))
    if row.phone_key:
        keys.add(row.phone_key)
    return keys


async def matching_keys(db, t, c, keys):
    # Flush the existing dirty queue under the same lock used by sourcing/merge.
    await identity.lock(db, t)
    await identity.sync_registered(db, t)
    await identity.sync_sourced(db, t)
    data = await rows(
        db,
        """WITH linked AS (
        SELECT k.token FROM candidate_keys k
        LEFT JOIN sourcing_imports i ON i.tenant_id=k.tenant_id AND i.id=k.origin_id
        WHERE k.tenant_id=:t AND k.registered AND k.owner_id=:c
         AND (i.id IS NULL OR (i.expires_at>now() AND i.state<>'erased'))
        UNION SELECT unnest(CAST(:keys AS text[]))
      ), owners AS (
        SELECT DISTINCT k.owner_id,k.registered FROM candidate_keys k JOIN linked USING(token)
        LEFT JOIN sourcing_imports i ON i.tenant_id=k.tenant_id AND i.id=k.origin_id
        WHERE k.tenant_id=:t AND (i.id IS NULL OR (i.expires_at>now() AND i.state<>'erased'))
      )
      SELECT k.owner_id,k.registered,k.token FROM candidate_keys k JOIN owners USING(owner_id,registered)
      LEFT JOIN sourcing_imports i ON i.tenant_id=k.tenant_id AND i.id=k.origin_id
      WHERE k.tenant_id=:t AND (i.id IS NULL OR (i.expires_at>now() AND i.state<>'erased'))""",
        t=t,
        c=c,
        keys=list(keys),
    )
    return data


async def decide(db, args, person, keys, code, sourced):
    t, c = args["t"], args["c"]
    intents = (
        await db.execute(
            text(
                """SELECT q.id,q.tenant_id,q.actor,q.job_id,q.link_id,q.answered_at,l.code,
        EXISTS(SELECT FROM referral_grants g WHERE g.tenant_id=q.tenant_id AND g.user_id=q.actor
          AND g.capability='employee' AND g.revoked_at IS NULL AND g.created_at<=q.created_at) AS continuous
        FROM referral_requests q LEFT JOIN referral_links l ON l.tenant_id=q.tenant_id AND l.id=q.link_id
        WHERE q.tenant_id=:t AND q.job_id=:j AND q.account=:u AND q.state='accepted'
          AND q.consent_version IS NOT NULL AND q.kind IN ('direct','link')
        ORDER BY q.answered_at,q.id"""
            ),
            args,
        )
    ).all()
    if not intents and not code:
        return None

    async def record(reason, q=None, rid=None):
        await db.execute(
            text(
                """INSERT INTO referral_decisions
          (tenant_id,job_id,candidate_id,application_id,request_id,referral_id,reason,competing,checked_at)
          VALUES(:t,:j,:c,:a,:q,:r,:reason,:competing,:at)"""
            ),
            dict(
                args,
                q=q.id if q else None,
                r=rid,
                reason=reason,
                competing=len(intents) > 1 or bool(code and q and q.code != code),
            ),
        )
        audit(db, t, args["u"], args["a"], "DECISION_" + reason)
        return reason

    if not person or not person.data_consent_at or "email" not in keys.values():
        return await record("consent")
    if not intents:
        valid = bool(code and CODE.fullmatch(code)) and await db.scalar(
            text(
                """SELECT true FROM referral_links
            WHERE tenant_id=:t AND job_id=:j AND code=:code AND revoked_at IS NULL
            AND (expires_at IS NULL OR expires_at>clock_timestamp())"""
            ),
            dict(args, code=code),
        )
        return await record("verification_required" if valid else "unavailable")
    evidence = await matching_keys(db, t, c, keys)
    owners = {c} | {x["owner_id"] for x in evidence if x["registered"]}
    external = {x["owner_id"] for x in evidence if not x["registered"]}
    known = set(keys) | {x["token"] for x in evidence}
    if await db.scalar(
        text(
            """SELECT true FROM referrals WHERE tenant_id=:t AND job_id=:j
       AND candidate_id=ANY(CAST(:owners AS uuid[])) LIMIT 1"""
        ),
        dict(args, owners=list(owners)),
    ):
        return await record("already_attributed")
    if await db.scalar(WINDOW, dict(args, owners=list(owners), keys=list(known))):
        return await record("prior_application")
    email_matches = {x["owner_id"] for x in evidence if not x["registered"] and keys.get(x["token"]) == "email"}
    if (
        len(owners) > 1
        or len(external) > 1
        or external - email_matches
        or (external and sourced and sourced not in external)
    ):
        return await record("identity_conflict")
    rejected = "unavailable"
    for q in intents:
        if not q.continuous or not await available(db, q):
            continue
        if q.actor == person.id or known.intersection(await employee_keys(db, t, q.actor)):
            rejected = "self"
            continue
        version = await db.scalar(
            text(
                f"""SELECT selected.version_id FROM jobs j CROSS JOIN LATERAL
          ({POLICY}) selected WHERE j.id=:j AND j.tenant_id=:t AND j.status='Active'"""
            ),
            args,
        )
        if not version:
            return await record("no_policy", q)
        try:
            async with db.begin_nested():
                rid = await db.scalar(
                    text(
                        """INSERT INTO referrals
                    (tenant_id,job_id,candidate_id,application_id,employee_id,link_id,version_id)
                    VALUES(:t,:j,:c,:a,:e,:l,:v) ON CONFLICT DO NOTHING RETURNING id"""
                    ),
                    dict(args, e=q.actor, l=q.link_id, v=version),
                )
                return await record("verified" if rid else "already_attributed", q, rid)
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) not in ("P0001", "23505", "23514", "23503"):
                raise
            return await record("conflict", q)
    return await record(rejected)


async def attribute(db, application, user_id, code=None, sourced=None, receipt=None):
    """Call after flush, before commit. No Redis or worker owns financial attribution."""
    t, j, c = application.tenant_id, application.job_id, application.candidate_id
    args = dict(t=t, j=j, c=c, u=user_id, a=application.id, at=application.created_at)
    async with system_scope(db):
        async with db.begin_nested():
            person, keys = await contacts(db, t, c)
            if not person or person.id != user_id:
                raise HTTPException(403, "مالک درخواست معتبر نیست.")
            for key in sorted(keys):
                await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"), {"k": "ref:" + key})
            await db.execute(
                text(
                    """INSERT INTO referral_application_keys
              (tenant_id,job_id,candidate_id,application_id,token,created_at)
              SELECT :t,:j,:c,:a,unnest(CAST(:keys AS text[])),:at ON CONFLICT DO NOTHING"""
                ),
                dict(args, keys=list(keys)),
            )
            reason = await decide(db, args, person, keys, code, sourced)
            if receipt and (reason or receipt["explicit"]):
                await db.execute(
                    text(
                        """INSERT INTO referral_replays
                   (tenant_id,job_id,candidate_id,application_id,nonce,fingerprint) VALUES(:t,:j,:c,:a,:nonce,:fp)"""
                    ),
                    dict(args, **receipt),
                )
            return reason

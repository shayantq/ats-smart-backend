"""Scoped reads and verification contracts for referrals. Never accept actor or tenant from a form."""

import hmac
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.crypto import blind_index_token, decrypt_text, encrypt_text
from app.core.invitations import one
from app.core.tenancy import system_scope
from app.models import Audit

MANAGERS = ("Admin", "HR_Manager")
STAFF = (*MANAGERS, "Interviewer", "Employee", "Finance")
INVALID = "پیوند نامعتبر، استفاده‌شده یا منقضی است."
CONFLICT = "اطلاعات تغییر کرده یا قبلاً ثبت شده است. فهرست را تازه کنید."


def require(ok, detail="دسترسی مجاز نیست.", status=403):
    if not ok:
        raise HTTPException(status, detail)


@asynccontextmanager
async def transaction(db):
    async with system_scope(db):
        try:
            yield
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(409, CONFLICT) from None
        except Exception:
            await db.rollback()
            raise


async def staff(db, user, roles=STAFF, cap=None):
    require(user.role in roles and user.tenant_id)
    row = await one(
        db,
        """SELECT role FROM users WHERE id=:u AND tenant_id=:t AND is_active
        AND anonymized_at IS NULL FOR SHARE""",
        u=user.id,
        t=user.tenant_id,
    )
    require(row and row.role == user.role)
    if cap:
        require(
            await one(
                db,
                """SELECT id FROM referral_grants WHERE tenant_id=:t AND user_id=:u
            AND capability=:cap AND revoked_at IS NULL FOR SHARE""",
                t=user.tenant_id,
                u=user.id,
                cap=cap,
            )
        )
    return dict(t=user.tenant_id, u=user.id)


def audit(db, t, u, resource, action):
    # ck_system_crm requires a scoped CRM action for unauthenticated decisions.
    db.add(Audit(tenant_id=t, user_id=u, resource_id=resource, action="crm.referral." + action.lower()))


async def rows(db, sql, **args):
    return [dict(row) for row in (await db.execute(text(sql), args)).mappings()]


POLICY = """SELECT p.id,v.id AS version_id,v.version,v.amount::text AS amount,v.currency,v.probation_days
 FROM referral_policies p JOIN LATERAL (
 SELECT * FROM referral_policy_versions WHERE tenant_id=p.tenant_id AND policy_id=p.id
 ORDER BY version DESC LIMIT 1) v ON true
 WHERE p.tenant_id=j.tenant_id AND p.retired_at IS NULL AND (p.job_id IS NULL OR p.job_id=j.id)
 AND (p.seniority IS NULL OR p.seniority=lower(btrim(j.required_seniority)))
 ORDER BY (p.job_id IS NOT NULL) DESC,(p.seniority IS NOT NULL) DESC LIMIT 1"""


async def active_job(db, t, j):
    job = await one(db, "SELECT title FROM jobs WHERE tenant_id=:t AND id=:j AND status='Active' FOR SHARE", t=t, j=j)
    require(job, "فرصت شغلی فعال یافت نشد.", 404)
    return job


async def live_link(db, code):
    link = await one(
        db,
        """SELECT l.id,l.tenant_id,l.employee_id,l.job_id,j.title,c.name,l.expires_at,
        j.description,j.department,j.skills_required
      FROM referral_links l JOIN jobs j ON j.id=l.job_id AND j.tenant_id=l.tenant_id
      JOIN companies c ON c.id=l.tenant_id JOIN users u ON u.id=l.employee_id AND u.tenant_id=l.tenant_id
      JOIN referral_grants g ON g.user_id=u.id AND g.tenant_id=l.tenant_id
      WHERE l.code=:code AND l.revoked_at IS NULL AND (l.expires_at IS NULL OR l.expires_at>clock_timestamp())
      AND g.capability='employee' AND g.revoked_at IS NULL AND u.is_active AND u.anonymized_at IS NULL
      AND u.role IN ('Admin','HR_Manager','Employee','Finance','Interviewer') AND j.status='Active'
      FOR SHARE OF g,u,j FOR NO KEY UPDATE OF l""",
        code=code,
    )
    require(link, INVALID, 404)
    return link


def signature(row):
    return (
        row.id.hex
        + "."
        + blind_index_token(
            f"referral.1:{row.id}:{row.tenant_id}:{row.kind}:{row.address}:{row.actor}:"
            f"{row.job_id}:{row.link_id}:{int(row.expires_at.timestamp())}"
        )
    )


async def issue(db, t, u, kind, email, job=None, link=None, resume=None, details=None):
    email = str(email).strip().lower()
    address = blind_index_token(f"referral-address:{t}:{email}")
    args = dict(t=t, u=u, k=kind, j=job, l=link, a=address)
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": f"referral:{t}:{address}"})
    await db.execute(
        text(
            """UPDATE referral_requests SET state='expired',resume=NULL,direct_details=NULL,email=NULL,address=NULL
       WHERE tenant_id=:t AND address=:a AND state='pending' AND expires_at<=now()"""
        ),
        args,
    )
    old = await one(
        db,
        """SELECT id,actor,kind,link_id,resume,direct_details FROM referral_requests WHERE tenant_id=:t AND address=:a
       AND state='pending' AND job_id IS NOT DISTINCT FROM CAST(:j AS uuid)
       AND (job_id IS NULL OR (actor=:u AND kind=:k)) LIMIT 1 FOR UPDATE""",
        **args,
    )
    if old:
        require(old.actor == u and old.kind == kind and old.link_id == link, CONFLICT, 409)
        if details is not None:
            require(
                old.direct_details and decrypt_text(old.direct_details) == details,
                "اطلاعات دعوت قبلی متفاوت است. ابتدا سوابق معرفی را بررسی کنید.",
                409,
            )
        if resume is not None:
            require(
                old.resume and decrypt_text(old.resume) == decrypt_text(resume),
                "دعوت قبلی با رزومهٔ دیگری در انتظار است. برای تغییر فایل ابتدا دعوت قبلی را لغو کنید.",
                409,
            )
        return old.id
    count = await db.scalar(
        text(
            """SELECT count(*) FROM referral_requests WHERE tenant_id=:t
        AND address=:a AND created_at>now()-interval '1 day'"""
        ),
        args,
    )
    require(count < 5, "تعداد دعوت‌ها بیش از حد مجاز است.", 429)
    rid = await db.scalar(
        text(
            """INSERT INTO referral_requests(tenant_id,actor,kind,job_id,link_id,address,email,resume,
        direct_details,created_at)
        VALUES(:t,:u,:k,:j,:l,:a,:email,:resume,:details,clock_timestamp()) RETURNING id"""
        ),
        dict(args, email=encrypt_text(email), resume=resume, details=encrypt_text(details) if details else None),
    )
    audit(db, t, u, rid, "REQUEST_" + kind.upper())
    return rid


async def available(db, row):
    user = await one(
        db,
        """SELECT role FROM users WHERE id=:u AND tenant_id=:t AND is_active
        AND anonymized_at IS NULL FOR SHARE""",
        u=row.actor,
        t=row.tenant_id,
    )
    if not user or user.role not in STAFF:
        return False
    if row.job_id is None:
        return user.role == "Admin"
    return (
        bool(
            await one(
                db,
                """SELECT j.id FROM jobs j JOIN referral_grants g ON g.tenant_id=j.tenant_id
        WHERE j.tenant_id=:t AND j.id=:j AND j.status='Active' AND g.user_id=:u AND g.capability='employee'
        AND g.revoked_at IS NULL FOR SHARE""",
                t=row.tenant_id,
                j=row.job_id,
                u=row.actor,
            )
        )
        and (
            not row.link_id
            or bool(
                await one(
                    db,
                    """SELECT id FROM referral_links WHERE id=:l AND tenant_id=:t
          AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>clock_timestamp()) FOR UPDATE""",
                    l=row.link_id,
                    t=row.tenant_id,
                )
            )
        )
    )


async def resolve(db, token):
    try:
        rid = UUID(hex=token.split(".")[0])
    except ValueError:
        raise HTTPException(404, INVALID) from None
    row = await one(
        db,
        """SELECT r.*,c.name,j.title FROM referral_requests r JOIN companies c ON c.id=r.tenant_id
        LEFT JOIN jobs j ON j.tenant_id=r.tenant_id AND j.id=r.job_id
        WHERE r.id=:id AND r.state='pending' AND r.expires_at>clock_timestamp()""",
        id=rid,
    )
    require(row and token.isascii() and hmac.compare_digest(token, signature(row)), INVALID, 404)
    # Upload and fast-track lock the candidate before locking the employee link.
    # Never wait on that account while holding the same link in review/answer.
    if row.job_id:
        await db.execute(
            text("SELECT id FROM users WHERE lower(email)=:email AND role='Candidate' ORDER BY id LIMIT 2 FOR SHARE"),
            dict(email=decrypt_text(row.email)),
        )
    # Lock permissions and link before the request, in the same order as revocation.
    require(await available(db, row), INVALID, 404)
    require(
        await one(
            db,
            """SELECT id FROM referral_requests WHERE id=:id AND tenant_id=:t
        AND state='pending' AND expires_at>clock_timestamp() AND address=:a FOR UPDATE""",
            id=rid,
            t=row.tenant_id,
            a=row.address,
        ),
        INVALID,
        404,
    )
    return row


async def consented_request(db, tenant, account, job, request_id):
    """Internal handoff only. A consented lead does not establish financial attribution."""
    return await one(
        db,
        """SELECT id,actor,link_id,job_id,answered_at,consent_version
       FROM referral_requests WHERE id=:id AND tenant_id=:t AND job_id=:j AND account=:u
       AND state='accepted' AND consent_version IS NOT NULL FOR UPDATE""",
        id=request_id,
        t=tenant,
        j=job,
        u=account,
    )

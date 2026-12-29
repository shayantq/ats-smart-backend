"""Employee referrals, scoped management and consent-bound intake."""

import asyncio
import base64
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, EmailStr, Field, SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_text, encrypt_text
from app.core.candidate_identity import tokens
from app.core.deps import get_session_user
from app.core.invitations import one
from app.core.limiter import limiter
from app.core.linkedin_parser import read_pdf
from app.core.privacy import PRIVACY_NOTICE_VERSION
from app.core.referrals import (
    CONFLICT,
    INVALID,
    MANAGERS,
    POLICY,
    active_job,
    audit,
    issue,
    live_link,
    require,
    resolve,
    rows,
    staff,
    transaction,
)
from app.core.security import hash_password_async, verify_login_password_async
from app.db.session import get_db
from app.models import User
from app.models.referrals import referral_code


def private(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/referrals", tags=["referrals"], dependencies=[Depends(private)])
DB = Annotated[AsyncSession, Depends(get_db)]
Actor = Annotated[User, Depends(get_session_user)]


class JobLink(BaseModel):
    job_id: UUID


class PublicCode(BaseModel):
    code: str = Field(pattern=r"^[a-zA-Z0-9_-]{22}$")


class Signup(PublicCode):
    email: EmailStr


class Invitation(BaseModel):
    email: EmailStr
    role: Literal["Employee", "Finance"]


class Grant(BaseModel):
    user_id: UUID
    capability: Literal["employee", "finance"]
    enabled: bool


class Terms(BaseModel):
    amount: Decimal = Field(gt=0, lt=10**18, decimal_places=4)
    currency: str = Field(pattern="^[A-Z]{3}$")
    probation_days: int = Field(ge=0, le=36500)


class Policy(Terms):
    job_id: UUID | None = None
    seniority: str | None = Field(default=None, max_length=50)


class Revision(Terms):
    version: int = Field(ge=1)


class Ticket(BaseModel):
    token: str = Field(max_length=180)


class Answer(Ticket):
    accept: bool
    consent: bool = False
    create_account: bool = False
    password: SecretStr | None = None


@router.get("/me/")
async def dashboard(db: DB, user: Actor, offset: int = 0):
    require(offset >= 0, "صفحه نامعتبر است.", 422)
    async with transaction(db):
        args = await staff(db, user)
        caps = list(
            await db.scalars(
                text("SELECT capability FROM referral_grants WHERE tenant_id=:t AND user_id=:u AND revoked_at IS NULL"),
                args,
            )
        )
        history = (
            await rows(
                db,
                """SELECT x.id,x.created_at,x.state,j.title,x.kind,x.delivery,
          (SELECT jsonb_agg(jsonb_build_object('id',n.id,'content',n.content,'is_read',n.is_read,
            'created_at',n.created_at) ORDER BY m.seq DESC)
           FROM referral_stream m JOIN referral_outbox o ON o.event_id=m.event_id AND o.tenant_id=m.tenant_id
           JOIN notifications n ON n.id=o.id AND n.user_id=:u AND n.category='referral'
           WHERE m.tenant_id=:t AND m.referral_id=x.id AND o.channel='in_app') AS notices FROM (
          SELECT id,tenant_id,job_id,created_at,state,kind,delivery FROM referral_requests
          WHERE tenant_id=:t AND actor=:u AND kind='direct'
          UNION ALL SELECT id,tenant_id,job_id,created_at,state,'referral',NULL FROM referrals
          WHERE tenant_id=:t AND employee_id=:u) x JOIN jobs j ON j.id=x.job_id AND j.tenant_id=x.tenant_id
          ORDER BY x.created_at DESC,x.id LIMIT 51 OFFSET :off""",
                **args,
                off=offset,
            )
            if "employee" in caps
            else []
        )
        rewards = (
            await rows(
                db,
                """SELECT id,employee_id,amount::text AS amount,currency,state,hired_at,due_at
          FROM referral_rewards WHERE tenant_id=:t AND (employee_id=:u OR :finance)
          ORDER BY created_at DESC,id LIMIT 51 OFFSET :off""",
                **args,
                finance="finance" in caps,
                off=offset,
            )
            if caps
            else []
        )
        return dict(
            capabilities=caps,
            history=history[:50],
            rewards=rewards[:50],
            history_more=len(history) > 50,
            rewards_more=len(rewards) > 50,
        )


@router.put("/notices/{notice}/read/")
async def read_notice(notice: UUID, db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user, cap="employee")
        found = await db.scalar(
            text(
                """UPDATE notifications n SET is_read=true FROM referral_outbox o
          JOIN referral_stream m ON m.tenant_id=o.tenant_id AND m.event_id=o.event_id
          JOIN referrals r ON r.tenant_id=m.tenant_id AND r.id=m.referral_id
          WHERE o.tenant_id=:t AND o.channel='in_app' AND r.employee_id=:u
          AND n.id=o.id AND n.user_id=:u AND n.category='referral' AND n.id=:i RETURNING n.id"""
            ),
            dict(args, i=notice),
        )
        require(found, "اعلان یافت نشد.", 404)
        return {"read": True}


@router.get("/jobs/")
async def jobs(db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user)
        if user.role not in MANAGERS:
            await staff(db, user, cap="employee")
        return await rows(
            db,
            f"""SELECT j.id,j.title,j.required_seniority,p.amount,p.currency,p.probation_days
        FROM jobs j LEFT JOIN LATERAL ({POLICY}) p ON true
        WHERE j.tenant_id=:t AND j.status='Active' ORDER BY j.created_at DESC,j.id""",
            **args,
        )


@router.get("/links/")
async def links(db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user, cap="employee")
        return await rows(
            db,
            """SELECT l.id,l.code,l.job_id,j.title,l.clicks,l.registrations,l.applications,l.created_at,
           l.revoked_at IS NULL AND (l.expires_at IS NULL OR l.expires_at>now()) AND j.status='Active' AS active
           FROM referral_links l JOIN jobs j ON j.id=l.job_id AND j.tenant_id=l.tenant_id
           WHERE l.tenant_id=:t AND l.employee_id=:u ORDER BY l.created_at DESC""",
            **args,
        )


@router.post("/links/")
async def generate_link(body: JobLink, db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user, cap="employee")
        await active_job(db, args["t"], body.job_id)
        args.update(j=body.job_id, code=referral_code())
        await db.execute(
            text(
                """UPDATE referral_links SET revoked_at=clock_timestamp()
          WHERE tenant_id=:t AND employee_id=:u AND job_id=:j AND revoked_at IS NULL AND expires_at<=now()"""
            ),
            args,
        )
        row = await one(
            db,
            """INSERT INTO referral_links(tenant_id,employee_id,job_id,code) VALUES(:t,:u,:j,:code)
          ON CONFLICT DO NOTHING RETURNING id,code""",
            **args,
        )
        if row:
            audit(db, args["t"], user.id, row.id, "LINK")
        else:
            row = await one(
                db,
                """SELECT id,code FROM referral_links WHERE tenant_id=:t AND employee_id=:u
                   AND job_id=:j AND revoked_at IS NULL""",
                **args,
            )
        require(row, CONFLICT, 409)
        return dict(row._mapping)


@router.delete("/links/{link_id}/")
async def revoke(link_id: UUID, db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user, cap="employee")
        rid = await db.scalar(
            text(
                """UPDATE referral_links SET revoked_at=clock_timestamp() WHERE tenant_id=:t
           AND id=:id AND employee_id=:u AND revoked_at IS NULL RETURNING id"""
            ),
            dict(args, id=link_id),
        )
        require(rid, INVALID, 404)
        await db.execute(
            text(
                """UPDATE referral_requests SET state='revoked',resume=NULL,email=NULL,address=NULL
              WHERE tenant_id=:t AND actor=:u AND link_id=:id AND state='pending'"""
            ),
            dict(args, id=rid),
        )
        audit(db, user.tenant_id, user.id, rid, "REVOKE_LINK")
        return {"revoked": True}


class VerifiedPhone(BaseModel):
    phone: str = Field(max_length=42)
    attested: Literal[True]


@router.put("/staff/{employee}/phone/")
async def attest_phone(employee: UUID, body: VerifiedPhone, db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user, ("Admin",))
        require(user.id != employee)
        require(
            await one(
                db,
                """SELECT id FROM users WHERE tenant_id=:t AND id=:e AND is_active
            AND role IN ('Employee','Admin','HR_Manager','Finance','Interviewer') FOR UPDATE""",
                e=employee,
                **args,
            ),
            "همکار یافت نشد.",
            404,
        )
        key = next(iter(tokens(user.tenant_id, dict(phone=body.phone))), None)
        require(key, "شمارهٔ تلفن معتبر نیست.", 422)
        await db.execute(
            text(
                """INSERT INTO referral_staff_identity(tenant_id,employee_id,phone_key,verified_by)
            VALUES(:t,:e,:k,:u) ON CONFLICT(tenant_id,employee_id) DO UPDATE SET phone_key=excluded.phone_key,
            verified_by=excluded.verified_by,verified_at=clock_timestamp()"""
            ),
            dict(args, e=employee, k=key),
        )
        audit(db, user.tenant_id, user.id, employee, "PHONE_ATTESTED")
        return {"verified": True}


@router.get("/decisions/")
async def decisions(db: DB, user: Actor, offset: int = 0):
    require(offset >= 0, "صفحه نامعتبر است.", 422)
    async with transaction(db):
        args = await staff(db, user, MANAGERS)
        result = await rows(
            db,
            """SELECT d.application_id,d.checked_at,d.reason,d.competing,j.title,r.state,
            (SELECT jsonb_agg(jsonb_build_object('stage',m.stage,'email',o.outcome,'at',h.changed_at)
               ORDER BY m.seq DESC) FROM referral_milestones m JOIN referral_outbox o
               ON o.tenant_id=m.tenant_id AND o.event_id=m.event_id AND o.channel='email'
               JOIN status_history h ON h.id=m.history_id AND h.tenant_id=m.tenant_id
               WHERE m.tenant_id=d.tenant_id AND m.referral_id=r.id) AS milestones
            FROM referral_decisions d JOIN jobs j ON j.id=d.job_id AND j.tenant_id=d.tenant_id
            LEFT JOIN referrals r ON r.id=d.referral_id AND r.tenant_id=d.tenant_id
            WHERE d.tenant_id=:t ORDER BY d.checked_at DESC,d.application_id LIMIT 51 OFFSET :off""",
            **args,
            off=offset,
        )
        audit(db, user.tenant_id, user.id, user.tenant_id, "DECISIONS_READ")
        return dict(items=result[:50], more=len(result) > 50)


@router.get("/confirmed/")
async def confirmed(db: DB, user: Actor):
    require(user.role == "Candidate" and not user.tenant_id)
    async with transaction(db):
        return await rows(
            db,
            """SELECT DISTINCT q.job_id FROM referral_requests q
          JOIN users u ON u.id=q.account AND u.is_active AND u.role='Candidate' AND u.data_consent_at IS NOT NULL
          JOIN jobs j ON j.id=q.job_id AND j.tenant_id=q.tenant_id AND j.status='Active'
          JOIN referral_grants g ON g.tenant_id=q.tenant_id AND g.user_id=q.actor AND g.capability='employee'
             AND g.revoked_at IS NULL AND g.created_at<=q.created_at
          LEFT JOIN referral_links l ON l.id=q.link_id AND l.tenant_id=q.tenant_id
          WHERE q.account=:u AND q.state='accepted' AND q.kind IN ('link','direct')
          AND (q.link_id IS NULL OR (l.revoked_at IS NULL AND (l.expires_at IS NULL OR l.expires_at>now())))""",
            u=user.id,
        )


async def publish(db, user, pid, body, number):
    vid = await db.scalar(
        text(
            """INSERT INTO referral_policy_versions
            (tenant_id,policy_id,version,created_by,amount,currency,probation_days)
          VALUES(:t,:p,:n,:u,:a,:c,:d) RETURNING id"""
        ),
        dict(t=user.tenant_id, p=pid, n=number, u=user.id, a=body.amount, c=body.currency, d=body.probation_days),
    )
    audit(db, user.tenant_id, user.id, vid, "POLICY_VERSION")
    return dict(id=pid, version=number)


@router.get("/policies/")
async def policies(db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user, MANAGERS)
        return await rows(
            db,
            """SELECT p.id,p.job_id,j.title,p.seniority,p.retired_at,v.version,v.amount::text AS amount,
           v.currency,v.probation_days,v.created_at FROM referral_policies p JOIN referral_policy_versions v
           ON v.tenant_id=p.tenant_id AND v.policy_id=p.id LEFT JOIN jobs j ON j.tenant_id=p.tenant_id AND j.id=p.job_id
           WHERE p.tenant_id=:t ORDER BY p.created_at DESC,p.id,v.version DESC""",
            **args,
        )


@router.post("/policies/", status_code=201)
async def create_policy(body: Policy, db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user, MANAGERS)
        if body.job_id:
            await active_job(db, user.tenant_id, body.job_id)
        pid = await db.scalar(
            text(
                """INSERT INTO referral_policies(tenant_id,job_id,seniority,created_by)
            VALUES(:t,:j,:level,:u) RETURNING id"""
            ),
            dict(args, j=body.job_id, level=(body.seniority or "").strip().lower() or None),
        )
        return await publish(db, user, pid, body, 1)


async def current(db, user, pid, version):
    args = await staff(db, user, MANAGERS)
    require(
        await one(
            db,
            """SELECT id FROM referral_policies WHERE tenant_id=:t AND id=:p
        AND retired_at IS NULL FOR UPDATE""",
            p=pid,
            **args,
        ),
        "سیاست فعال یافت نشد.",
        404,
    )
    latest = await db.scalar(
        text("SELECT max(version) FROM referral_policy_versions WHERE tenant_id=:t AND policy_id=:p"), dict(args, p=pid)
    )
    require(latest == version, CONFLICT, 409)


@router.patch("/policies/{pid}/")
async def revise(pid: UUID, body: Revision, db: DB, user: Actor):
    async with transaction(db):
        await current(db, user, pid, body.version)
        return await publish(db, user, pid, body, body.version + 1)


@router.delete("/policies/{pid}/")
async def retire(pid: UUID, version: int, db: DB, user: Actor):
    async with transaction(db):
        await current(db, user, pid, version)
        await db.execute(
            text("UPDATE referral_policies SET retired_by=:u WHERE tenant_id=:t AND id=:p"),
            dict(u=user.id, t=user.tenant_id, p=pid),
        )
        audit(db, user.tenant_id, user.id, pid, "RETIRE")
        return {"retired": True}


async def account_for(db, row):
    email = decrypt_text(row.email)
    found = await rows(
        db,
        """SELECT id,email,role,password_hash,is_active,anonymized_at,data_consent_at FROM users
          WHERE lower(email)=:email LIMIT 2 FOR SHARE""",
        email=email,
    )
    require(len(found) <= 1, CONFLICT, 409)
    return email, found[0] if found else None


@router.post("/review/")
@limiter.limit("30/minute")
async def review(request: Request, body: Ticket, db: DB):
    async with transaction(db):
        row = await resolve(db, body.token)
        email, account = await account_for(db, row)
        return dict(
            company=row.name,
            title=row.title,
            kind=row.kind,
            existing=bool(account),
            resume=bool(row.resume),
            email=email,
        )


@router.post("/answer/")
@limiter.limit("8/minute")
async def answer(request: Request, body: Answer, db: DB):
    async with transaction(db):
        row = await resolve(db, body.token)
        args = dict(id=row.id, t=row.tenant_id)
        if not body.accept:
            await db.execute(
                text(
                    """UPDATE referral_requests SET state='declined',answered_at=clock_timestamp(),
              email=NULL,address=NULL,resume=NULL WHERE tenant_id=:t AND id=:id"""
                ),
                args,
            )
            audit(db, row.tenant_id, None, row.id, "DECLINED")
            return {"accepted": False}
        require(body.consent and body.password, "رضایت و رمز عبور الزامی است.", 422)
        email, account = await account_for(db, row)
        password = body.password.get_secret_value() if body.password else ""
        if account:
            require(
                not body.create_account
                and row.job_id
                and account["role"] == "Candidate"
                and account["is_active"]
                and not account["anonymized_at"]
                and account["data_consent_at"],
                "حساب برای این دعوت قابل استفاده نیست.",
                409,
            )
            require(await verify_login_password_async(password, account["password_hash"]), "رمز عبور نادرست است.")
            uid = account["id"]
        else:
            require(
                body.create_account and len(password) >= 8 and len(password.encode()) <= 72,
                "ساخت حساب را تأیید و رمز حداقل ۸ کاراکتری با حداکثر ۷۲ بایت وارد کنید.",
                422,
            )
            owner = User(
                email=email,
                password_hash=await hash_password_async(password),
                role="Candidate" if row.job_id else row.kind,
                tenant_id=None if row.job_id else row.tenant_id,
                data_consent_version=PRIVACY_NOTICE_VERSION,
                data_consent_at=datetime.now(timezone.utc),
            )
            db.add(owner)
            await db.flush()
            uid = owner.id
            if not row.job_id:
                await db.execute(
                    text(
                        """INSERT INTO referral_grants(tenant_id,user_id,capability,granted_by)
                    VALUES(:t,:uid,:cap,:actor)"""
                    ),
                    dict(args, uid=uid, cap=row.kind.lower(), actor=row.actor),
                )
        changed = await db.scalar(
            text(
                """UPDATE referral_requests SET state='accepted',account=:uid,registered=:new,
            consent_version=:v,answered_at=clock_timestamp(),email=NULL,address=NULL
            WHERE tenant_id=:t AND id=:id AND state='pending' AND expires_at>clock_timestamp() RETURNING id"""
            ),
            dict(args, uid=uid, new=not account or row.registration_account == uid, v=PRIVACY_NOTICE_VERSION),
        )
        require(changed, INVALID, 409)
        audit(db, row.tenant_id, uid, row.id, "ACCEPTED")
        return {"accepted": True, "registered": not account or row.registration_account == uid}


@router.post("/visit/")
@limiter.limit("60/minute")
async def visit(request: Request, body: PublicCode, db: DB):
    async with transaction(db):
        link = await live_link(db, body.code)
        require(
            await db.scalar(
                text(
                    """UPDATE referral_links SET clicks=clicks+1
          WHERE id=:id AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>clock_timestamp()) RETURNING id"""
                ),
                {"id": link.id},
            ),
            INVALID,
            404,
        )
        return dict(title=link.title, company=link.name, job_id=link.job_id)


@router.post("/signup/", status_code=202)
@limiter.limit("6/minute")
async def signup(request: Request, body: Signup, db: DB):
    async with transaction(db):
        link = await live_link(db, body.code)
        await issue(db, link.tenant_id, link.employee_id, "link", body.email, link.job_id, link.id)
        return {"queued": True}


@router.post("/submit/", status_code=202)
@limiter.limit("12/minute")
async def submit(
    request: Request,
    db: DB,
    user: Actor,
    job_id: UUID = Form(...),
    email: EmailStr = Form(...),
    permission: bool = Form(...),
    resume: UploadFile | None = File(None),
):
    require(permission, "اجازهٔ کارجو برای ارسال اطلاعات الزامی است.", 422)
    async with transaction(db):
        await staff(db, user, cap="employee")
        await active_job(db, user.tenant_id, job_id)
    blob = None
    if resume:
        content = await resume.read(3 * 1024 * 1024 + 1)
        require(len(content) <= 3 * 1024 * 1024, "حداکثر حجم رزومه ۳ مگابایت است.", 413)
        require(
            resume.content_type == "application/pdf"
            and content.startswith(b"%PDF-")
            and content.rstrip().endswith(b"%%EOF"),
            "فقط فایل پی‌دی‌اف معتبر پذیرفته می‌شود.",
            422,
        )
        try:
            await asyncio.to_thread(read_pdf, content)
        except Exception:
            raise HTTPException(422, "رزومه نامعتبر، رمزدار یا ناامن است.") from None
        blob = encrypt_text(base64.b64encode(content).decode())
    async with transaction(db):
        await staff(db, user, cap="employee")
        await active_job(db, user.tenant_id, job_id)
        return {"id": await issue(db, user.tenant_id, user.id, "direct", email, job_id, resume=blob)}


@router.get("/management/")
async def management(db: DB, user: Actor, offset: int = 0):
    require(offset >= 0, "صفحه نامعتبر است.", 422)
    async with transaction(db):
        args = await staff(db, user, MANAGERS)
        data = await rows(
            db,
            """SELECT x.id,x.kind,x.state,x.delivery,x.created_at,u.email AS employee,j.title,
            x.has_resume,x.contact FROM (
              SELECT r.id,r.tenant_id,r.actor,r.job_id,r.kind,r.state,r.delivery,r.created_at,
              (r.resume IS NOT NULL AND a.id IS NOT NULL) AS has_resume,a.email AS contact
              FROM referral_requests r LEFT JOIN users a ON a.id=r.account AND a.role='Candidate'
              AND a.is_active AND a.anonymized_at IS NULL AND a.data_consent_at IS NOT NULL
              AND r.state='accepted' AND r.answered_at>now()-interval '30 days'
              WHERE r.tenant_id=:t AND r.kind='direct'
              UNION ALL SELECT id,tenant_id,employee_id,job_id,'referral',state,NULL,created_at,false,NULL
              FROM referrals WHERE tenant_id=:t) x JOIN jobs j ON j.id=x.job_id AND j.tenant_id=x.tenant_id
              JOIN users u ON u.id=x.actor AND u.tenant_id=x.tenant_id ORDER BY x.created_at DESC,x.id
              LIMIT 51 OFFSET :off""",
            **args,
            off=offset,
        )
        return {"items": data[:50], "more": len(data) > 50}


@router.get("/management/{rid}/resume/")
async def approved_resume(rid: UUID, db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user, MANAGERS)
        row = await one(
            db,
            """SELECT r.resume FROM referral_requests r JOIN users u ON u.id=r.account
             WHERE r.tenant_id=:t AND r.id=:id AND r.state='accepted' AND r.kind='direct'
             AND r.answered_at>now()-interval '30 days' AND u.is_active AND u.anonymized_at IS NULL
             AND u.role='Candidate' AND u.data_consent_at IS NOT NULL FOR SHARE""",
            id=rid,
            **args,
        )
        require(row and row.resume, INVALID, 404)
        audit(db, user.tenant_id, user.id, rid, "RESUME")
        return {"pdf": decrypt_text(row.resume)}


@router.get("/staff/")
async def get_staff(db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user, ("Admin",))
        invites = await rows(
            db,
            """SELECT id,kind,email,delivery,expires_at FROM referral_requests
          WHERE tenant_id=:t AND kind IN ('Employee','Finance') AND state='pending' AND expires_at>now()
          ORDER BY created_at DESC""",
            **args,
        )
        for invite in invites:
            invite["email"] = decrypt_text(invite["email"])
        return dict(
            users=await rows(
                db,
                """SELECT u.id,u.email,u.role,
          EXISTS(SELECT FROM referral_staff_identity s WHERE s.tenant_id=:t AND s.employee_id=u.id) AS phone_checked,
          ARRAY(SELECT capability FROM referral_grants g WHERE g.tenant_id=:t
                AND g.user_id=u.id AND revoked_at IS NULL) AS caps
          FROM users u WHERE u.tenant_id=:t AND u.is_active AND u.anonymized_at IS NULL
          AND role IN ('Admin','Employee','Finance','HR_Manager','Interviewer') ORDER BY email""",
                **args,
            ),
            invites=invites,
        )


@router.post("/staff/", status_code=202)
@limiter.limit("12/minute")
async def invite_staff(request: Request, body: Invitation, db: DB, user: Actor):
    async with transaction(db):
        await staff(db, user, ("Admin",))
        return {"id": await issue(db, user.tenant_id, user.id, body.role, body.email)}


@router.put("/grants/")
async def grant(body: Grant, db: DB, user: Actor):
    async with transaction(db):
        require(user.role == "Admin" and user.tenant_id)
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"), {"k": f"referral-grant:{user.tenant_id}"}
        )
        args = await staff(db, user, ("Admin",))
        require(body.capability != "finance" or body.user_id != user.id or not body.enabled)
        target = await one(
            db,
            """SELECT id FROM users WHERE tenant_id=:t AND id=:target AND is_active
           AND anonymized_at IS NULL AND role IN ('Employee','Admin','HR_Manager','Interviewer','Finance')
           FOR NO KEY UPDATE""",
            target=body.user_id,
            **args,
        )
        require(target, "همکار یافت نشد.", 404)
        args.update(target=body.user_id, cap=body.capability)
        if body.enabled:
            sql = """INSERT INTO referral_grants(tenant_id,user_id,capability,granted_by)
                VALUES(:t,:target,:cap,:u) ON CONFLICT DO NOTHING RETURNING id"""
        else:
            sql = """UPDATE referral_grants SET revoked_by=:u WHERE tenant_id=:t AND user_id=:target
                AND capability=:cap AND revoked_at IS NULL RETURNING id"""
        changed = await db.scalar(text(sql), args)
        if changed:
            audit(db, user.tenant_id, user.id, changed, "GRANTED" if body.enabled else "REVOKED")
            if not body.enabled and body.capability == "employee":
                await db.execute(
                    text(
                        """UPDATE referral_links SET revoked_at=now() WHERE tenant_id=:t AND employee_id=:target
                     AND revoked_at IS NULL"""
                    ),
                    args,
                )
                await db.execute(
                    text(
                        """UPDATE referral_requests SET state='revoked',resume=NULL,email=NULL,address=NULL
                     WHERE tenant_id=:t AND actor=:target AND job_id IS NOT NULL AND state='pending'"""
                    ),
                    args,
                )
        return {"changed": bool(changed)}


@router.delete("/requests/{rid}/")
async def cancel(rid: UUID, db: DB, user: Actor):
    async with transaction(db):
        args = await staff(db, user)
        rid = await db.scalar(
            text(
                """UPDATE referral_requests SET state='revoked',resume=NULL,email=NULL,address=NULL
          WHERE tenant_id=:t AND id=:id AND state='pending' AND
          (actor=:u OR :admin OR (:hr AND job_id IS NOT NULL)) RETURNING id"""
            ),
            dict(args, id=rid, admin=user.role == "Admin", hr=user.role == "HR_Manager"),
        )
        require(rid, INVALID, 404)
        audit(db, user.tenant_id, user.id, rid, "CANCEL")
        return {"revoked": True}

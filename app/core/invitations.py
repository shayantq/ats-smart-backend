"""Fast-track invitation domain. Only call inside a transaction with an authenticated actor."""

import hmac
import json
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, text

from app.core.application_transition import record_transition
from app.core.crypto import blind_index_token, _decrypt_stored, decrypt_text
from app.models import Application, Candidate, User


def address_key(tenant, email):
    return blind_index_token(f"invitation-address:{tenant}:{email.strip().casefold()}")


def signed(row):
    payload = (
        f"job-invitation:v1:{row.id}:{row.tenant_id}:{row.job_id}:"
        f"{row.revision}:{row.address}:{int(row.expires_at.timestamp())}"
    )
    return row.id.hex + "." + blind_index_token(payload)


def campaign_signed(row, rid):
    return f"{row.id.hex}.{rid.hex}." + blind_index_token(f"campaign-invite:{signed(row)}:{rid}")


def invalid():
    return HTTPException(409, "دعوت معتبر نیست، قبلاً پاسخ داده شده یا شرایط فرصت تغییر کرده است.")


async def one(db, sql, **args):
    return (await db.execute(text(sql), args)).one_or_none()


async def live_job(db, t, j):
    return await one(
        db,
        """SELECT j.title,j.description,j.skills_required,c.name AS organization,
        r.revision,r.completed_at,r.attempts FROM jobs j JOIN companies c ON c.id=j.tenant_id
        LEFT JOIN talent_matching_runs r ON r.tenant_id=j.tenant_id AND r.job_id=j.id
        WHERE j.tenant_id=:t AND j.id=:j AND j.status='Active' FOR SHARE OF j""",
        t=t,
        j=j,
    )


async def contact(db, t, j, s):
    if s.sourced_id:
        r = await one(
            db,
            """SELECT e.profile,g.invitations FROM matching_sources e
            JOIN sourced_matching_grants g ON g.tenant_id=e.tenant_id AND g.sourced_id=e.id
            WHERE e.tenant_id=:t AND e.id=:s FOR SHARE OF g""",
            t=t,
            s=s.sourced_id,
        )
        if not r:
            return None
        data = json.loads(decrypt_text(r.profile) or "{}")
        name = data.get("full_name") or "کارجوی گرامی"
        email = data.get("email")
    else:
        r = await one(
            db,
            """SELECT c.first_name,c.last_name,u.email,g.invitations
            FROM matching_eligible e JOIN candidates c ON c.id=e.candidate_id JOIN users u ON u.id=c.user_id
            JOIN talent_matching_grants g ON g.tenant_id=e.tenant_id AND g.member_id=e.member_id
            WHERE e.tenant_id=:t AND e.member_id=:m AND e.candidate_id=:c AND NOT EXISTS
            (SELECT FROM applications WHERE tenant_id=:t AND job_id=:j AND candidate_id=:c)
            FOR SHARE OF g,u""",
            t=t,
            m=s.member_id,
            c=s.candidate_id,
            j=j,
        )
        if not r:
            return None
        name = " ".join(_decrypt_stored(v) or "" for v in (r.first_name, r.last_name)).strip()
        email = r.email
    if not isinstance(email, str) or email.count("@") != 1 or any(c in email for c in "\r\n,; <>"):
        return name, None, None
    key = address_key(t, email)
    blocked = await one(
        db,
        """SELECT EXISTS(SELECT FROM invitation_blocks WHERE tenant_id=:t AND address=:k) AS opted_out,
        EXISTS(SELECT FROM users u JOIN candidates c ON c.user_id=u.id JOIN applications a ON a.candidate_id=c.id
        WHERE lower(trim(u.email))=lower(trim(:email)) AND a.tenant_id=:t AND a.job_id=:j) AS applied""",
        t=t,
        k=key,
        email=email,
        j=j,
    )
    if not blocked or blocked.applied:
        return None
    return name, email if r.invitations and not blocked.opted_out else None, key


async def eligible(db, row):
    job = await live_job(db, row.tenant_id, row.job_id)
    if not job or job.revision != row.revision or not job.completed_at:
        raise invalid()
    s = await one(
        db,
        """SELECT * FROM job_talent_suggestions WHERE tenant_id=:t AND job_id=:j AND revision=:v
        AND (member_id=:m OR sourced_id=:s) FOR SHARE""",
        t=row.tenant_id,
        j=row.job_id,
        v=row.revision,
        m=row.member_id,
        s=row.sourced_id,
    )
    if not s:
        raise invalid()
    target = await contact(db, row.tenant_id, row.job_id, s)
    if not target or not target[1] or target[2] != row.address:
        raise invalid()
    return job, target


async def invite(db, actor, j, payload):
    t = actor.tenant
    job = await live_job(db, t, j)
    if not job or not job.completed_at or job.revision != payload.revision:
        raise invalid()
    s = await one(
        db,
        """SELECT * FROM job_talent_suggestions WHERE tenant_id=:t AND job_id=:j AND revision=:v
        AND (candidate_id=:c OR sourced_id=:s) FOR SHARE""",
        t=t,
        j=j,
        v=job.revision,
        c=payload.candidate_id,
        s=payload.sourced_id,
    )
    target = await contact(db, t, j, s) if s else None
    if not target or not target[1]:
        raise invalid()
    args = dict(t=t, j=j, address=target[2], v=job.revision)
    await db.execute(
        text(
            """UPDATE job_invitations SET state=CASE WHEN expires_at<=now() THEN 'expired' ELSE 'invalid' END
        WHERE tenant_id=:t AND job_id=:j AND address=:address AND state IN ('queued','sending','sent','uncertain')
        AND (expires_at<=now() OR revision<>:v)"""
        ),
        args,
    )
    result = await one(
        db,
        """INSERT INTO job_invitations(tenant_id,job_id,revision,member_id,candidate_id,sourced_id,address,actor)
        VALUES(:t,:j,:v,:m,:c,:s,:address,:actor) ON CONFLICT DO NOTHING RETURNING id,state,expires_at""",
        **args,
        m=s.member_id,
        c=s.candidate_id,
        s=s.sourced_id,
        actor=actor.user,
    )
    if not result:
        raise HTTPException(409, "برای این کارجو قبلاً دعوت ثبت شده است.")
    return dict(result._mapping)


async def respond(db, user, token, action, referral_code=None):
    try:
        identifier = UUID(hex=token.split(".")[0])
    except ValueError:
        raise invalid() from None
    row = await one(
        db,
        """SELECT * FROM job_invitations WHERE id=:i AND expires_at>clock_timestamp()
        AND state IN ('sent','uncertain','sending') FOR UPDATE""",
        i=identifier,
    )
    rid = None
    parts = token.split(".")
    if len(parts) == 3:
        try:
            rid = UUID(hex=parts[1])
        except ValueError:
            raise invalid() from None
    if (
        not row
        or not token.isascii()
        or not hmac.compare_digest(token, campaign_signed(row, rid) if rid else signed(row))
    ):
        raise invalid()
    if rid and not await db.scalar(
        text(
            """SELECT 1 FROM campaign_recipients r JOIN campaign_permissions g
        ON g.id=r.permission_id AND g.tenant_id=r.tenant_id WHERE r.id=:r AND r.invitation=:i
        AND r.tenant_id=:t AND g.tracking AND g.expires_at>now()"""
        ),
        dict(r=rid, i=row.id, t=row.tenant_id),
    ):
        rid = None
    owner = await db.scalar(
        select(User)
        .where(User.id == user.id, User.is_active.is_(True), User.role == "Candidate", User.anonymized_at.is_(None))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not owner or address_key(row.tenant_id, owner.email) != row.address:
        raise invalid()
    if row.sourced_id and not owner.data_consent_at:
        raise invalid()
    job, _ = await eligible(db, row)
    candidate = await db.scalar(select(Candidate).where(Candidate.user_id == owner.id).with_for_update())
    if row.candidate_id and (not candidate or candidate.id != row.candidate_id):
        raise invalid()
    if action == "review":
        return dict(
            job_id=row.job_id,
            title=job.title,
            organization=job.organization,
            description=job.description,
            skills=job.skills_required or [],
            expires_at=row.expires_at,
        )
    application = None
    message = ""
    if action == "accept":
        if candidate is None:
            if not row.sourced_id or not owner.data_consent_at:
                raise invalid()
            profile = await one(
                db,
                """SELECT profile,source FROM sourced_candidates
                WHERE tenant_id=:t AND id=:s FOR SHARE""",
                t=row.tenant_id,
                s=row.sourced_id,
            )
            if not profile:
                raise invalid()
            name = json.loads(decrypt_text(profile.profile) or "{}").get("full_name")
            candidate = Candidate(
                user_id=owner.id,
                first_name=name.strip() if isinstance(name, str) else "",
                last_name="",
                source="linkedin",
                source_metadata={"method": "fast_track"},
            )
            db.add(candidate)
            await db.flush()
        if await one(
            db,
            "SELECT id FROM applications WHERE tenant_id=:t AND job_id=:j AND candidate_id=:c LIMIT 1",
            t=row.tenant_id,
            j=row.job_id,
            c=candidate.id,
        ):
            raise invalid()
        application = Application(
            tenant_id=row.tenant_id,
            job_id=row.job_id,
            candidate_id=candidate.id,
            source="linkedin" if row.sourced_id else "talent_pool",
            current_status="Draft",
            source_metadata={
                "method": "fast_track",
                "invitation_id": str(row.id),
                "sourced": bool(row.sourced_id),
                **({"campaign_recipient": str(rid)} if rid else {}),
            },
        )
        db.add(application)
        await db.flush()
        from app.core.referral_attribution import attribute, public_message

        message = public_message(await attribute(db, application, owner.id, referral_code, row.sourced_id))
        await record_transition(db, application, owner.id, "Applied")
    elif action == "block":
        await db.execute(
            text("INSERT INTO invitation_blocks(tenant_id,address) VALUES(:t,:a) ON CONFLICT DO NOTHING"),
            dict(t=row.tenant_id, a=row.address),
        )
    state = {"accept": "accepted", "reject": "rejected", "block": "blocked"}[action]
    updated = await one(
        db,
        """UPDATE job_invitations SET state=:state,application_id=:a,due_at=NULL
        WHERE id=:i AND expires_at>clock_timestamp() RETURNING id""",
        state=state,
        i=row.id,
        a=application.id if application else None,
    )
    if not updated:
        raise invalid()
    result = dict(state=state, application_id=application.id if application else None)
    if message:
        result["referral_message"] = message
    return result

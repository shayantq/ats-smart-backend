"""Purpose-bound audience selection and transaction-safe campaign lifecycle."""

import json
from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import text

from app.core.crypto import blind_index_token, decrypt_text, _decrypt_stored
from app.core.rediscovery import strings
from app.core.skill_graph import get_core_skill
from app.core.tenancy import get_tenant_context
from app.schemas.campaigns import Draft, render
from app.tasks.rediscovery import profile_fields


def address_key(tenant, email):
    return blind_index_token(f"campaign-email:{tenant}:{email.strip().casefold()}")


async def row(db, query, **args):
    return (await db.execute(text(query), args)).mappings().one_or_none()


async def audit(db, tenant, user, resource, event):
    await db.execute(
        text(
            """INSERT INTO audit(id,tenant_id,user_id,resource_id,action)
        VALUES(gen_random_uuid(),:t,:u,:id,:event)"""
        ),
        dict(t=tenant, u=user, id=resource, event="crm.campaign." + event),
    )


async def lock_address(db, address):
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:a, 0))"), dict(a=address))


async def suppress(db, tenant, email):
    if not get_tenant_context().is_system:
        raise PermissionError("system_only")
    args = dict(t=tenant, a=address_key(tenant, email))
    await suppress_key(db, **args)


async def suppress_key(db, t, a):
    if not get_tenant_context().is_system:
        raise PermissionError("system_only")
    args = dict(t=t, a=a)
    await lock_address(db, args["a"])
    await db.execute(
        text(
            """INSERT INTO campaign_suppressions(tenant_id,address)
        VALUES(:t,:a) ON CONFLICT DO NOTHING"""
        ),
        args,
    )
    await db.execute(text("DELETE FROM campaign_permissions WHERE tenant_id=:t AND address=:a"), args)


async def grant_member(db, r):
    if not get_tenant_context().is_system:
        raise PermissionError("system_only")
    args = dict(t=r["tenant_id"], m=r["member_id"], a=address_key(r["tenant_id"], r["email"]))
    await lock_address(db, args["a"])
    inserted = await db.scalar(
        text(
            """INSERT INTO campaign_permissions
        (tenant_id,member_id,address,granted_at,expires_at)
        SELECT tenant_id,id,:a,consent_granted_at,consent_expires_at FROM talent_pool_members
        WHERE tenant_id=:t AND id=:m AND consent_state='granted' AND NOT EXISTS
        (SELECT FROM campaign_suppressions WHERE tenant_id=:t AND address=:a)
        ON CONFLICT DO NOTHING RETURNING id"""
        ),
        args,
    )
    if inserted:
        await audit(db, args["t"], None, inserted, "granted")
    return inserted


async def verified_source_permission(db, tenant, source, receipt: UUID, granted_at, expires_at, *, tracking=False):
    """Only for a trusted verifier of a separate retention and campaign email receipt."""
    if not get_tenant_context().is_system:
        raise PermissionError("system_only")
    if not all((receipt, granted_at, expires_at)):
        raise ValueError("receipt_required")
    record = await row(
        db,
        """SELECT s.profile,least(i.expires_at,:end) AS until_at
        FROM sourced_candidates s JOIN sourcing_imports i ON i.id=s.import_id AND i.tenant_id=s.tenant_id
        JOIN talent_pools p ON p.tenant_id=s.tenant_id AND p.id=s.pool_id
        WHERE s.tenant_id=:t AND s.id=:s AND s.indexed AND i.state='completed' AND p.archived_at IS NULL
        AND s.added_at<=:start AND :start<=now() AND least(i.expires_at,:end)>now()
        FOR SHARE OF s,i,p""",
        t=tenant,
        s=source,
        start=granted_at,
        end=expires_at,
    )
    if not record:
        return None
    email = json.loads(decrypt_text(record["profile"]) or "{}").get("email")
    if not email:
        return None
    await lock_address(db, address_key(tenant, email))
    await db.execute(
        text(
            """DELETE FROM campaign_permissions WHERE tenant_id=:t AND sourced_id=:s
        AND expires_at<=clock_timestamp()"""
        ),
        dict(t=tenant, s=source),
    )
    inserted = await db.scalar(
        text(
            """INSERT INTO campaign_permissions
        (id,tenant_id,sourced_id,address,granted_at,expires_at,tracking)
        SELECT :id,:t,:s,:a,:start,:end,:tracking WHERE NOT EXISTS(
        SELECT FROM campaign_suppressions WHERE tenant_id=:t AND address=:a)
        AND NOT EXISTS(SELECT FROM audit WHERE tenant_id=:t AND resource_id=:id AND action='crm.campaign.revoked')
        ON CONFLICT DO NOTHING RETURNING id"""
        ),
        dict(
            id=receipt,
            t=tenant,
            s=source,
            a=address_key(tenant, email),
            start=granted_at,
            end=record["until_at"],
            tracking=tracking is True,
        ),
    )
    if inserted:
        await audit(db, tenant, None, receipt, "granted")
        if tracking is True:
            await audit(db, tenant, None, receipt, "tracking_granted")
    return inserted


ELIGIBLE = """
SELECT g.id,g.address,m.pool_id,m.source,c.skills,u.email,c.first_name,r.skill_analysis,
    NULL::text AS profile,'registered' AS kind
FROM campaign_permissions g JOIN talent_pool_members m ON m.tenant_id=g.tenant_id AND m.id=g.member_id
JOIN candidates c ON c.id=m.candidate_id JOIN users u ON u.id=c.user_id
JOIN applications a ON (a.tenant_id,a.candidate_id,a.id)=(m.tenant_id,m.candidate_id,m.application_id)
LEFT JOIN resumes r ON (r.tenant_id,r.candidate_id,r.id)=(a.tenant_id,a.candidate_id,a.resume_id)
JOIN talent_pools p ON p.tenant_id=g.tenant_id AND p.id=m.pool_id
WHERE g.tenant_id=:t AND m.removed_at IS NULL AND p.archived_at IS NULL
AND m.consent_state IN ('granted','expiring') AND m.consent_granted_at=g.granted_at
AND g.granted_at<=statement_timestamp() AND m.consent_expires_at>statement_timestamp()
AND g.expires_at>statement_timestamp()
AND u.role='Candidate' AND u.is_active AND u.anonymized_at IS NULL
AND (cardinality(CAST(:tags AS uuid[]))=0 OR EXISTS (
 SELECT FROM candidate_tag_links l WHERE l.tenant_id=g.tenant_id AND l.candidate_id=m.candidate_id
 AND l.tag_id=ANY(CAST(:tags AS uuid[]))))
AND m.pool_id=ANY(CAST(:pools AS uuid[]))
AND NOT EXISTS(SELECT FROM applications x WHERE x.tenant_id=g.tenant_id AND x.candidate_id=m.candidate_id
 AND x.job_id=CAST(:job AS uuid))
UNION ALL
SELECT g.id,g.address,s.pool_id,s.source,NULL,NULL,NULL,NULL,s.profile,'sourced'
FROM campaign_permissions g JOIN sourced_candidates s ON s.tenant_id=g.tenant_id AND s.id=g.sourced_id
JOIN sourcing_imports i ON i.id=s.import_id AND i.tenant_id=g.tenant_id
JOIN talent_pools p ON p.tenant_id=g.tenant_id AND p.id=s.pool_id
WHERE g.tenant_id=:t AND p.archived_at IS NULL AND cardinality(CAST(:tags AS uuid[]))=0
AND s.indexed AND i.state='completed'
AND g.granted_at<=statement_timestamp() AND i.expires_at>statement_timestamp()
AND g.expires_at>statement_timestamp() AND s.pool_id=ANY(CAST(:pools AS uuid[]))
"""
AUDIENCE = (
    "SELECT e.* FROM ("
    + ELIGIBLE
    + """) e WHERE NOT EXISTS (
SELECT FROM campaign_suppressions b WHERE b.tenant_id=:t AND b.address=e.address)"""
)


async def context(db, t, segment):
    if segment.tags:
        tags = await db.scalars(
            text("SELECT id FROM candidate_tags WHERE tenant_id=:t AND id=ANY(CAST(:tags AS uuid[]))"),
            dict(t=t, tags=segment.tags),
        )
        if set(tags) != set(segment.tags):
            raise HTTPException(404, "برچسب پیدا نشد. فیلترها را بازبینی کنید.")
    ids = set(segment.pools)
    pools = await db.execute(
        text(
            """SELECT id FROM talent_pools WHERE tenant_id=:t AND id=ANY(CAST(:p AS uuid[]))
        AND archived_at IS NULL ORDER BY id FOR SHARE"""
        ),
        dict(t=t, p=list(ids)),
    )
    if len(pools.all()) != len(ids):
        raise HTTPException(404, "استخر فعال پیدا نشد.")
    org = await db.scalar(text("SELECT name FROM companies WHERE id=:t"), dict(t=t))
    title = "فرصت‌های شغلی"
    if segment.job_id:
        title = await db.scalar(
            text(
                """SELECT title FROM jobs WHERE tenant_id=:t AND id=:j
            AND status='Active' FOR SHARE"""
            ),
            dict(t=t, j=segment.job_id),
        )
        if not title:
            raise HTTPException(409, "آگهی فعال نیست.")
    return org, title


def identity(t, item, segment):
    if segment.sources and item["source"] not in segment.sources:
        return None
    if item["profile"]:
        data = json.loads(decrypt_text(item["profile"]) or "{}")
        email = data.get("email")
        name = data.get("full_name")
        profile = profile_fields(data)
    else:
        email = item["email"]
        name = _decrypt_stored(item["first_name"])
        profile = item
    if (
        not isinstance(email, str)
        or email.count("@") != 1
        or any(c in email for c in "\r\n,; <>")
        or address_key(t, email) != item["address"]
    ):
        return None
    analysis = profile["skill_analysis"] if isinstance(profile["skill_analysis"], dict) else {}
    years = analysis.get("total_experience_years", 0)
    if segment.min_years and (type(years) not in (int, float) or years < segment.min_years):
        return None
    skills = strings(profile["skills"]) + strings(analysis.get("skills"))
    available = {s.casefold() for name in skills for s in (name, get_core_skill(name))}
    if not all(skill.casefold() in available for skill in segment.skills):
        return None
    return dict(name=name or "دوست گرامی", email=email)


async def applicants(db, t, job):
    if not job:
        return set()
    emails = await db.scalars(
        text(
            """SELECT u.email FROM applications a JOIN candidates c ON c.id=a.candidate_id
        JOIN users u ON u.id=c.user_id WHERE a.tenant_id=:t AND a.job_id=:j"""
        ),
        dict(t=t, j=job),
    )
    return {address_key(t, email) for email in emails if email}


async def audience(db, t, segment, freeze=None):
    exclude = await applicants(db, t, segment.job_id)
    fingerprint = sha256(t.bytes)
    seen = set()
    counts = {"registered": 0, "sourced": 0}
    args = dict(t=t, pools=segment.pools, tags=segment.tags, job=segment.job_id)
    rows = await db.stream(text(AUDIENCE + " ORDER BY e.kind,e.id").execution_options(yield_per=256), args)
    batch = []

    async def persist():
        await db.execute(
            text(
                """INSERT INTO campaign_recipients
          (tenant_id,campaign_id,version,permission_id,address,source,kind)
          SELECT :t,:c,:v,id,address,:source,:kind FROM campaign_permissions
          WHERE tenant_id=:t AND id=:id AND expires_at>clock_timestamp() FOR SHARE"""
            ),
            batch,
        )
        batch.clear()

    try:
        async for item in rows.mappings():
            if item["address"] in exclude or item["address"] in seen or not identity(t, item, segment):
                continue
            fingerprint.update(item["id"].bytes)
            seen.add(item["address"])
            counts[item["kind"]] += 1
            if freeze:
                batch.append(
                    dict(
                        t=t,
                        c=freeze["id"],
                        v=freeze["version"],
                        id=item["id"],
                        source=item["source"],
                        kind=item["kind"],
                    )
                )
                if len(batch) >= 256:
                    await persist()
        if batch:
            await persist()
    finally:
        await rows.close()
    return dict(total=len(seen), audience_version=fingerprint.hexdigest(), **counts)


BASE = """SELECT c.*,v.content FROM talent_campaigns c JOIN campaign_versions v
 ON (v.tenant_id,v.campaign_id,v.version)=(c.tenant_id,c.id,c.version) WHERE c.tenant_id=:t """


async def get(db, t, c, revision=None):
    result = await row(db, BASE + " AND c.id=:c" + (" FOR UPDATE OF c" if revision else ""), t=t, c=c)
    if not result:
        raise HTTPException(404, "کمپین پیدا نشد.")
    if revision and result["revision"] != revision:
        raise HTTPException(409, "نسخه تغییر کرده است. صفحه را تازه کنید.")
    return result


async def save(db, actor, draft, c=None):
    t = actor.tenant
    await context(db, t, draft.audience)
    if c:
        current = await get(db, t, c, draft.revision)
        if current["state"] != "draft":
            raise HTTPException(409, "فقط پیش‌نویس قابل ویرایش است.")
        version = current["version"] + 1
        await db.execute(
            text(
                """UPDATE talent_campaigns SET version=:v,revision=revision+1,updated_at=clock_timestamp()
            WHERE tenant_id=:t AND id=:c"""
            ),
            dict(t=t, c=c, v=version),
        )
    else:
        c = uuid4()
        version = 1
        await db.execute(
            text("INSERT INTO talent_campaigns(id,tenant_id,created_by) VALUES(:c,:t,:u)"), dict(t=t, c=c, u=actor.user)
        )
    await db.execute(
        text(
            """INSERT INTO campaign_versions(tenant_id,campaign_id,version,author,content)
        VALUES(:t,:c,:v,:u,CAST(:body AS jsonb))"""
        ),
        dict(t=t, c=c, v=version, u=actor.user, body=draft.model_dump_json(exclude={"revision"})),
    )
    await audit(db, t, actor.user, c, "created" if version == 1 else "edited")
    return await get(db, t, c)


ALLOWED = {
    "approve": {"draft"},
    "schedule": {"approved"},
    "pause": {"scheduled", "running"},
    "resume": {"paused"},
    "cancel": {"draft", "approved", "scheduled", "paused", "running"},
}


async def check_snapshot(db, t, c, segment, due):
    """Recheck frozen recipients without adding replacements."""
    excluded = await applicants(db, t, segment.job_id)
    frozen = {
        (r.permission_id, r.address): r.id
        for r in await db.execute(
            text(
                """
        SELECT r.permission_id,r.address,r.id FROM campaign_recipients r
        JOIN campaign_permissions g ON g.id=r.permission_id AND g.tenant_id=r.tenant_id
        WHERE r.tenant_id=:t AND r.campaign_id=:c AND r.state='pending' AND g.expires_at>:due
        """
            ),
            dict(t=t, c=c, due=due),
        )
    }
    rows = await db.stream(
        text(AUDIENCE).execution_options(yield_per=256),
        dict(t=t, c=c, pools=segment.pools, tags=segment.tags, job=segment.job_id, due=due),
    )
    valid = []
    try:
        async for item in rows.mappings():
            rid = frozen.get((item["id"], item["address"]))
            if rid and item["address"] not in excluded and identity(t, item, segment):
                valid.append(rid)
    finally:
        await rows.close()
    await db.execute(
        text(
            """UPDATE campaign_recipients SET state='suppressed',updated_at=clock_timestamp()
        WHERE tenant_id=:t AND campaign_id=:c AND state='pending' AND NOT (id=ANY(CAST(:ids AS uuid[])))"""
        ),
        dict(t=t, c=c, ids=valid),
    )


async def transition(db, actor, c, action, payload):
    t = actor.tenant
    current = await get(db, t, c, payload.revision)
    if current["state"] not in ALLOWED[action]:
        raise HTTPException(409, "این تغییر وضعیت مجاز نیست.")
    draft = Draft.model_validate(current["content"])
    args = dict(t=t, c=c)
    now = await db.scalar(text("SELECT clock_timestamp()"))
    due = current["scheduled_at"]
    approved = current["approved_at"]
    reviewer = current["approved_by"]
    if action in ("approve", "schedule", "resume"):
        await context(db, t, draft.audience)
    if action == "approve":
        snapshot = await audience(db, t, draft.audience, current)
        inserted = await db.scalar(
            text("SELECT count(*) FROM campaign_recipients WHERE tenant_id=:t AND campaign_id=:c"), args
        )
        if inserted != snapshot["total"] or (
            payload.audience_version and payload.audience_version != snapshot["audience_version"]
        ):
            raise HTTPException(409, "فهرست مخاطبان تغییر کرده است. دوباره پیش‌نمایش بگیرید.")
        approved, reviewer = now, actor.user
    if action == "schedule":
        due = payload.scheduled_at
        if not due or due <= now:
            raise HTTPException(422, "زمان ارسال باید در آینده باشد.")
    if action in ("schedule", "resume"):
        await check_snapshot(db, t, c, draft.audience, max(now, due))
    if action in ("schedule", "resume", "approve"):
        if not await db.scalar(
            text(
                """SELECT 1 FROM campaign_recipients r JOIN campaign_permissions g
            ON g.tenant_id=r.tenant_id AND g.id=r.permission_id WHERE r.tenant_id=:t AND r.campaign_id=:c
            AND r.state='pending' AND g.expires_at>:due LIMIT 1"""
            ),
            dict(args, due=max(due or now, now)),
        ):
            raise HTTPException(409, "مخاطب دارای مجوز معتبر در این زمان وجود ندارد.")
    state = dict(approve="approved", schedule="scheduled", pause="paused", resume="scheduled", cancel="cancelled")[
        action
    ]
    await db.execute(
        text(
            """UPDATE talent_campaigns SET revision=revision+1,state=:state,approved_by=:u,
        approved_at=:approved,scheduled_at=:due,updated_at=clock_timestamp() WHERE tenant_id=:t AND id=:c"""
        ),
        dict(args, state=state, u=reviewer, approved=approved, due=due),
    )
    if action in ("schedule", "resume"):
        await db.execute(
            text(
                """INSERT INTO campaign_dispatch(tenant_id,campaign_id,version,due_at,revision)
            VALUES(:t,:c,:v,:due,:rev)"""
            ),
            dict(args, v=current["version"], due=max(now, due), rev=payload.revision + 1),
        )
    if action in ("pause", "cancel"):
        await db.execute(text("DELETE FROM campaign_dispatch WHERE tenant_id=:t AND campaign_id=:c"), args)
    if action == "cancel":
        await db.execute(
            text(
                """UPDATE campaign_recipients SET state='cancelled',updated_at=now()
            WHERE tenant_id=:t AND campaign_id=:c AND state='pending'"""
            ),
            args,
        )
    await audit(db, t, actor.user, c, state)
    return await get(db, t, c)


async def delivery_contract(db, t, c, revision, recipient):
    """Subtask 4 must call this in its claim transaction, again before sending. No sending here."""
    if not get_tenant_context().is_system:
        raise PermissionError("system_only")
    campaign = await get(db, t, c, revision)
    if campaign["state"] not in ("scheduled", "running") or campaign["scheduled_at"] > await db.scalar(
        text("SELECT now()")
    ):
        return None
    draft = Draft.model_validate(campaign["content"])
    org, title = await context(db, t, draft.audience)
    record = await row(
        db,
        """SELECT r.permission_id FROM campaign_recipients r JOIN campaign_permissions g
        ON g.id=r.permission_id AND g.tenant_id=r.tenant_id AND g.address=r.address
        WHERE r.tenant_id=:t AND r.campaign_id=:c AND r.id=:id AND r.version=:v AND r.state IN ('pending','claimed')
        FOR UPDATE OF r FOR SHARE OF g""",
        t=t,
        c=c,
        id=recipient,
        v=campaign["version"],
    )
    if not record:
        return None
    item = await row(
        db,
        AUDIENCE + " AND e.id=:id",
        t=t,
        id=record["permission_id"],
        pools=draft.audience.pools,
        tags=draft.audience.tags,
        job=draft.audience.job_id,
    )
    target = identity(t, item, draft.audience) if item else None
    if (
        target
        and draft.audience.job_id
        and await db.scalar(
            text(
                """SELECT 1 FROM applications a
        JOIN candidates c ON c.id=a.candidate_id JOIN users u ON u.id=c.user_id
        WHERE a.tenant_id=:t AND a.job_id=:j AND lower(trim(u.email))=lower(trim(:email)) LIMIT 1"""
            ),
            dict(t=t, j=draft.audience.job_id, email=target["email"]),
        )
    ):
        return None
    if target:
        return dict(recipient=recipient, email=target["email"], **render(draft, target["name"], org, title))
    return None

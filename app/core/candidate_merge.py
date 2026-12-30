"""ادغام غیرمخرب. هر ورودی دورهٔ نگهداری خودش را دارد و مالکیت حساب و رضایت تغییر نمی‌کند."""

import json
import hashlib
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.core import candidate_identity as index
from app.core.crypto import _decrypt_stored, blind_index_token, decrypt_text, encrypt_text
from app.core.sourcing import allowed, verify_actor
from app.core.talent_pools import transaction
from app.core.tenancy import system_scope

FIELDS = (
    "name",
    "first_name",
    "last_name",
    "headline",
    "email",
    "phone",
    "linkedin_url",
    "skills",
    "education",
    "experience",
)
LISTS = {"skills", "education", "experience"}


class MergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    job_id: UUID = Field(strict=False)
    target_id: UUID = Field(strict=False)
    target_type: Literal["registered", "sourced"]
    confirm: bool
    revision: str = Field(pattern="^[0-9a-f]{32}$")
    choices: dict[str, Literal["existing", "incoming", "union"]] = Field(max_length=len(FIELDS))


def compact(data):
    return {k: data[k] for k in FIELDS if data.get(k) is not None}


def different(field, old, new):
    if field in index.IDENTIFIERS:
        normalized = index.normalize(field, old)
        if normalized and normalized == index.normalize(field, new):
            return False
    return old != new


def combine(base, incoming, choices):
    result = dict(base)
    for k, value in compact(incoming).items():
        mode = choices.get(k, "existing" if k in base else "incoming")
        if mode == "incoming":
            result[k] = value
        if mode == "union":
            items = {}
            for item in [*base.get(k, []), *value]:
                key = json.dumps(item, sort_keys=True, ensure_ascii=False).casefold()
                items.setdefault(key, item)
            result[k] = list(items.values())
    return result


async def projection(db, tenant, owner, registered, *, origins=None):
    args = dict(t=tenant, c=owner, reg=registered)
    if registered:
        row = (
            await db.execute(
                text(
                    """SELECT c.first_name,c.last_name,c.phone,c.skills,u.email FROM candidates c
            JOIN users u ON u.id=c.user_id WHERE c.id=:c AND u.is_active AND u.anonymized_at IS NULL
            AND u.role='Candidate' AND EXISTS(SELECT FROM applications WHERE tenant_id=:t AND candidate_id=:c)
            AND (NOT EXISTS(SELECT FROM talent_pool_members WHERE tenant_id=:t AND candidate_id=:c
                AND (consent_state IN ('legacy','expired','withdrawn','manual_review')
                OR consent_expires_at<=clock_timestamp()))
                OR EXISTS(SELECT FROM talent_pool_members WHERE tenant_id=:t AND candidate_id=:c
                AND removed_at IS NULL AND consent_state IN ('granted','expiring')
                AND consent_expires_at>clock_timestamp())) FOR SHARE OF c,u"""
                ),
                args,
            )
        ).one_or_none()
        if not row:
            return None
        base = compact(
            dict(
                first_name=_decrypt_stored(row.first_name),
                last_name=_decrypt_stored(row.last_name),
                phone=_decrypt_stored(row.phone),
                skills=row.skills,
                email=row.email,
            )
        )
    else:
        raw = await db.scalar(
            text(
                """SELECT s.profile FROM sourced_candidates s JOIN sourcing_imports i ON i.id=s.import_id
            JOIN talent_pools p ON p.tenant_id=s.tenant_id AND p.id=s.pool_id
            WHERE s.tenant_id=:t AND s.id=:c AND i.state='completed' AND i.expires_at>clock_timestamp()
            AND p.archived_at IS NULL FOR SHARE OF s,i,p"""
            ),
            args,
        )
        if not raw:
            return None
        base = compact(json.loads(decrypt_text(raw) or "{}"))
    if origins is not None:
        origins.update({k: ["registered" if registered else "sourced"] for k in base})
    for entry in await db.execute(
        text(
            """SELECT r.import_id,r.incoming,r.decision FROM candidate_reviews r
        JOIN sourcing_imports i ON i.id=r.import_id JOIN talent_pools p ON p.id=i.pool_id
        WHERE r.tenant_id=:t AND r.target_id=:c AND r.registered=:reg AND i.state='merged'
        AND i.expires_at>clock_timestamp() AND p.archived_at IS NULL ORDER BY r.confirmed_at,r.import_id"""
        ),
        args,
    ):
        incoming = json.loads(decrypt_text(entry.incoming) or "{}")
        if origins is not None:
            for key in compact(incoming):
                mode = entry.decision["choices"].get(key, "existing" if key in base else "incoming")
                if mode == "incoming":
                    origins[key] = [str(entry.import_id)]
                elif mode == "union":
                    origins.setdefault(key, []).append(str(entry.import_id))
        base = combine(base, incoming, entry.decision["choices"])
    return base


async def check(db, tenant, job, pool, incoming, *, exclude=None):
    matches = await index.lookup(db, tenant, incoming)
    matches.pop((exclude, False), None)
    if not matches:
        return False
    snapshot = [dict(id=str(c), registered=reg, reasons=sorted(fields)) for (c, reg), fields in matches.items()]
    await db.execute(
        text(
            """INSERT INTO candidate_reviews(import_id,tenant_id,pool_id,incoming,matched)
        VALUES(:id,:t,:p,:data,CAST(:matches AS jsonb))"""
        ),
        dict(
            id=job,
            t=tenant,
            p=pool,
            data=encrypt_text(json.dumps(incoming, ensure_ascii=False)),
            matches=json.dumps(snapshot),
        ),
    )
    await db.execute(
        text(
            """UPDATE sourcing_imports SET state='conflict',due_at=NULL,payload=NULL,
        error_code=NULL WHERE tenant_id=:t AND id=:id"""
        ),
        dict(id=job, t=tenant),
    )
    return True


async def recheck(db, actor, job):
    """بررسی پروندهٔ قدیمی در صورت ثبت درخواست استخدام بعد از ورود اولیه."""
    from app.core.sourcing import status

    verify_actor(actor)
    async with transaction(db):
        async with system_scope(db):
            await index.lock(db, actor.tenant)
            args = dict(t=actor.tenant, id=job, u=actor.user)
            source = (
                await db.execute(
                    text(
                        """SELECT s.id,s.pool_id,s.profile,i.state
                FROM sourced_candidates s JOIN sourcing_imports i ON i.id=s.import_id
                WHERE s.tenant_id=:t AND i.id=:id AND i.expires_at>clock_timestamp()
                FOR UPDATE OF s,i"""
                    ),
                    args,
                )
            ).one_or_none()
            if not source or not await allowed(db, {**args, "p": source.pool_id}):
                raise HTTPException(404, "پروفایل در دسترس نیست.")
            if source.state == "completed":
                # مقصد قبلی باید ریشه بماند تا زنجیرهٔ ادغام و انتقال ضمنی انتخاب‌ها پیش نیاید.
                if await db.scalar(
                    text(
                        """SELECT true FROM candidate_reviews
                    WHERE tenant_id=:t AND target_id=:c AND NOT registered LIMIT 1"""
                    ),
                    dict(t=actor.tenant, c=source.id),
                ):
                    raise conflict()
                await check(
                    db,
                    actor.tenant,
                    job,
                    source.pool_id,
                    json.loads(decrypt_text(source.profile) or "{}"),
                    exclude=source.id,
                )
        return await status(db, actor, job)


def conflict():
    return HTTPException(409, "تطبیق یا وضعیت پروفایل تغییر کرده است. وضعیت ورود را دوباره بررسی کنید.")


async def review(db, actor, job, *, writing=False):
    args = dict(t=actor.tenant, id=job, u=actor.user)
    row = (
        (
            await db.execute(
                text(
                    """SELECT i.state,r.*,(SELECT id FROM sourced_candidates WHERE import_id=i.id
                    AND tenant_id=i.tenant_id) AS source_id FROM sourcing_imports i JOIN candidate_reviews r
        ON r.import_id=i.id AND r.tenant_id=i.tenant_id WHERE i.tenant_id=:t AND i.id=:id
        AND i.expires_at>clock_timestamp()"""
                    + (" FOR UPDATE OF i,r" if writing else "")
                ),
                args,
            )
        )
        .mappings()
        .one_or_none()
    )
    if not row or not await allowed(db, {**args, "p": row["pool_id"]}):
        raise HTTPException(404, "پروندهٔ بررسی در دسترس نیست.")
    if row["state"] == "merged":
        return row, None, None
    incoming = json.loads(decrypt_text(row["incoming"]) or "{}")
    matches = await index.lookup(db, actor.tenant, incoming)
    matches.pop((row["source_id"], False), None)
    records = []
    bases = {}
    for (cid, registered), reasons in matches.items():
        base = await projection(db, actor.tenant, cid, registered)
        if base is None:
            continue
        bases[str(cid)] = base
        changes = [k for k, v in compact(incoming).items() if k in base and different(k, base[k], v)]
        item: dict = dict(
            target_id=str(cid),
            target_type="registered" if registered else "sourced",
            reasons=sorted(reasons),
            fields=sorted(base),
            conflicting_fields=changes,
        )
        # فقط نام ثبت‌شدهٔ حساب دارای درخواست مجاز است؛ هیچ دادهٔ ورودی در انتظار رضایت بازخوانی نمی‌شود.
        if registered:
            original = (
                await db.execute(text("SELECT first_name,last_name FROM candidates WHERE id=:c"), {"c": cid})
            ).one()
            # نام قبلی حساب نباید به جای مقدار حاصل از ادغام نمایش داده شود.
            item["profile"] = {
                key: value
                for key, value in (
                    ("first_name", _decrypt_stored(original.first_name)),
                    ("last_name", _decrypt_stored(original.last_name)),
                )
                if value and base.get(key) == value
            }
        records.append(item)
    blocked = len(records) != len(matches) or not records
    view: dict = dict(
        incoming=dict(source="linkedin", fields=sorted(compact(incoming)), consent_state="pending"),
        existing=records,
        blocked=blocked,
        multiple=len(records) > 1,
    )
    signature = hashlib.sha256(json.dumps([view, bases, incoming], sort_keys=True).encode()).hexdigest()
    view["revision"] = blind_index_token(f"merge:{actor.tenant}:{job}:{signature}")
    return row, view, bases


async def describe(db, actor, job):
    async with system_scope(db):
        await index.lock(db, actor.tenant)
        _, view, _ = await review(db, actor, job)
        if not view:
            raise conflict()
        return view


async def merged_status(db, actor, job):
    async with system_scope(db):
        await index.lock(db, actor.tenant)
        row, _, _ = await review(db, actor, job)
        if row["state"] != "merged":
            raise conflict()
        origins = {}
        combined = await projection(db, actor.tenant, row["target_id"], row["registered"], origins=origins)
        if combined is None:
            return {"blocked": True}
        return dict(
            target_id=row["target_id"],
            target_type="registered" if row["registered"] else "sourced",
            fields=sorted(combined),
            provenance=origins,
            confirmed_at=row["confirmed_at"],
            choices=row["decision"]["choices"],
        )


async def merge(db, actor, body: MergeRequest):
    verify_actor(actor)
    if body.confirm is not True:
        raise HTTPException(422, "تأیید صریح ادغام لازم است.")
    args = dict(id=body.job_id, t=actor.tenant, u=actor.user, c=body.target_id, reg=body.target_type == "registered")
    decision = dict(choices=body.choices, revision=body.revision)
    async with transaction(db), system_scope(db):
        await index.lock(db, actor.tenant)
        row, view, bases = await review(db, actor, body.job_id, writing=True)
        if row["state"] == "merged":
            if row["target_id"] != body.target_id or row["registered"] != args["reg"] or row["decision"] != decision:
                raise conflict()
            if await projection(db, actor.tenant, body.target_id, args["reg"]) is None:
                raise conflict()
        else:
            if not view or not bases or view["blocked"] or body.revision != view["revision"]:
                raise conflict()
            target = next(
                (
                    x
                    for x in view["existing"]
                    if x["target_id"] == str(body.target_id) and x["target_type"] == body.target_type
                ),
                None,
            )
            if not target:
                raise conflict()
            incoming = compact(json.loads(decrypt_text(row["incoming"]) or "{}"))
            required = set(target["conflicting_fields"])
            others = {k for x in view["existing"] if x != target for k in x["reasons"]}
            if not (required | others) <= body.choices.keys() or not body.choices.keys() <= incoming.keys():
                raise HTTPException(422, "برای هر فیلد متعارض انتخاب معتبر لازم است.")
            for key, choice in body.choices.items():
                if choice == "union" and key not in LISTS:
                    raise HTTPException(422, "ترکیب فقط برای فهرست‌ها مجاز است.")
                if key in others and choice != "existing":
                    raise HTTPException(409, "این شناسه به پروندهٔ دیگری هم تعلق دارد.")
            base = bases[str(body.target_id)]
            merged = combine(base, incoming, body.choices)
            selected = {
                k: v
                for k, v in incoming.items()
                if merged.get(k) == v
                and k not in others
                and k not in target["reasons"]
                and body.choices.get(k) != "existing"
            }
            if row["source_id"]:
                await db.execute(text("DELETE FROM candidate_keys WHERE tenant_id=:t AND origin_id=:id"), args)
            await index.insert_keys(
                db,
                index.keys(
                    actor.tenant, body.target_id, body.job_id, args["reg"], index.tokens(actor.tenant, selected), True
                ),
            )
            await db.execute(
                text(
                    """UPDATE candidate_reviews SET target_id=:c,registered=:reg,decision=CAST(:d AS jsonb),
                confirmed_at=clock_timestamp(),confirmed_by=:u WHERE tenant_id=:t AND import_id=:id"""
                ),
                {**args, "d": json.dumps(decision)},
            )
            await db.execute(text("UPDATE sourcing_imports SET state='merged' WHERE tenant_id=:t AND id=:id"), args)
            await db.execute(
                text(
                    """INSERT INTO audit(id,tenant_id,user_id,resource_id,action)
                VALUES(gen_random_uuid(),:t,:u,:id,'linkedin.merge.confirmed')"""
                ),
                args,
            )
        return dict(
            state="merged",
            job_id=body.job_id,
            target_id=body.target_id,
            target_type=body.target_type,
            choices=body.choices,
            source="linkedin",
        )

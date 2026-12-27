"""نمایهٔ کور سازمانی. تنها از داخل تراکنش سرویس ورود یا ادغام استفاده می‌شود."""

import json
import re
import unicodedata
from urllib.parse import unquote

import phonenumbers
from sqlalchemy import text

from app.core.config import settings
from app.core.crypto import _decrypt_stored, blind_index_token, decrypt_text
from app.schemas.linkedin import profile_url

IDENTIFIERS = ("email", "phone", "linkedin_url")


def normalize(field, value):
    if not isinstance(value, str) or not value.strip():
        return None
    value = unicodedata.normalize("NFC", value.strip())
    if field == "email":
        local, sep, domain = value.rpartition("@")
        if not sep or not local or not domain or re.search(r"[\s<>@]", local + domain):
            return None
        try:
            return local.casefold() + "@" + domain.lower().encode("idna").decode("ascii").lower()
        except UnicodeError:
            return None
    if field == "linkedin_url":
        url = profile_url(value if "://" in value else "https://" + value)
        return unquote(url).casefold() if url else None
    if field != "phone" or not re.fullmatch(r"[+\d().\s-]+", value):
        return None
    value = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in value)
    if value.startswith("00"):
        value = "+" + value[2:]
    try:
        number = phonenumbers.parse(value, settings.SOURCING_PHONE_REGION)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_possible_number(number):
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def tokens(tenant, data):
    return {
        blind_index_token(f"candidate.v1:{tenant}:{k}:{v}"): k for k in IDENTIFIERS if (v := normalize(k, data.get(k)))
    }


async def lock(db, tenant):
    # تداخل دو ورود با شناسه‌های متفاوت و یک شمارهٔ مشترک هم باید سری شود.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('sourcing:'||CAST(:t AS text),0))"), {"t": str(tenant)}
    )


async def insert_keys(db, rows):
    if rows:
        await db.execute(
            text(
                """INSERT INTO candidate_keys(tenant_id,token,origin_id,owner_id,registered,reserved)
            VALUES(:t,:key,:origin,:owner,:registered,:reserved)
            ON CONFLICT(tenant_id,token,origin_id) DO NOTHING"""
            ),
            rows,
        )


def keys(tenant, owner, origin, registered, values, reserved):
    return [dict(t=tenant, key=k, origin=origin, owner=owner, registered=registered, reserved=reserved) for k in values]


def resume_data(raw):
    data = json.loads(_decrypt_stored(raw) or "{}")
    if not isinstance(data, dict):
        return {}
    personal = data.get("personal_info")
    return personal if isinstance(personal, dict) else {}


async def sync_registered(db, tenant):
    while True:
        dirty = (
            await db.scalars(
                text(
                    """DELETE FROM identity_dirty WHERE tenant_id=:t AND candidate_id IN (
            SELECT candidate_id FROM identity_dirty WHERE tenant_id=:t ORDER BY candidate_id LIMIT 256)
            RETURNING candidate_id"""
                ),
                dict(t=tenant),
            )
        ).all()
        if not dirty:
            break
        args = dict(t=tenant, ids=dirty)
        await db.execute(
            text(
                """DELETE FROM candidate_keys WHERE tenant_id=:t AND registered
            AND origin_id=owner_id AND owner_id=ANY(CAST(:ids AS uuid[]))"""
            ),
            args,
        )
        rows = (
            await db.execute(
                text(
                    """SELECT c.id,c.phone,u.email FROM candidates c JOIN users u ON u.id=c.user_id
            WHERE c.id=ANY(CAST(:ids AS uuid[])) AND u.role='Candidate' AND u.is_active AND u.anonymized_at IS NULL
            AND EXISTS(SELECT FROM applications a WHERE a.tenant_id=:t AND a.candidate_id=c.id)"""
                ),
                args,
            )
        ).all()
        by_id = {r.id: set(tokens(tenant, dict(email=r.email, phone=_decrypt_stored(r.phone)))) for r in rows}
        if by_id:
            for r in await db.execute(
                text(
                    """SELECT candidate_id,parsed_data FROM resumes
                WHERE tenant_id=:t AND candidate_id=ANY(CAST(:ids AS uuid[])) AND parsed_data IS NOT NULL"""
                ),
                dict(t=tenant, ids=list(by_id)),
            ):
                by_id[r.candidate_id].update(tokens(tenant, resume_data(r.parsed_data)))
        await insert_keys(
            db, [item for cid, values in by_id.items() for item in keys(tenant, cid, cid, True, values, False)]
        )


async def sync_sourced(db, tenant):
    # رکوردهای مرحلهٔ پیشین ممکن است چند تطبیق داشته باشند. هیچ‌یک خودکار حذف نمی‌شود.
    while True:
        rows = (
            await db.execute(
                text(
                    """UPDATE sourced_candidates s SET indexed=true WHERE s.tenant_id=:t
            AND s.id IN (SELECT id FROM sourced_candidates WHERE tenant_id=:t AND NOT indexed ORDER BY id LIMIT 256)
            RETURNING id,profile,import_id"""
                ),
                dict(t=tenant),
            )
        ).all()
        if not rows:
            break
        await insert_keys(
            db,
            [
                item
                for row in rows
                for item in keys(
                    tenant,
                    row.id,
                    row.import_id,
                    False,
                    tokens(tenant, json.loads(decrypt_text(row.profile) or "{}")),
                    False,
                )
            ],
        )


async def lookup(db, tenant, data):
    fields = tokens(tenant, data)
    if not fields:
        return {}
    await sync_registered(db, tenant)
    await sync_sourced(db, tenant)
    args = dict(t=tenant, values=list(fields))
    await db.execute(
        text(
            """DELETE FROM candidate_keys k USING sourcing_imports i WHERE k.tenant_id=:t
        AND k.token=ANY(CAST(:values AS text[])) AND i.tenant_id=k.tenant_id AND i.id=k.origin_id
        AND i.expires_at<=clock_timestamp()"""
        ),
        args,
    )
    result = {}
    for row in await db.execute(
        text(
            """SELECT owner_id,registered,token FROM candidate_keys
        WHERE tenant_id=:t AND token=ANY(CAST(:values AS text[])) ORDER BY owner_id,token"""
        ),
        args,
    ):
        result.setdefault((row.owner_id, row.registered), set()).add(fields[row.token])
    return result

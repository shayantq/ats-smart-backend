"""دایرکتوری مجاز استخر؛ جست‌وجوی نام فقط پس از اعمال RLS و رضایت."""

import hashlib
import hmac
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.crypto import decrypt_text
from app.core.pagination import decode_cursor, encode_cursor
from app.core.talent_pools import Actor
from app.schemas.talent_pools import DirectoryQuery


# یک تعریف مشترک برای شمارش و جدول. ورود در تعارض تا تعیین تکلیف عضویت نیست.
MEMBERS = """
SELECT m.pool_id,m.id,m.candidate_id,m.application_id,m.added_at,m.source,
 m.consent_state, m.consent_expires_at,
 (m.consent_state IN ('granted','expiring') AND m.consent_granted_at<=statement_timestamp()
 AND m.consent_expires_at>statement_timestamp()) AS visible
FROM talent_pool_members m WHERE m.tenant_id=:t AND m.removed_at IS NULL
UNION ALL
SELECT s.pool_id,s.id,NULL,NULL,s.added_at,s.source,s.consent_state,i.expires_at,false
FROM sourced_candidates s JOIN sourcing_imports i ON i.id=s.import_id AND i.tenant_id=s.tenant_id
 AND i.pool_id=s.pool_id
WHERE s.tenant_id=:t AND i.state='completed' AND i.expires_at>statement_timestamp()
"""

# افزودن فقط از درخواست‌های همین سازمان ممکن است و رضایت جدید را جعل نمی‌کند.
APPLICANTS = """
SELECT CAST(:p AS uuid) pool_id,a.id,a.candidate_id,a.id application_id,a.created_at added_at,
 a.source,'applicant' consent_state,NULL::timestamptz consent_expires_at,true visible
FROM applications a WHERE a.tenant_id=:t AND a.current_status<>'Draft'
AND pool_visible(:t,a.candidate_id)
AND NOT EXISTS (SELECT FROM talent_pool_members m WHERE m.tenant_id=:t AND m.pool_id=:p
 AND m.candidate_id=a.candidate_id AND m.removed_at IS NULL)
"""


async def counts(db: AsyncSession, actor: Actor, ids: list[UUID]):
    rows = await db.execute(
        text(
            f"""SELECT pool_id,count(*) FROM ({MEMBERS}) d
        WHERE pool_id=ANY(CAST(:ids AS uuid[])) GROUP BY pool_id"""
        ),
        dict(t=actor.tenant, ids=ids),
    )
    return dict(rows.tuples().all())


def normalize(value: str):
    return " ".join(value.casefold().translate(str.maketrans("يكى‌", "یکی ")).split())


async def directory(db: AsyncSession, actor: Actor, pool: UUID, f: DirectoryQuery):
    shape = f.model_dump_json(exclude={"cursor", "limit"})

    def sign(raw: str):
        message = f"directory:1:{actor.tenant}:{actor.user}:{pool}:{shape}:{raw}"
        return raw + "." + hmac.new(settings.SECRET_KEY.encode(), message.encode(), hashlib.sha256).hexdigest()

    params: dict = dict(t=actor.tenant, p=pool)
    tests = ["d.pool_id=:p"]
    if f.applicants:
        tests.append("c.id IS NOT NULL")
    if f.source:
        tests.append("d.source=:source")
        params["source"] = f.source
    if f.consent == "valid":
        tests.append("d.visible")
    if f.consent == "pending":
        tests.append("d.consent_state='pending'")
    if f.tag:
        tests.append(
            """d.visible AND EXISTS (SELECT FROM candidate_tag_links l
          WHERE l.tenant_id=:t AND l.candidate_id=d.candidate_id AND l.tag_id=:tag)"""
        )
        params["tag"] = f.tag
    if f.job:
        tests.append("a.job_id=:job AND d.visible")
        params["job"] = f.job
    for field, op in (("minimum", ">="), ("maximum", "<=")):
        value = getattr(f, field)
        if value is not None:
            tests.append(f"d.visible AND a.score_ai {op} :{field}")
            params[field] = value
    desc = f.sort in ("newest", "highest")
    order = "DESC" if desc else "ASC"
    rank = "d.added_at"
    if f.sort in ("highest", "lowest"):
        rank = "coalesce(CASE WHEN d.visible THEN a.score_ai END," + ("-1" if desc else "101") + ")"
    if f.cursor:
        raw = f.cursor.partition(".")[0]
        if not raw or not f.cursor.isascii() or not hmac.compare_digest(sign(raw), f.cursor):
            raise HTTPException(400, "نشانگر با این فهرست سازگار نیست.")
        params["rank"], params["id"] = decode_cursor(raw)
        tests.append(f"({rank},d.id) {'<' if desc else '>'} (:rank,:id)")
    term = normalize(f.search)
    if term:
        tests.append("d.visible")
    # هیچ نام یا عبارت جست‌وجویی به URL، نشانگر یا متن SQL راه پیدا نمی‌کند.
    sql = f"""SELECT d.id,d.candidate_id,d.application_id,d.added_at,d.source,d.consent_state,
      d.consent_expires_at, {rank} AS position,
      CASE WHEN d.visible THEN c.first_name END AS first_name,
      CASE WHEN d.visible THEN c.last_name END AS last_name,
      CASE WHEN d.visible THEN a.score_ai END AS score,
      CASE WHEN d.visible THEN j.title END AS job,
      CASE WHEN d.visible THEN d.candidate_id END AS tagged
    FROM ({APPLICANTS if f.applicants else MEMBERS}) d
    LEFT JOIN applications a ON a.id=d.application_id AND a.tenant_id=:t AND a.candidate_id=d.candidate_id
    LEFT JOIN jobs j ON j.id=a.job_id AND j.tenant_id=:t
    LEFT JOIN candidates c ON c.id=a.candidate_id AND d.visible AND EXISTS
      (SELECT FROM users v WHERE v.id=c.user_id AND v.is_active AND v.anonymized_at IS NULL AND v.role='Candidate')
    WHERE {' AND '.join(tests)} ORDER BY position {order},d.id {order}"""
    if not term:
        sql += " LIMIT :size"
        params["size"] = f.limit + 1
    items = []
    cursor = None
    tagged = []
    stream = await db.stream(text(sql), params, execution_options={"yield_per": 128})
    try:
        async for record in stream.mappings():
            row = dict(record)
            name = " ".join(decrypt_text(row.pop(k)) or "" for k in ("first_name", "last_name")).strip()
            if term and term not in normalize(name):
                continue
            if len(items) == f.limit:
                last = items[-1]
                cursor = sign(encode_cursor(last["position"], last["id"]))
                break
            if row["tagged"]:
                tagged.append(row["tagged"])
            items.append(dict(row, name=name or None))
    finally:
        await stream.close()
    tags: dict[UUID, list[str]] = {}
    if tagged:
        result = await db.execute(
            text(
                """SELECT l.candidate_id,t.name FROM candidate_tag_links l
        JOIN candidate_tags t ON t.id=l.tag_id AND t.tenant_id=l.tenant_id
        WHERE l.tenant_id=:t AND l.candidate_id=ANY(CAST(:ids AS uuid[])) ORDER BY t.name"""
            ),
            dict(t=actor.tenant, ids=tagged),
        )
        for candidate, tag in result:
            tags.setdefault(candidate, []).append(tag)
    for item in items:
        item.pop("position")
        item["tags"] = tags.get(item.pop("tagged"), [])
    return dict(items=items, next_cursor=cursor)

"""گزارش اولین تماس سازمان، ورودی‌ها و نتیجهٔ درخواست‌های استخدام."""

from datetime import date, datetime, time, timedelta, timezone
from typing import Literal, get_args

from fastapi import HTTPException
from sqlalchemy import text

from app.core.crypto import _decrypt_stored

from app.core.talent_pools import transaction
from app.core.tenancy import system_scope

Channel = Literal[
    "linkedin",
    "portal",
    "referral",
    "job_board",
    "agency",
    "career_site",
    "manual",
    "silver_medalist",
    "talent_pool",
    "unknown",
]


def period(start: date | None, end: date | None):
    last = end or datetime.now(timezone.utc).date()
    first = start or max(date.min, last - timedelta(days=min(29, last.toordinal() - 1)))
    if first > last or last == date.max:
        raise HTTPException(422, "بازهٔ تاریخ نامعتبر است.")
    return datetime.combine(first, time.min, timezone.utc), datetime.combine(
        last + timedelta(days=1), time.min, timezone.utc
    )


# Only aggregate after resolving confirmed identities. A source filter must never
# remove earlier touches before first-touch attribution.
BASE = """
WITH apps AS (
 SELECT id,candidate_id AS person,created_at AS ts,job_id,current_status AS state,
   CASE WHEN lower(trim(source))=ANY(CAST(:channels AS text[])) THEN lower(trim(source)) ELSE 'unknown' END AS channel,
   source_metadata->>'pool_member'='true' AS assisted,
   EXISTS(SELECT FROM verified_referral_sources r WHERE r.tenant_id=:t AND r.application_id=a.id) AS verified
 FROM applications a WHERE tenant_id=:t
), origins AS (
 SELECT o.import_id,o.person_id AS person,o.registered,o.created_at AS ts,o.merged,i.pool_id
 FROM recruitment_origins o JOIN sourcing_imports i ON i.id=o.import_id AND i.tenant_id=o.tenant_id
 WHERE o.tenant_id=:t
), members AS (
 SELECT m.id,m.candidate_id AS person,m.application_id,m.added_at,m.removed_at,
 CASE WHEN lower(trim(m.source))=ANY(CAST(:channels AS text[])) THEN lower(trim(m.source))
 ELSE 'unknown' END AS channel
 FROM talent_pool_members m WHERE m.tenant_id=:t AND m.candidate_id IS NOT NULL
 AND (CAST(:pool AS uuid) IS NULL OR m.pool_id=:pool)
), pool_people AS (
 SELECT person,true AS registered FROM members WHERE :pool IS NOT NULL
 UNION SELECT person,registered FROM origins WHERE pool_id=:pool AND person IS NOT NULL
), touches AS (
 SELECT person,true AS registered,ts,channel,id,false AS imported FROM apps
 UNION ALL
 SELECT person,registered,ts,'linkedin',import_id,true FROM origins WHERE person IS NOT NULL
), first_touch AS (
 SELECT DISTINCT ON (registered,person) registered,person,ts,channel,imported FROM touches
 WHERE :pool IS NULL OR (person,registered) IN (SELECT person,registered FROM pool_people)
 ORDER BY registered,person,ts,id
), scoped AS (
 SELECT a.*,f.channel AS origin FROM apps a JOIN first_touch f ON f.registered AND f.person=a.person
 WHERE CAST(:job AS uuid) IS NULL OR a.job_id=:job
), outcomes AS (
 SELECT person,bool_or(state='Hired') AS hired FROM scoped GROUP BY person
), facts(kind,channel,ts,id,person,registered,state,method,accepted,merged,assisted) AS (
 SELECT 'person',f.channel,f.ts,f.person,f.person,f.registered,
 CASE WHEN o.hired THEN 'Hired' WHEN o.person IS NOT NULL THEN 'applied' ELSE 'sourced' END,
 NULL::text,f.imported,false,false
 FROM first_touch f LEFT JOIN outcomes o ON f.registered AND o.person=f.person
 WHERE f.ts>=:lo AND f.ts<:hi AND (:job IS NULL OR o.person IS NOT NULL)
 UNION ALL
 SELECT k.kind,k.channel,a.ts,a.id,a.person,true,a.state,NULL,false,false,a.assisted
 FROM scoped a CROSS JOIN LATERAL (VALUES ('application',a.origin),
   ('direct',CASE WHEN a.verified THEN 'referral' ELSE a.channel END)) k(kind,channel)
 WHERE a.ts>=:lo AND a.ts<:hi
 UNION ALL
 SELECT 'verified','referral',ts,id,person,true,state,NULL,false,false,assisted FROM scoped
 WHERE verified AND ts>=:lo AND ts<:hi
 UNION ALL
 SELECT 'import','linkedin',i.created_at,i.id,o.person,o.registered,i.state,i.kind,
 o.import_id IS NOT NULL,o.merged,false
 FROM sourcing_imports i LEFT JOIN origins o ON o.import_id=i.id
 WHERE i.tenant_id=:t AND i.created_at>=:lo AND i.created_at<:hi AND (:pool IS NULL OR i.pool_id=:pool)
 AND (:job IS NULL OR (o.registered AND EXISTS(SELECT FROM outcomes WHERE person=o.person)))
 UNION ALL
 SELECT k.kind,m.channel,k.ts,m.id,m.person,true,k.kind,NULL,false,false,false
 FROM members m CROSS JOIN LATERAL (VALUES ('member',m.added_at),('exit',m.removed_at)) k(kind,ts)
 WHERE k.ts>=:lo AND k.ts<:hi AND (:job IS NULL OR EXISTS(SELECT FROM scoped WHERE id=m.application_id))
), filtered AS (
 SELECT *,date_trunc(:bucket,ts AT TIME ZONE 'UTC')::date AS period FROM facts
 WHERE CAST(:source AS text) IS NULL OR channel=:source
)
"""

# The aggregate and detail query use the same fixed predicates and snapshot definitions.
METRICS = {
    "candidates": "kind='person'",
    "sourced": "kind='person' AND accepted",
    "applicants": "kind='person' AND state IN ('applied','Hired')",
    "hired_candidates": "kind='person' AND state='Hired'",
    "applications": "kind='application'",
    "hires": "kind='application' AND state='Hired'",
    "pool_applications": "kind='application' AND assisted",
    "pool_hires": "kind='application' AND assisted AND state='Hired'",
    "submitted": "kind='direct'",
    "submitted_hires": "kind='direct' AND state='Hired'",
    "verified_referrals": "kind='verified'",
    "imports": "kind='import'",
    "accepted": "kind='import' AND accepted",
    "merges": "kind='import' AND merged",
    "duplicates": "kind='import' AND (merged OR state='conflict')",
    "failed": "kind='import' AND state='failed'",
    "conflicts": "kind='import' AND state='conflict'",
    "pdf": "method='pdf'",
    "json": "method='json'",
    "api": "method='api'",
    "memberships": "kind='member'",
    "departures": "kind='exit'",
}
REPORT = text(
    BASE
    + "SELECT channel,period,count(distinct person) FILTER(WHERE kind='member') AS pool_candidates,"
    + ",".join(f"count(*) FILTER(WHERE {condition}) AS {name}" for name, condition in METRICS.items())
    + " FROM filtered GROUP BY GROUPING SETS ((channel),(period)) ORDER BY channel,period"
)


def metrics(row):
    values = {k: v or 0 for k, v in row.items() if k != "channel"}
    for key, numerator, denominator in (
        ("application_rate", "applicants", "candidates"),
        ("hire_rate", "hires", "applications"),
        ("candidate_hire_rate", "hired_candidates", "candidates"),
    ):
        values[key] = round(100 * values[numerator] / values[denominator], 2) if values[denominator] else None
    return {"source": row["channel"], **values}


async def report(db, actor, start, end, source, job, pool=None, metric=None, offset=0):
    lo, hi = period(start, end)
    bucket = "day" if (hi - lo).days <= 92 else "month" if (hi - lo).days <= 1096 else "year"
    args = dict(
        t=actor.tenant,
        u=actor.user,
        lo=lo,
        hi=hi,
        source=source,
        job=job,
        pool=pool,
        channels=list(get_args(Channel)),
        bucket=bucket,
        offset=offset,
    )
    async with transaction(db):
        if job and not await db.scalar(text("SELECT true FROM jobs WHERE tenant_id=:t AND id=:job"), args):
            raise HTTPException(404, "آگهی پیدا نشد.")
        if pool and not await db.scalar(text("SELECT true FROM talent_pools WHERE tenant_id=:t AND id=:pool"), args):
            raise HTTPException(404, "استخر پیدا نشد.")
        if metric is not None:
            if metric not in METRICS:
                raise HTTPException(422, "شاخص نامعتبر است.")
            query = text(
                BASE
                + """, page AS (
                SELECT channel AS source,ts,id,person,registered,state,method FROM filtered WHERE """
                + METRICS[metric]
                + """ ORDER BY ts DESC,id DESC LIMIT 26 OFFSET :offset)
                SELECT page.*,c.first_name,c.last_name FROM page
                LEFT JOIN candidates c ON page.registered AND page.person=c.id
                AND EXISTS(SELECT FROM applications a WHERE a.tenant_id=:t AND a.candidate_id=c.id)
                AND EXISTS(SELECT FROM users u WHERE u.id=c.user_id AND u.is_active AND u.anonymized_at IS NULL
                    AND u.role='Candidate')
                AND NOT EXISTS(SELECT FROM talent_pool_members m WHERE m.tenant_id=:t AND m.candidate_id=c.id
                    AND (m.consent_state IN ('legacy','expired','withdrawn','manual_review')
                    OR m.consent_expires_at<=clock_timestamp()))
                ORDER BY page.ts DESC,page.id DESC"""
            )
            rows = [dict(row) for row in (await db.execute(query, args)).mappings()]
            for row in rows:
                row["name"] = " ".join(_decrypt_stored(row.pop(k)) or "" for k in ("first_name", "last_name")).strip()
            result = dict(items=rows[:25], next=offset + 25 if len(rows) > 25 else None)
        else:
            items = []
            series = []
            for row in (await db.execute(REPORT, args)).mappings():
                data = dict(row)
                point = data.pop("period")
                if point:
                    data.pop("channel")
                    series.append(dict(date=point, **data))
                else:
                    items.append(metrics(data))
            result = dict(
                start=lo.date(), end=(hi - timedelta(days=1)).date(), items=items, series=series, bucket=bucket
            )
        async with system_scope(db):
            await db.execute(
                text(
                    """INSERT INTO audit(id,tenant_id,user_id,resource_id,action)
                VALUES(gen_random_uuid(),:t,:u,coalesce(CAST(:job AS uuid),CAST(:pool AS uuid),:t),:action)"""
                ),
                {**args, "action": "analytics.sources.details" if metric else "analytics.sources.read"},
            )
    return result

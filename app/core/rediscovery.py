"""تطبیق توضیح‌پذیر با شواهد مجاز. این امتیاز تصمیم استخدام نیست."""

from sqlalchemy import select, text

from app.core import matching_engine as engine
from app.core.tenancy import get_tenant_context
from app.core.skill_graph import get_core_skill, match_skills
from app.models import JobTalentSuggestion

GENERIC = frozenset("senior junior mid lead level specialist manager کارشناس ارشد مدیر استخدام".split())


def strings(values):
    if isinstance(values, list):
        return [v.strip() for v in values if isinstance(v, str) and v.strip()]
    return []


def terms(title):
    return engine._extract_significant_words(title) - GENERIC


def criteria(job):
    required = strings(job["skills_required"]) or match_skills(job["description"] or "")
    labels = {}
    for skill in required:
        labels.setdefault(skill.casefold(), skill)
    return labels, terms(job["title"]), (job["required_seniority"] or "").strip().lower()


def score_profile(requirements, profile):
    labels, target, seniority = requirements
    analysis = profile["skill_analysis"]
    analysis = analysis if isinstance(analysis, dict) else {}
    skills = strings(profile["skills"]) + strings(analysis.get("skills"))
    available = {name.casefold() for s in skills for name in (s, get_core_skill(s))}
    # زیرشاخه، شاهد مهارت مادر است. دانستن مهارت مادر شاهد همهٔ زیرشاخه‌ها نیست.
    matched = sorted(labels[s] for s in labels.keys() & available)
    entries = analysis.get("experience_entries")
    titles = []
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict) or item.get("is_valid") is not True:
            continue
        title = item.get("job_title")
        if isinstance(title, str) and target & terms(title):
            titles.append(title)
    if not matched and not titles:
        return None

    # فقط معیارهای تعریف‌شده در مخرج هستند، نه امتیازهای پیش‌فرض موتور برای دادهٔ غایب.
    points = 0.0
    maximum = 0.0
    reasons = []
    if labels:
        maximum += engine.SKILL_MATCH_WEIGHT
        points += engine.SKILL_MATCH_WEIGHT * len(matched) / len(labels)
        if matched:
            reasons.append("مهارت‌های مشترک: " + "، ".join(matched))
    if target:
        maximum += engine.TITLE_MATCH_WEIGHT
        if titles:
            overlap = max(len(target & terms(t)) for t in titles)
            points += engine.TITLE_MATCH_WEIGHT * overlap / len(target)
            reasons.append(f"هم‌پوشانی عنوان شغلی در {len(titles)} سابقهٔ معتبر")
    years = analysis.get("total_experience_years")
    if engine._SENIORITY_YEAR_RANGES.get(seniority, (0,))[0] > 0:
        maximum += engine.SENIORITY_MATCH_WEIGHT
        if isinstance(years, (float, int)) and not isinstance(years, bool) and 0 < years <= 100:
            points += engine._calculate_seniority_match_score(seniority, years)
            reasons.append(f"مجموع سابقهٔ کاری ثبت‌شده: {years:g} سال")
    return max(1, round(100 * points / maximum)), {
        "version": 2,
        "missing_skills": sorted(labels[s] for s in labels.keys() - available),
        "title_overlap": max((sorted(target & terms(t)) for t in titles), key=lambda x: (len(x), x), default=[]),
        "matched_skills": matched,
        "required_count": len(labels),
        "relevant_roles": len(titles),
        "reasons": reasons,
    }


async def apply_verified_receipt(db, tenant, source, receipt, granted_at, expires_at, *, invitations=False):
    """فقط برای سرویس داخلی پس از احراز رضایت صریح تطبیق و نگهداری همین پروفایل."""
    if not get_tenant_context().is_system:
        raise PermissionError("system_only")
    if not granted_at or not expires_at or not receipt:
        raise ValueError("incomplete_receipt")
    return await db.scalar(
        text(
            """INSERT INTO sourced_matching_grants
        SELECT s.tenant_id,s.id,:receipt,:start,least(:end,i.expires_at),:invitations
        FROM sourced_candidates s JOIN sourcing_imports i ON i.id=s.import_id AND i.tenant_id=s.tenant_id
        JOIN talent_pools p ON p.tenant_id=s.tenant_id AND p.id=s.pool_id
        WHERE s.tenant_id=:t AND s.id=:s AND s.indexed AND p.archived_at IS NULL
        AND i.state='completed' AND s.added_at<=:start AND :start<=now() AND least(:end,i.expires_at)>now()
        AND NOT EXISTS (SELECT FROM audit WHERE tenant_id=:t AND resource_id=:receipt
            AND action='crm.matching.source.revoke')
        FOR SHARE OF s,i,p ON CONFLICT DO NOTHING RETURNING receipt"""
        ),
        dict(t=tenant, s=source, receipt=receipt, start=granted_at, end=expires_at, invitations=invitations),
    )


async def revoke_source_receipt(db, tenant, source, receipt):
    if not get_tenant_context().is_system:
        raise PermissionError("system_only")
    return await db.scalar(
        text(
            """DELETE FROM sourced_matching_grants
        WHERE tenant_id=:t AND sourced_id=:s AND receipt=:receipt RETURNING receipt"""
        ),
        dict(t=tenant, s=source, receipt=receipt),
    )


async def suggestions(db, job_id):
    """خواندن فقط در نشست سازمان. سیاست پایگاه داده مجوز جاری را دوباره بررسی می‌کند."""
    model = JobTalentSuggestion
    ctx = get_tenant_context()
    if ctx.scope != "tenant" or not ctx.tenant_id or not ctx.user_id:
        raise PermissionError("tenant_required")
    result = await db.execute(
        select(model).where(model.tenant_id == ctx.tenant_id, model.job_id == job_id).order_by(model.rank).limit(20)
    )
    return result.scalars().all()

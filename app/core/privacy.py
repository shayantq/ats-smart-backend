"""
«حق فراموش شدن» (GDPR، ماده‌ی ۱۷) — ناشناس‌سازی حساب کارجو به‌جای حذف فیزیکی (Hard Delete).

چرا حذف نه؟ ردیف‌های applications/status_history/interviews به کارجو ارجاع دارند و قیف استخدام، نرخ تبدیل و
روند درخواست‌های داشبورد HR (app/routers/analytics.py) از همین ردیف‌ها شمرده می‌شوند. حذف کارجو یا این ردیف‌ها
آمار گذشته‌ی سازمان را جابه‌جا می‌کرد. پس هویت پاک می‌شود و اعداد می‌مانند:

    پاک/تصادفی می‌شود                                   می‌ماند (بدون هویت)
    ───────────────────────────────────────────         ──────────────────────────────────────────
    نام، نام خانوادگی ← «کاربر حذف‌شده» + کد تصادفی      درخواست‌ها، وضعیت‌ها، تاریخچه‌ی وضعیت، تاریخ‌ها
    تلفن، آدرس، تگ‌های مهارت ← NULL                       نمره‌ی هوش مصنوعی هر درخواست
    ایمیل ← deleted-<تصادفی>@anonymized.invalid          تعداد مصاحبه‌ها و ارزیابی‌ها
    رمز ← تصادفی (غیرقابل ورود)، حساب غیرفعال            مهارت‌ها و سال‌های سابقه‌ی رزومه (عدد، بدون شرکت/تاریخ)
    فایل رزومه ← حذف از دیسک/S3، آدرسش هم پاک
    متن خام، داده‌ی استخراج‌شده، ایندکس جستجو ← NULL
    نشست‌ها، دستگاه‌های شناخته‌شده و کش‌های Redis

تراکنشی است: تغییرات دیتابیس یک‌جا commit می‌شوند؛ حذف فایل‌ها و پاک‌سازی Redis فقط بعد از commit موفق انجام
می‌شود (شکست آن‌ها لاگ می‌شود — بدون نام یا مسیر فایل — و ناشناس‌سازی دیتابیس را برنمی‌گرداند).
"""

import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select, delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import delete_cached
from app.core.redis_client import get_redis_client
from app.core.security import hash_password_async
from app.core.sessions import KNOWN_DEVICES_KEY_PREFIX, LOGIN_HISTORY_KEY_PREFIX, revoke_all_sessions
from app.core.storage import get_storage_backend
from app.core.tenancy import system_scope
from app.models import (
    Candidate,
    Resume,
    User,
    DossierReviewEvent,
    DossierAnalysisVersion,
    DossierReviewHead,
    Application,
    DossierReanalysisBatch,
)

logger = logging.getLogger("ats_smart.privacy")

# نسخه‌ی متن رضایت‌نامه‌ی حریم خصوصی فرم ثبت‌نام (frontend/src/pages/RegisterPage.tsx)؛ با تغییر متن، عوض شود
PRIVACY_NOTICE_VERSION = "2026-10"

ANONYMIZED_FIRST_NAME = "کاربر حذف‌شده"
ANONYMIZED_EMAIL_DOMAIN = "anonymized.invalid"
DELETED_FILE_URL_PREFIX = "deleted:"


@dataclass
class AnonymizationResult:
    resumes_cleared: int
    files_deleted: int


def _anonymous_skill_analysis(analysis: dict | None) -> dict | None:
    """فقط اعداد و مهارت‌های عمومی برای آمار؛ سوابق کاری (نام شرکت، عنوان شغلی، تاریخ‌ها) حذف می‌شوند."""
    if not analysis:
        return None
    return {"skills": analysis.get("skills") or [], "total_experience_years": analysis.get("total_experience_years")}


async def anonymize_candidate_account(db: AsyncSession, user: User) -> AnonymizationResult:
    # کار سطح پلتفرم روی داده‌ی خود کاربر (هویتش با توکن تأیید شده): رزومه‌ها و درخواست‌های کارجو در چند سازمان
    # پخش‌اند، پس پالیسی‌های RLS «یک سازمان» برای این عملیات صریحاً کنار گذاشته می‌شوند
    async with system_scope(db):
        candidate = await db.scalar(select(Candidate).where(Candidate.user_id == user.id).with_for_update())
        file_urls: list[str] = []
        resumes: list[Resume] = []
        if candidate is not None:
            await close_account_memberships(db, candidate.id)
            resumes = list(
                (
                    await db.execute(
                        select(Resume).where(Resume.candidate_id == candidate.id).order_by(Resume.id).with_for_update()
                    )
                ).scalars()
            )
            application_ids = list(
                (await db.execute(select(Application.id).where(Application.candidate_id == candidate.id))).scalars()
            )
            if application_ids:
                await db.execute(
                    delete(DossierReviewEvent).where(DossierReviewEvent.application_id.in_(application_ids))
                )
                await db.execute(
                    delete(DossierAnalysisVersion).where(DossierAnalysisVersion.application_id.in_(application_ids))
                )
                await db.execute(delete(DossierReviewHead).where(DossierReviewHead.application_id.in_(application_ids)))
                # گروه‌ها فقط شناسه دارند؛ شناسهٔ همین کارجو از payload رمز‌شده حذف می‌شود.
                batches = (
                    await db.execute(
                        select(DossierReanalysisBatch).where(
                            DossierReanalysisBatch.job_id.in_(
                                select(Application.job_id).where(Application.id.in_(application_ids))
                            )
                        )
                    )
                ).scalars()
                removed = {str(i) for i in application_ids}
                for batch in batches:
                    values = dict(batch.payload)
                    if not removed.intersection(values.get("items", {})):
                        continue
                    values["items"] = {k: v for k, v in values.get("items", {}).items() if k not in removed}
                    batch.payload = values
            for resume in resumes:
                if not resume.file_url.startswith(DELETED_FILE_URL_PREFIX):
                    file_urls.append(resume.file_url)
                resume.file_url = f"{DELETED_FILE_URL_PREFIX}{resume.id}"
                resume.raw_text = None  # ایندکس کور جستجو هم خودکار پاک می‌شود (listener مدل Resume)
                resume.parsed_data = None
                resume.agent_analysis = None
                resume.processing_state = dict(
                    status="failed",
                    stage="privacy",
                    error_code="account_anonymized",
                    attempt_id=str(uuid.uuid4()),
                    expires_at=0,
                )
                resume.skill_analysis = _anonymous_skill_analysis(resume.skill_analysis)
            candidate.first_name = ANONYMIZED_FIRST_NAME
            candidate.last_name = f"#{secrets.token_hex(3)}"
            candidate.phone = None
            candidate.location = None
            candidate.skills = None

        db_user = await db.get(User, user.id)
        if db_user is None:
            raise HTTPException(404, "حساب کارجو پیدا نشد.")
        db_user.email = f"deleted-{uuid.uuid4().hex}@{ANONYMIZED_EMAIL_DOMAIN}"
        db_user.password_hash = await hash_password_async(secrets.token_urlsafe(32))
        db_user.is_active = False
        db_user.anonymized_at = datetime.now(timezone.utc)
        await db.commit()

    # بعد از commit، هر گام جدا محافظت می‌شود و شکست یکی مانع بقیه نیست. ابطال نشست‌ها اول است: مهم‌ترین گام
    # امنیتی (توکن‌های حساب حذف‌شده نباید حتی یک درخواست دیگر کار کنند)
    user_id = str(user.id)
    try:
        await revoke_all_sessions(user_id)
        await get_redis_client().delete(f"{KNOWN_DEVICES_KEY_PREFIX}{user_id}", f"{LOGIN_HISTORY_KEY_PREFIX}{user_id}")
    except Exception as error:  # noqa: BLE001
        logger.error("پاک‌سازی نشست‌های حساب ناشناس‌شده ناموفق بود | user=%s | %s", user_id, type(error).__name__)
    await delete_cached(f"session:user:{user_id}")  # کش کاربر در get_current_user (ایمیل قبلی)

    files_deleted = 0
    for file_url in file_urls:
        try:
            files_deleted += await get_storage_backend().delete_file(file_url)
        except Exception as error:  # noqa: BLE001 - حذف فایل نباید ناشناس‌سازی دیتابیس را خنثی کند
            logger.error("حذف فایل رزومه‌ی حساب ناشناس‌شده ناموفق بود | user=%s | %s", user_id, type(error).__name__)

    logger.info("حساب کارجو ناشناس شد | user=%s | resumes=%d | files=%d", user_id, len(resumes), files_deleted)
    return AnonymizationResult(resumes_cleared=len(resumes), files_deleted=files_deleted)


async def close_account_memberships(db: AsyncSession, candidate_id: uuid.UUID) -> None:
    """فقط برای درخواست حذف حساب خود کارجو در تراکنش سراسری جاری."""
    params = {"candidate": candidate_id}
    held = await db.scalar(
        text(
            """
        SELECT bool_or(legal_hold OR independent_basis) FROM (
            SELECT w.legal_hold,w.independent_basis FROM talent_pool_members m
            JOIN pool_consent_work w ON (w.tenant_id,w.member_id)=(m.tenant_id,m.id)
            WHERE m.candidate_id=:candidate ORDER BY m.id FOR UPDATE OF m,w
        ) locked
        """
        ),
        params,
    )
    if held:
        raise HTTPException(409, "حذف حساب نیاز به بررسی محدودیت نگهداری اطلاعات دارد.")
    await db.execute(
        text(
            """
        WITH revoked AS (
            UPDATE talent_pool_members SET consent_state='withdrawn'
            WHERE candidate_id=:candidate AND consent_state IN ('pending','granted','expiring')
            RETURNING tenant_id,id
        ), scheduled AS (
            UPDATE pool_consent_work w SET lease=NULL,token_hash=NULL,exit_hash=NULL,
                address_hash=NULL,exit_address=NULL,offer=NULL,due_at=now(),erase_after=now(),
                exclusive_resume=NULL
            FROM revoked r WHERE (w.tenant_id,w.member_id)=(r.tenant_id,r.id)
            RETURNING w.tenant_id,w.member_id
        )
        INSERT INTO pool_consent_events(tenant_id,member_id,event,evidence)
        SELECT tenant_id,member_id,kind,'{"method":"account_deletion"}'::jsonb
        FROM scheduled CROSS JOIN (VALUES ('withdrawn'),('anonymization_scheduled')) events(kind)
        """
        ),
        params,
    )

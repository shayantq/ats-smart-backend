"""
جداول فرآیندی و مهارتی سیستم (Process and Skill Tables (ساب تسک دوم)): شامل جداولی که
فرآیندهای اصلی سیستم را مدیریت می‌کنند و همچنین بانک اطلاعاتی مهارت‌های استاندارد بازار کار.
Applications, Interviews, Resumes, Skills
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, event, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.crypto import EncryptedJSON, EncryptedText, blind_index_tokens
from app.models.base import Base, SharedTenantMixin, TenantMixin

if TYPE_CHECKING:
    # فقط برای type-checker/linter؛ در زمان اجرا SQLAlchemy نام‌های رشته‌ای
    # relationship ها را خودش از روی registry مشترک Base پیدا می‌کند
    from app.models.core import Candidate, Job, User
    from app.models.security import StatusHistory


class Application(TenantMixin, Base):
    """
    جدول درخواست‌ها: حلقه‌ی وصل کارجو به پوزیشن شغلی و بورد کانبان.

    current_status همیشه باید یکی از مقادیر ماشین وضعیت باشد (app/core/state_machine.py)
    و تغییرش فقط باید از طریق اندپوینت PUT /api/v1/applications/{id}/status انجام شود
    تا گاردریل‌های ضدپرش (Anti-Skipping) رعایت شوند.
    """

    __tablename__ = "applications"
    source: Mapped[str] = mapped_column(String(32), server_default="unknown")
    source_metadata: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    __table_args__ = (UniqueConstraint("tenant_id", "candidate_id", "id", name="uq_application_candidate_scope"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("jobs.id"), nullable=False)
    candidate_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("candidates.id"), nullable=False)
    # اتصال دقیق به نسخهٔ رزومهٔ همین درخواست؛ رکورد قدیمی بدون نگاشت قطعی خالی می‌ماند.
    resume_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("resumes.id", name="fk_applications_resume_id"), nullable=True
    )
    current_status: Mapped[str] = mapped_column(String(50), default="Draft", nullable=False)
    score_ai: Mapped[int] = mapped_column(Integer, nullable=True)
    # زمان واقعی «ثبت درخواست» (آپلود رزومه) — برای گزارش‌های سری‌زمانی
    # داشبورد تحلیلی (app/routers/analytics.py) استفاده می‌شود. عمداً از
    # updated_at جدا نگه داشته شده چون updated_at با هر تغییر وضعیت روی
    # بورد کانبان بازنویسی می‌شود و تاریخ ثبت اولیه را گم می‌کند.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # آخرین زمان تغییر وضعیت (سرور آن را در هر UPDATE موفق خودکار به‌روز می‌کند)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    job: Mapped["Job"] = relationship()
    candidate: Mapped["Candidate"] = relationship()
    interviews: Mapped[list["Interview"]] = relationship(back_populates="application")
    status_history: Mapped[list["StatusHistory"]] = relationship(back_populates="application")


class Interview(TenantMixin, Base):
    """جدول مصاحبه‌ها: تنظیمات و اطلاعات مربوط به جلسات ارزیابی."""

    __tablename__ = "interviews"
    __table_args__ = (UniqueConstraint("tenant_id", "id", name="uq_interviews_tenant_id_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    application_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("applications.id"), nullable=False)
    interviewer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    # timezone=True عمداً اضافه شد (قبلاً نبود) تا با بقیه‌ی ستون‌های زمانی پروژه
    # (مثل updated_at) هم‌خوان باشد و مقایسه‌ی «۲۴ ساعت پیش از الان» بدون خطای
    # naive/aware ممکن شود (بنگرید app/core/interview_scheduler.py)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)
    meeting_link: Mapped[str] = mapped_column(String(500), nullable=True)
    # مجوز ضبط مستقل از رضایت عمومی ثبت‌نام و وضعیت فرم ارزیابی است.
    room_id: Mapped[str | None] = mapped_column(String(160), unique=True, nullable=True)
    recording_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    consent_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consent_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    consent_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    consent_withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    room_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    room_ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    media_status: Mapped[str] = mapped_column(String(24), nullable=False, server_default="waiting", index=True)
    # وضعیت ترک‌ها و عملیات در حال اجرا با قفل ردیف مصاحبه به‌روز می‌شود.
    media_state: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    recording_ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recording_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # شناسه‌ی کارهای زمان‌بندی‌شده‌ی یادآور (rq-scheduler) برای این جلسه — تا در
    # صورت تغییر زمان یا لغو مصاحبه، بتوان یادآورهای قبلی را cancel کرد
    reminder_job_ids: Mapped[Optional[list[str]]] = mapped_column(ARRAY(String(100)), nullable=True)
    # وضعیت فرم ارزیابی: "Pending" (پیش‌فرض) تا وقتی مصاحبه‌کننده نمره ثبت نکرده،
    # "Completed" بلافاصله بعد از ثبت موفق ارزیابی نهایی
    status: Mapped[str] = mapped_column(String(20), default="Pending", nullable=False)
    # نمرات تخصصی به تفکیک معیار — مثلاً {"technical_skill": 8, "communication": 7}
    evaluation_scores: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # میانگین نمرات evaluation_scores — برای نمایش/مرتب‌سازی سریع، سرور محاسبه می‌کند
    overall_score: Mapped[Optional[float]] = mapped_column(nullable=True)
    feedback_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    evaluated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    application: Mapped["Application"] = relationship(back_populates="interviews")
    interviewer: Mapped["User"] = relationship(foreign_keys=[interviewer_id])


class Resume(TenantMixin, Base):
    """جدول رزومه‌ها: مدیریت فایل‌های فیزیکی آپلود شده."""

    __tablename__ = "resumes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    candidate_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("candidates.id"), nullable=False)
    file_url: Mapped[str] = mapped_column(String(500), nullable=False)
    # متن خام رزومه — رمزشده در دیتابیس (app/core/crypto.py)، در برنامه خودکار باز می‌شود
    raw_text: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    # ایندکس کور جستجوی متن رزومه: HMAC هر کلمه‌ی raw_text (با تغییر raw_text خودکار ساخته می‌شود —
    # بنگرید listener پایین همین فایل)؛ ایندکس GIN ix_resumes_search_tokens_gin
    search_tokens: Mapped[Optional[list[str]]] = mapped_column(ARRAY(Text), nullable=True)
    # خروجی ساختاریافته‌ی ماژول NER (اطلاعات فردی + سوابق تحصیلی + تجربیات شغلی) — رمزشده، چون نام، ایمیل و
    # تلفن استخراج‌شده را دارد؛ به مرحله‌ی بعدی خط لوله‌ی هوش مصنوعی (امتیازدهی) منتقل می‌شود
    parsed_data: Mapped[dict | None] = mapped_column(EncryptedJSON, nullable=True)
    # خروجی موتور مهارت (Skill Engine): مهارت‌های تطبیق‌یافته با گراف مهارت +
    # تحلیل خالص سال‌های سابقه‌ی کاری (بعد از کسر تداخل و فیلتر دوره‌های نامعتبر)
    skill_analysis: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # خروجی یکپارچه‌ی اکوسیستم چندعاملی (app/agents) — رمزشده، چون نام شرکت‌ها و سوابق کاری را دارد
    agent_analysis: Mapped[dict | None] = mapped_column(EncryptedJSON, nullable=True)
    # فقط فرادادهٔ عملیاتی؛ متن، نشانی فایل و دادهٔ شخصی در این ستون قرار نمی‌گیرند.
    processing_state: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    candidate: Mapped["Candidate"] = relationship()


@event.listens_for(Resume.raw_text, "set")
def _rebuild_resume_search_tokens(target: Resume, value: str | None, oldvalue, initiator) -> None:
    """هر بار متن رزومه عوض شود (استخراج متن، ناشناس‌سازی) ایندکس کور جستجو هم از همان متن ساخته می‌شود."""
    target.search_tokens = blind_index_tokens(value)


class Skill(SharedTenantMixin, Base):
    """
    جدول مهارت‌ها: بانک اطلاعاتی مهارت‌های استاندارد بازار کار (tenant_id خالی) به‌علاوه‌ی
    مهارت‌های سفارشی هر سازمان (tenant_id = همان سازمان، فقط برای خودش قابل مشاهده).
    """

    __tablename__ = "skills"
    __table_args__ = (
        # نام مهارت در هر دامنه یکتاست: یک‌بار بین مهارت‌های استاندارد، یک‌بار در هر سازمان
        Index(
            "uq_skills_tenant_name",
            text("COALESCE(tenant_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
            text("lower(name)"),
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)

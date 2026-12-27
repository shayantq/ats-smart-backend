"""
جداول هسته مرکزی سیستم (بخش ۸.۱ مستند فنی):
Users, Companies, Candidates, Jobs
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.crypto import EncryptedText
from app.models.base import Base, TenantMixin


class User(Base):
    """جدول کاربران: اطلاعات پایه و هویتی تمام افراد حاضر در سیستم."""

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("tenant_id", "id", name="uq_users_tenant_id_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(50), nullable=False, default="Candidate")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # سازمانی که کارمند (Admin / HR_Manager / Interviewer) عضو آن است؛ برای کارجو خالی است.
    # در توکن دسترسی به‌صورت Claim «tid» می‌آید — بنگرید app/core/tenancy.py
    tenant_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("companies.id"), nullable=True, index=True
    )
    # حریم خصوصی (docs/privacy/ARCHITECTURE.md): زمان و نسخه‌ی متن رضایت‌نامه‌ای که کاربر هنگام ثبت‌نام تأیید کرد
    data_consent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    data_consent_version: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # «حق فراموش شدن»: زمان ناشناس‌سازی حساب (ردیف حذف نمی‌شود تا آمار قیف استخدام سالم بماند)
    anonymized_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    owned_companies: Mapped[list["Company"]] = relationship(back_populates="owner", foreign_keys="Company.owner_id")
    candidate_profile: Mapped["Candidate"] = relationship(back_populates="user", uselist=False)


class Company(Base):
    """جدول شرکت‌ها: مشخصات سازمان‌های خریدار پلتفرم — هر شرکت یک Tenant مستقل است."""

    __tablename__ = "companies"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    industry: Mapped[str] = mapped_column(String(100), nullable=True)
    logo_url: Mapped[str] = mapped_column(String(500), nullable=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)

    owner: Mapped["User"] = relationship(back_populates="owned_companies", foreign_keys=[owner_id])
    jobs: Mapped[list["Job"]] = relationship(back_populates="company", foreign_keys="Job.company_id")


class Candidate(Base):
    """جدول کارجویان: اطلاعات اختصاصی افرادی که به دنبال شغل هستند."""

    __tablename__ = "candidates"
    source: Mapped[str] = mapped_column(String(32), server_default="unknown")
    source_metadata: Mapped[dict] = mapped_column(JSONB, server_default="{}")

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), unique=True, nullable=False)
    # داده‌های هویتی/تماس رمزشده در دیتابیس (Fernet — app/core/crypto.py)؛ در برنامه خودکار باز می‌شوند.
    # طول ورودی‌ها را اسکیمای API محدود می‌کند (متن رمزشده چند برابر بلندتر است، پس ستون‌ها Text هستند)
    first_name: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    last_name: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    phone: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    # تگ‌های مهارتی که خود کارجو از پروفایلش ثبت می‌کند (بخش پورتال کارجو)
    skills: Mapped[Optional[list[str]]] = mapped_column(ARRAY(String(100)), nullable=True)
    # موقعیت مکانی کارجو — برای موتور نمره‌دهی و رتبه‌بندی رزومه (Matching Score) استفاده می‌شود
    location: Mapped[Optional[str]] = mapped_column(EncryptedText, nullable=True)

    user: Mapped["User"] = relationship(back_populates="candidate_profile")


class Job(TenantMixin, Base):
    """
    جدول مشاغل: آگهی‌های شغلی.

    نکته‌ی مهم: چون هنوز اندپوینتی برای «ساخت شرکت» در پروژه پیاده‌سازی نشده،
    company_id فعلاً اختیاری (nullable) است. در عوض created_by اضافه شده که
    شناسه‌ی کاربری (HR/ادمین) که آگهی را ساخته نگه می‌دارد و طبق معیار پذیرش
    تسک Job Service، در پاسخ ساخت آگهی برگردانده می‌شود.

    مالکیت آگهی از تسک چندمستاجری با tenant_id (TenantMixin) تعیین می‌شود، نه company_id.
    """

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("companies.id"), nullable=True
    )
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)

    title: Mapped[str] = mapped_column(String(255), nullable=False)
    department: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    skills_required: Mapped[Optional[list[str]]] = mapped_column(ARRAY(String(100)), nullable=True)
    salary_range: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="Active", nullable=False)  # Active, Closed
    # فیلدهای زیر برای موتور نمره‌دهی و رتبه‌بندی رزومه (Matching Score) استفاده می‌شوند
    required_seniority: Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True
    )  # Junior, Mid-Level, Senior, Lead
    required_education: Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True
    )  # کارشناسی، کارشناسی ارشد و ...
    location: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    company: Mapped[Optional["Company"]] = relationship(back_populates="jobs", foreign_keys=[company_id])
    creator: Mapped["User"] = relationship()

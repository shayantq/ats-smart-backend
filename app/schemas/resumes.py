"""اسکیمای خروجی مسیرهای رزومه (POST /api/v1/resumes/upload و GET /api/v1/resumes/{resume_id})."""

import uuid
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict


class ResumeUploadResponse(BaseModel):
    """
    ساختار پاسخ موفق (202 Accepted).

    کد 202 عمداً انتخاب شده (نه 200 یا 201): چون پس از ثبت فایل و درخواست،
    پردازش هوش مصنوعی رزومه به‌صورت ناهمگام در پس‌زمینه شروع می‌شود و سرور
    منتظر اتمامش نمی‌ماند.
    """

    application_id: uuid.UUID
    referral_status: str = "independent"
    status: str
    message: str


class ResumeDetailResponse(BaseModel):
    """جزئیات یک رزومه برای HR (GET /api/v1/resumes/{resume_id})."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    candidate_id: uuid.UUID
    tenant_id: uuid.UUID
    file_url: str
    parsed_data: Optional[dict[str, Any]] = None
    skill_analysis: Optional[dict[str, Any]] = None
    # خروجی یکپارچه‌ی عامل ناظر (app/agents/schema.py::UnifiedAnalysis، schema_version=agents-v1)؛ برای رزومه‌های
    # پردازش‌شده پیش از اکوسیستم چندعاملی یا با RESUME_PIPELINE=linear خالی است
    agent_analysis: Optional[dict[str, Any]] = None
    processing_state: Optional[dict[str, Any]] = None

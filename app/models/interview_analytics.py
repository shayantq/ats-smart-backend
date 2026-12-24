"""گزارش جاری هر مصاحبه؛ اطمینان فقط بیانگر کیفیت و دسترسی به داده است."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantMixin


class InterviewAnalytics(TenantMixin, Base):
    __tablename__ = "interview_analytics"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["tenant_id", "interview_id"],
            ["interviews.tenant_id", "interviews.id"],
            name="fk_ia_tenant_interview",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("status IN ('pending','processing','completed','failed')", name="ck_ia_status"),
        sa.CheckConstraint("btrim(analysis_version) <> ''", name="ck_ia_version"),
        sa.CheckConstraint(
            "(status = 'failed') = (failure_code IS NOT NULL) "
            "AND (failure_code IS NULL OR failure_code ~ '^[a-z][a-z0-9_]*$')",
            name="ck_ia_failure",
        ),
        sa.CheckConstraint(
            "(status = 'completed') = (completed_at IS NOT NULL) AND completed_at >= created_at",
            name="ck_ia_completion",
        ),
        sa.CheckConstraint(
            "(status = 'completed') = (timeline IS NOT NULL) AND jsonb_typeof(timeline) = 'array'",
            name="ck_ia_timeline",
        ),
        sa.CheckConstraint(
            "(status = 'completed') = (tags IS NOT NULL) AND jsonb_typeof(tags) = 'array'", name="ck_ia_tags"
        ),
        sa.CheckConstraint(
            "(status = 'completed') = (evidence IS NOT NULL) AND jsonb_typeof(evidence) = 'array'",
            name="ck_ia_evidence",
        ),
        sa.CheckConstraint(
            "(status = 'completed') = (summary IS NOT NULL) AND jsonb_typeof(summary) = 'object'", name="ck_ia_summary"
        ),
        sa.CheckConstraint(
            "(status = 'completed') = (quality_confidence IS NOT NULL) AND jsonb_typeof(quality_confidence) = 'object'",
            name="ck_ia_quality_confidence",
        ),
        sa.CheckConstraint(
            "(status = 'completed') = (module_quality IS NOT NULL) AND jsonb_typeof(module_quality) = 'object'",
            name="ck_ia_module_quality",
        ),
        sa.CheckConstraint(
            "quality_confidence ? 'overall' AND (quality_confidence->'overall' = 'null'::jsonb "
            "OR (jsonb_typeof(quality_confidence->'overall') = 'number' "
            "AND (quality_confidence->>'overall')::numeric BETWEEN 0 AND 100))",
            name="ck_ia_confidence_range",
        ),
    )

    interview_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(sa.String(16), server_default="pending")
    analysis_version: Mapped[str] = mapped_column(sa.String(64))
    failure_code: Mapped[str | None] = mapped_column(sa.String(64))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    # محتوای گزارش در یک تراکنش و فقط در وضعیت تکمیل شده نوشته می‌شود.
    timeline: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    tags: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    evidence: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    summary: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    quality_confidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    module_quality: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))

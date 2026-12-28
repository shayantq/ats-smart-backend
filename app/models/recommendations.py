"""تنظیمات سازمان و پیشنهادهای ماندگار با کلید رویداد تاریخچه."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import JSONB

from app.models.base import Base, TenantMixin
from app.models.talent import applicant, scoped


class JobTalentSuggestion(TenantMixin, Base):
    __tablename__ = "job_talent_suggestions"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "job_id", "rank"),
        UniqueConstraint("tenant_id", "job_id", "candidate_id"),
        UniqueConstraint("tenant_id", "job_id", "sourced_id"),
    )
    job_id: Mapped[UUID]
    candidate_id: Mapped[UUID | None]
    member_id: Mapped[UUID | None]
    sourced_id: Mapped[UUID | None]
    revision: Mapped[UUID]
    rank: Mapped[int]
    score: Mapped[int]
    evidence: Mapped[dict] = mapped_column(JSONB)


class TalentThreshold(TenantMixin, Base):
    __tablename__ = "talent_thresholds"
    __table_args__ = (UniqueConstraint("tenant_id"), scoped("updated_by"))
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    threshold: Mapped[int | None]
    updated_by: Mapped[UUID]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class TalentRecommendation(TenantMixin, Base):
    __tablename__ = "talent_recommendations"
    __table_args__ = (
        applicant(),
        scoped("resolved_by"),
        UniqueConstraint("tenant_id", "id"),
        Index("ix_rec_page", "tenant_id", "status", "created_at", "id"),
        Index("ix_rec_application", "tenant_id", "application_id"),
        Index("ix_rec_candidate", "tenant_id", "candidate_id", "created_at", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "candidate_id", "application_id", "membership_id"],
            ["talent_pool_members." + col for col in ("tenant_id", "candidate_id", "application_id", "id")],
            name="fk_rec_binding",
        ),
    )
    id: Mapped[UUID] = mapped_column(ForeignKey("status_history.id"), primary_key=True)
    candidate_id: Mapped[UUID]
    application_id: Mapped[UUID]
    previous_status: Mapped[str] = mapped_column(String(50))
    score_snapshot: Mapped[int | None]
    threshold_snapshot: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
    status: Mapped[str] = mapped_column(String(12), server_default="pending")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[UUID | None]
    membership_id: Mapped[UUID | None] = mapped_column(ForeignKey("talent_pool_members.id"))

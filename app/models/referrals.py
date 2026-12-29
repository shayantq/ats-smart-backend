"""Tenant-owned referral records. Database triggers enforce history and transitions."""

import secrets
from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKeyConstraint,
    Index,
    Numeric,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantMixin


def referral_code() -> str:
    return secrets.token_urlsafe(16)


Instant = Annotated[datetime, mapped_column(DateTime(timezone=True))]


def scoped(table: str, *columns: str, targets=("id",)):
    return ForeignKeyConstraint(["tenant_id", *columns], [f"{table}.{c}" for c in ("tenant_id", *targets)])


class Record(TenantMixin):
    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    created_at: Mapped[Instant] = mapped_column(server_default=text("clock_timestamp()"))


class ReferralGrant(Record, Base):
    """Capabilities supplement the organization role without granting ATS dashboard access."""

    __tablename__ = "referral_grants"
    user_id: Mapped[UUID]
    capability: Mapped[str]
    granted_by: Mapped[UUID]
    revoked_at: Mapped[Instant | None]
    revoked_by: Mapped[UUID | None]
    __table_args__ = (
        scoped("users", "user_id"),
        scoped("users", "granted_by"),
        scoped("users", "revoked_by"),
        CheckConstraint("capability IN ('employee','finance')"),
        CheckConstraint("(revoked_at IS NULL) = (revoked_by IS NULL) AND revoked_at >= created_at"),
        Index(
            "referral_active_grant",
            "tenant_id",
            "user_id",
            "capability",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )


class ReferralPolicy(Record, Base):
    __tablename__ = "referral_policies"
    job_id: Mapped[UUID | None]
    seniority: Mapped[str | None]
    created_by: Mapped[UUID]
    retired_at: Mapped[Instant | None]
    retired_by: Mapped[UUID | None]
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        scoped("jobs", "job_id"),
        scoped("users", "created_by"),
        scoped("users", "retired_by"),
        CheckConstraint(
            "seniority IS NULL OR (seniority=lower(btrim(seniority)) AND length(seniority) BETWEEN 1 AND 50)"
        ),
        CheckConstraint("(retired_at IS NULL) = (retired_by IS NULL) AND retired_at >= created_at"),
        Index(
            "referral_live_policy",
            "tenant_id",
            "job_id",
            "seniority",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("retired_at IS NULL"),
        ),
    )


class ReferralPolicyVersion(Record, Base):
    __tablename__ = "referral_policy_versions"
    policy_id: Mapped[UUID]
    version: Mapped[int]
    created_by: Mapped[UUID]
    amount: Mapped[Decimal] = mapped_column(Numeric())
    currency: Mapped[str]
    probation_days: Mapped[int]
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        scoped("referral_policies", "policy_id"),
        scoped("users", "created_by"),
        UniqueConstraint("tenant_id", "policy_id", "version"),
        CheckConstraint("version>0 AND probation_days BETWEEN 0 AND 36500"),
        CheckConstraint("amount>0 AND amount<1e18 AND amount=trunc(amount,4) AND currency ~ '^[A-Z]{3}$'"),
    )


class ReferralLink(Record, Base):
    __tablename__ = "referral_links"
    employee_id: Mapped[UUID]
    job_id: Mapped[UUID]
    code: Mapped[str] = mapped_column(default=referral_code, unique=True)
    expires_at: Mapped[Instant | None]
    revoked_at: Mapped[Instant | None]
    clicks: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    registrations: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    applications: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    __table_args__ = (
        scoped("users", "employee_id"),
        scoped("jobs", "job_id"),
        UniqueConstraint("tenant_id", "job_id", "employee_id", "id"),
        CheckConstraint("code ~ '^[A-Za-z0-9_-]{22}$' AND expires_at>created_at AND revoked_at>=created_at"),
        CheckConstraint("clicks>=0 AND registrations>=0 AND applications>=0"),
        Index(
            "referral_live_link",
            "tenant_id",
            "employee_id",
            "job_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )


class Referral(Record, Base):
    """A confirmed attribution, distinct from an unverified submission."""

    __tablename__ = "referrals"
    job_id: Mapped[UUID]
    employee_id: Mapped[UUID]
    candidate_id: Mapped[UUID]
    application_id: Mapped[UUID]
    link_id: Mapped[UUID | None]
    version_id: Mapped[UUID]
    state: Mapped[str] = mapped_column(server_default=text("'attributed'"))
    __table_args__ = (
        scoped("users", "employee_id"),
        scoped("jobs", "job_id"),
        scoped("applications", "job_id", "candidate_id", "application_id", targets=("job_id", "candidate_id", "id")),
        scoped("referral_links", "job_id", "employee_id", "link_id", targets=("job_id", "employee_id", "id")),
        scoped("referral_policy_versions", "version_id"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "employee_id", "id"),
        UniqueConstraint("tenant_id", "application_id"),
        UniqueConstraint("tenant_id", "job_id", "candidate_id"),
        CheckConstraint("state IN ('attributed','applied','interview','offer','hired','rejected','void')"),
        Index("referral_employee_feed", "tenant_id", "employee_id", "created_at", "id"),
    )


class ReferralEvent(Record, Base):
    __tablename__ = "referral_events"
    referral_id: Mapped[UUID]
    kind: Mapped[str]
    operation_id: Mapped[UUID]
    actor_id: Mapped[UUID | None]
    __table_args__ = (
        scoped("referrals", "referral_id"),
        scoped("users", "actor_id"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "operation_id"),
        CheckConstraint(
            "kind IN ('attributed','applied','interview','offer','hired','rejected','void',"
            "'pending','eligible','approved','paid','cancelled')"
        ),
        Index("referral_timeline", "tenant_id", "referral_id", "created_at"),
    )


class ReferralReward(Record, Base):
    __tablename__ = "referral_rewards"
    referral_id: Mapped[UUID]
    employee_id: Mapped[UUID]
    hire_event_id: Mapped[UUID] = mapped_column(unique=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(), server_default=FetchedValue())
    currency: Mapped[str] = mapped_column(server_default=FetchedValue())
    hired_at: Mapped[Instant] = mapped_column(server_default=FetchedValue())
    due_at: Mapped[Instant] = mapped_column(server_default=FetchedValue())
    verified_by: Mapped[UUID | None]
    eligible_at: Mapped[Instant | None]
    approved_at: Mapped[Instant | None]
    approved_by: Mapped[UUID | None]
    state: Mapped[str] = mapped_column(server_default=text("'pending'"))
    actor_id: Mapped[UUID | None]
    operation_id: Mapped[UUID] = mapped_column(server_default=text("gen_random_uuid()"))
    reason: Mapped[str | None]
    __table_args__ = (
        scoped("referrals", "employee_id", "referral_id", targets=("employee_id", "id")),
        scoped("users", "actor_id"),
        scoped("users", "verified_by"),
        scoped("users", "approved_by"),
        scoped("status_history", "hire_event_id"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "referral_id"),
        CheckConstraint("state IN ('pending','eligible','approved','paid','cancelled')"),
        CheckConstraint("due_at>=hired_at AND eligible_at>=due_at AND approved_at>=eligible_at"),
        Index("referral_due", "due_at", "id", postgresql_where=text("state='pending'")),
        Index("referral_queue", "tenant_id", "state", "created_at"),
    )


class ReferralRewardHistory(Record, Base):
    __tablename__ = "referral_reward_history"
    reward_id: Mapped[UUID]
    operation_id: Mapped[UUID]
    previous_state: Mapped[str | None]
    state: Mapped[str]
    actor_id: Mapped[UUID | None]
    reason: Mapped[str | None]
    __table_args__ = (
        scoped("referral_rewards", "reward_id"),
        scoped("users", "actor_id"),
        UniqueConstraint("tenant_id", "operation_id"),
        UniqueConstraint("tenant_id", "reward_id", "state"),
    )


class ReferralPayment(Record, Base):
    __tablename__ = "referral_payments"
    reward_id: Mapped[UUID]
    recorded_by: Mapped[UUID]
    operation_id: Mapped[UUID]
    reference: Mapped[str]
    paid_at: Mapped[Instant]
    __table_args__ = (
        scoped("referral_rewards", "reward_id"),
        scoped("users", "recorded_by"),
        UniqueConstraint("tenant_id", "reward_id"),
        UniqueConstraint("tenant_id", "operation_id"),
        UniqueConstraint("tenant_id", "reference"),
        CheckConstraint("reference=btrim(reference) AND length(reference) BETWEEN 1 AND 128 AND paid_at<=created_at"),
    )


class ReferralOutbox(Record, Base):
    __tablename__ = "referral_outbox"
    outcome: Mapped[str] = mapped_column(server_default=text("'queued'"))
    retry_after: Mapped[Instant | None]
    event_id: Mapped[UUID]
    channel: Mapped[str]
    due_at: Mapped[Instant] = mapped_column(server_default=text("now()"))
    lease: Mapped[UUID | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    completed_at: Mapped[Instant | None]
    __table_args__ = (
        scoped("referral_events", "event_id"),
        UniqueConstraint("tenant_id", "event_id", "channel"),
        CheckConstraint("channel IN ('in_app','email') AND attempts>=0"),
        Index("referral_dispatch", "due_at", "id", postgresql_where=text("completed_at IS NULL")),
    )

"""ساختار مدیریت استعدادها. مالکیت کارجو از طریق درخواست استخدام احراز می‌شود."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.core.crypto import EncryptedText
from app.models.base import Base, TenantMixin


def scoped(column, table="users", **options):
    return ForeignKeyConstraint(["tenant_id", column], [f"{table}.tenant_id", f"{table}.id"], **options)


def applicant():
    return ForeignKeyConstraint(
        ["tenant_id", "candidate_id", "application_id"],
        ["applications.tenant_id", "applications.candidate_id", "applications.id"],
    )


class Record(TenantMixin):
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)


class Created(Record):
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Editable(Created):
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), server_onupdate=FetchedValue()
    )


class Applicant:
    application_id: Mapped[uuid.UUID]
    candidate_id: Mapped[uuid.UUID]


class TalentPool(Editable, Base):
    __tablename__ = "talent_pools"
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str | None] = mapped_column(EncryptedText)
    created_by: Mapped[uuid.UUID]
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        scoped("created_by"),
        UniqueConstraint("tenant_id", "id"),
        CheckConstraint("name ~ '[^[:space:]]'", name="ck_pool_name"),
        CheckConstraint("archived_at >= created_at", name="ck_pool_archive"),
        Index(
            "uq_pool_live_name",
            "tenant_id",
            func.lower(func.btrim(name)),
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
        Index("ix_pool_cursor", "tenant_id", "created_at", "id"),
    )


class TalentPoolMember(Record, Base):
    __tablename__ = "talent_pool_members"
    candidate_id: Mapped[uuid.UUID | None]
    application_id: Mapped[uuid.UUID | None]
    pool_id: Mapped[uuid.UUID]
    source: Mapped[str] = mapped_column(String(64))
    added_by: Mapped[uuid.UUID]
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    consent_state: Mapped[str] = mapped_column(server_default=text("'pending'"))
    consent_granted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_version: Mapped[str | None] = mapped_column(String(80))
    consent_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by: Mapped[uuid.UUID | None]
    __table_args__ = (
        applicant(),
        scoped("pool_id", "talent_pools"),
        scoped("added_by"),
        scoped("removed_by"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "candidate_id", "application_id", "id", name="uq_member_binding"),
        Index("ix_member_account", "candidate_id", "tenant_id", postgresql_where=text("candidate_id IS NOT NULL")),
        CheckConstraint(
            "CASE WHEN consent_state='anonymized' THEN candidate_id IS NULL AND application_id IS NULL "
            "AND removed_at IS NOT NULL ELSE candidate_id IS NOT NULL AND application_id IS NOT NULL END",
            name="ck_member_identity",
        ),
        CheckConstraint("source ~ '[^[:space:]]' AND consent_version ~ '[^[:space:]]'", name="ck_member_source"),
        CheckConstraint(
            "consent_state IN ('legacy','pending','granted','expiring','expired','withdrawn','manual_review',"
            "'anonymized') AND (consent_state NOT IN ('granted','expiring') OR (consent_version IS NOT NULL AND "
            "consent_granted_at IS NOT NULL AND consent_expires_at IS NOT NULL AND "
            "consent_granted_at < consent_expires_at AND isfinite(consent_expires_at) "
            "AND isfinite(consent_granted_at)))",
            name="ck_member_consent",
        ),
        CheckConstraint(
            "removed_at >= added_at AND (removed_at IS NOT NULL OR removed_by IS NULL)", name="ck_member_end"
        ),
        Index(
            "uq_member_open",
            "tenant_id",
            "pool_id",
            "candidate_id",
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
        ),
        Index("ix_member_cursor", "tenant_id", "pool_id", "added_at", "id"),
        Index("ix_member_history", "tenant_id", "candidate_id", "added_at", "id"),
        Index("ix_member_expiry", "tenant_id", "consent_expires_at", "id", postgresql_where=text("removed_at IS NULL")),
    )


class CandidateNote(Applicant, Editable, Base):
    __tablename__ = "candidate_notes"
    author_id: Mapped[uuid.UUID]
    content: Mapped[str] = mapped_column(EncryptedText)
    is_private: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    mentions: Mapped[list["CandidateNoteMention"]] = relationship(cascade="all, delete-orphan", passive_deletes=True)
    __table_args__ = (
        applicant(),
        scoped("author_id"),
        UniqueConstraint("tenant_id", "id"),
        CheckConstraint("content ~ '[^[:space:]]'", name="ck_note_content"),
        Index("ix_note_cursor", "tenant_id", "candidate_id", "created_at", "id"),
    )

    @validates("content")
    def validate_content(self, key, value):
        if not value.strip():
            raise ValueError("empty_note")
        return value


class CandidateNoteMention(Created, Base):
    __tablename__ = "candidate_note_mentions"
    note_id: Mapped[uuid.UUID]
    user_id: Mapped[uuid.UUID]
    __table_args__ = (
        scoped("note_id", "candidate_notes", ondelete="CASCADE"),
        scoped("user_id"),
        UniqueConstraint("tenant_id", "note_id", "user_id"),
        Index("ix_mention_user", "tenant_id", "user_id", "created_at", "id"),
    )


class CandidateTag(Created, Base):
    __tablename__ = "candidate_tags"
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(EncryptedText)
    created_by: Mapped[uuid.UUID]
    __table_args__ = (
        scoped("created_by"),
        UniqueConstraint("tenant_id", "id"),
        CheckConstraint("name ~ '[^[:space:]]'", name="ck_tag_name"),
        Index("uq_tag_name", "tenant_id", func.lower(func.btrim(name)), unique=True),
        Index("ix_tag_cursor", "tenant_id", "created_at", "id"),
    )


class CandidateTagLink(Applicant, Created, Base):
    __tablename__ = "candidate_tag_links"
    tag_id: Mapped[uuid.UUID]
    added_by: Mapped[uuid.UUID]
    __table_args__ = (
        applicant(),
        scoped("tag_id", "candidate_tags"),
        scoped("added_by"),
        UniqueConstraint("tenant_id", "candidate_id", "tag_id"),
        Index("ix_tag_link_cursor", "tenant_id", "candidate_id", "created_at", "id"),
        Index("ix_tag_candidates", "tenant_id", "tag_id", "candidate_id"),
    )

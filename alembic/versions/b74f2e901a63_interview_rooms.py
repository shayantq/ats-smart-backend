"""اتاق داخلی مصاحبه، رضایت مستقل و وضعیت پایدار ضبط."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b74f2e901a63"
down_revision = "a61d3e947b22"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("room_id", "recording_url", "consent_version"):
        length = {"room_id": 160, "recording_url": 500, "consent_version": 40}[name]
        op.add_column("interviews", sa.Column(name, sa.String(length), nullable=True))
    op.add_column("interviews", sa.Column("consent_user_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_interviews_consent_user", "interviews", "users", ["consent_user_id"], ["id"])
    for name in (
        "consent_accepted_at",
        "consent_withdrawn_at",
        "room_opened_at",
        "room_ended_at",
        "recording_ready_at",
        "recording_published_at",
    ):
        op.add_column("interviews", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.add_column("interviews", sa.Column("media_status", sa.String(24), nullable=False, server_default="waiting"))
    op.add_column("interviews", sa.Column("media_state", postgresql.JSONB(), nullable=True))
    op.create_unique_constraint("uq_interviews_room_id", "interviews", ["room_id"])
    op.create_index("ix_interviews_media_status", "interviews", ["media_status"])


def downgrade():
    op.drop_index("ix_interviews_media_status", table_name="interviews")
    op.drop_constraint("uq_interviews_room_id", "interviews", type_="unique")
    op.drop_constraint("fk_interviews_consent_user", "interviews", type_="foreignkey")
    for name in (
        "recording_published_at",
        "recording_ready_at",
        "media_state",
        "media_status",
        "room_ended_at",
        "room_opened_at",
        "consent_withdrawn_at",
        "consent_accepted_at",
        "consent_user_id",
        "consent_version",
        "recording_url",
        "room_id",
    ):
        op.drop_column("interviews", name)

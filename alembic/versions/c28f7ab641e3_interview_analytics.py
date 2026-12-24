"""ذخیره گزارش مصاحبه با جداسازی سازمانی."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "c28f7ab641e3"
down_revision = "b74f2e901a63"
branch_labels = None
depends_on = None


def upgrade():
    op.create_unique_constraint("uq_interviews_tenant_id_id", "interviews", ["tenant_id", "id"])
    op.create_table(
        "interview_analytics",
        sa.Column("interview_id", UUID(), primary_key=True),
        sa.Column("tenant_id", UUID(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("analysis_version", sa.String(64), nullable=False),
        sa.Column("failure_code", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("timeline", JSONB()),
        sa.Column("tags", JSONB()),
        sa.Column("evidence", JSONB()),
        sa.Column("summary", JSONB()),
        sa.Column("quality_confidence", JSONB()),
        sa.Column("module_quality", JSONB()),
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
    op.create_index("ix_interview_analytics_tenant_id", "interview_analytics", ["tenant_id"])
    op.execute("ALTER TABLE interview_analytics ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON interview_analytics FROM ats_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON interview_analytics TO ats_app")
    own = "app_current_scope() = 'tenant' AND tenant_id = app_current_tenant()"
    op.execute(f"CREATE POLICY ia_tenant ON interview_analytics USING ({own}) WITH CHECK ({own})")


def downgrade():
    op.drop_table("interview_analytics")
    op.drop_constraint("uq_interviews_tenant_id_id", "interviews", type_="unique")

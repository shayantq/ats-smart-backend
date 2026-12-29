"""Expose verified application identifiers only to active recruitment managers."""

from alembic import op

revision = "c85410e89b7a"
down_revision = "a6c15e73bf28"


def upgrade():
    op.execute(
        """CREATE VIEW verified_referral_sources WITH (security_barrier=true) AS
       SELECT r.tenant_id,r.application_id FROM referrals r
       JOIN referral_decisions d ON d.tenant_id=r.tenant_id AND d.referral_id=r.id AND d.application_id=r.application_id
       WHERE d.reason='verified' AND r.state<>'void' AND app_current_scope()='tenant'
       AND r.tenant_id=app_current_tenant() AND EXISTS(
         SELECT FROM users u WHERE u.id=app_current_user_id() AND u.tenant_id=r.tenant_id
         AND u.role IN ('Admin','HR_Manager') AND u.is_active AND u.anonymized_at IS NULL)"""
    )
    op.execute("REVOKE ALL ON verified_referral_sources FROM PUBLIC")
    op.execute("GRANT SELECT ON verified_referral_sources TO ats_app")


def downgrade():
    op.execute("DROP VIEW verified_referral_sources")

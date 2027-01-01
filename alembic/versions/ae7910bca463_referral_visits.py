"""ثبت یکتای بازدید معرفی بدون دادهٔ هویتی."""

from alembic import op

revision = "ae7910bca463"
down_revision = "f412d936eb08"


def upgrade():
    op.execute("""
        CREATE TABLE referral_visits(
          tenant_id uuid NOT NULL, link_id uuid NOT NULL, visit_id uuid NOT NULL,
          job_id uuid NOT NULL, employee_id uuid NOT NULL, valid_until timestamptz NOT NULL,
          PRIMARY KEY (tenant_id,link_id,visit_id),
          FOREIGN KEY (tenant_id,job_id,employee_id,link_id)
            REFERENCES referral_links(tenant_id,job_id,employee_id,id) ON DELETE CASCADE)
    """)
    op.execute("CREATE INDEX referral_visit_expiry ON referral_visits(valid_until)")
    op.execute("ALTER TABLE referral_visits ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON referral_visits FROM PUBLIC,ats_app")


def downgrade():
    op.execute("DROP TABLE referral_visits")

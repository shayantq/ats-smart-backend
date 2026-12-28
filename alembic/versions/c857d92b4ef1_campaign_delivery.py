"""Durable delivery attempts and consent-gated engagement."""

from alembic import op

revision = "c857d92b4ef1"
down_revision = "b7de8fc916a3"


def upgrade():
    op.execute("ALTER TABLE campaign_permissions ADD tracking boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE campaign_dispatch ADD lease uuid, ADD available_at timestamptz NOT NULL DEFAULT now()")
    op.execute(
        "ALTER TABLE campaign_recipients ADD attempts int NOT NULL DEFAULT 0, ADD retry_at timestamptz,"
        " ADD attempt uuid, ADD accepted_at timestamptz, ADD delivered_at timestamptz,"
        " ADD failure text, ADD invitation uuid REFERENCES job_invitations(id) ON DELETE SET NULL,"
        " ADD tracked boolean NOT NULL DEFAULT false, ADD UNIQUE(tenant_id,campaign_id,id)"
    )
    op.execute(
        """CREATE INDEX campaign_ready ON campaign_recipients(tenant_id,campaign_id,retry_at,id)
        WHERE state='pending'"""
    )
    op.execute("CREATE UNIQUE INDEX campaign_attempt ON campaign_recipients(attempt) WHERE attempt IS NOT NULL")
    op.execute("CREATE INDEX campaign_stale ON campaign_recipients(updated_at) WHERE state='claimed'")
    op.execute(
        """CREATE TABLE campaign_events(
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),tenant_id uuid NOT NULL,campaign_id uuid NOT NULL,
        recipient uuid NOT NULL,kind text NOT NULL CHECK(kind IN ('open','click','unsubscribe','delivered','bounce')),
        occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        FOREIGN KEY(tenant_id,campaign_id,recipient) REFERENCES campaign_recipients(tenant_id,campaign_id,id))"""
    )
    op.execute(
        """CREATE UNIQUE INDEX campaign_single ON campaign_events(recipient,kind)
        WHERE kind IN ('unsubscribe','delivered','bounce')"""
    )
    op.execute("CREATE INDEX campaign_counts ON campaign_events(tenant_id,campaign_id,kind,recipient,occurred_at)")
    op.execute("ALTER TABLE campaign_events ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON campaign_events FROM PUBLIC,ats_app")


def downgrade():
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM campaign_recipients WHERE attempts>0)
        OR EXISTS(SELECT FROM campaign_permissions WHERE tracking) THEN RAISE EXCEPTION 'Delivery history';
        END IF; END $$"""
    )
    op.execute("DROP TABLE campaign_events")
    op.execute("DROP INDEX campaign_stale, campaign_ready")
    op.execute(
        "ALTER TABLE campaign_recipients DROP CONSTRAINT campaign_recipients_tenant_id_campaign_id_id_key,"
        " DROP attempts,DROP retry_at,DROP attempt,DROP accepted_at,DROP delivered_at,"
        " DROP failure,DROP invitation,DROP tracked"
    )
    op.execute("ALTER TABLE campaign_permissions DROP tracking")
    op.execute("ALTER TABLE campaign_dispatch DROP lease,DROP available_at")

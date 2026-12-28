"""Campaign lifecycle, purpose-specific permission and immutable audience."""

from alembic import op

revision = "b7de8fc916a3"
down_revision = "a6f231d87bc4"
TABLES = (
    "campaign_permissions",
    "campaign_suppressions",
    "talent_campaigns",
    "campaign_versions",
    "campaign_recipients",
    "campaign_dispatch",
)


def upgrade():
    op.execute(
        """CREATE TABLE campaign_permissions(
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),tenant_id uuid NOT NULL,member_id uuid,sourced_id uuid,
      address text NOT NULL,granted_at timestamptz NOT NULL,expires_at timestamptz NOT NULL,
      CHECK(num_nonnulls(member_id,sourced_id)=1 AND isfinite(expires_at) AND granted_at<expires_at),
      UNIQUE(tenant_id,id), UNIQUE(tenant_id,member_id), UNIQUE(tenant_id,sourced_id),
      FOREIGN KEY(tenant_id,member_id) REFERENCES talent_pool_members(tenant_id,id) ON DELETE CASCADE,
      FOREIGN KEY(tenant_id,sourced_id) REFERENCES sourced_candidates(tenant_id,id) ON DELETE CASCADE)"""
    )
    op.execute("CREATE INDEX ix_campaign_grant_address ON campaign_permissions(tenant_id,address)")
    op.execute(
        """CREATE TABLE campaign_suppressions(
      tenant_id uuid REFERENCES companies(id),address text,created_at timestamptz DEFAULT now(),
      PRIMARY KEY(tenant_id,address))"""
    )
    op.execute(
        """CREATE TABLE talent_campaigns(
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL, created_by uuid NOT NULL,
      created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      revision int NOT NULL DEFAULT 1,version int NOT NULL DEFAULT 1, state text NOT NULL DEFAULT 'draft',
      approved_by uuid,approved_at timestamptz,scheduled_at timestamptz,
      UNIQUE(tenant_id,id), UNIQUE(tenant_id,id,version),
      FOREIGN KEY(tenant_id,created_by) REFERENCES users(tenant_id,id),
      FOREIGN KEY(tenant_id,approved_by) REFERENCES users(tenant_id,id),
      CHECK(state IN ('draft','approved','scheduled','running','paused','cancelled','completed')),
      CHECK(state IN ('draft','cancelled') OR (approved_at IS NOT NULL AND approved_by IS NOT NULL)),
      CHECK(state NOT IN ('scheduled','running','paused') OR isfinite(scheduled_at) AND scheduled_at IS NOT NULL))"""
    )
    op.execute("CREATE INDEX ix_campaign_page ON talent_campaigns(tenant_id,created_at DESC,id DESC)")
    op.execute(
        """CREATE TABLE campaign_versions(
      tenant_id uuid NOT NULL,campaign_id uuid NOT NULL,version int NOT NULL CHECK(version>0),
      author uuid NOT NULL,created_at timestamptz DEFAULT now(),content jsonb NOT NULL,
      PRIMARY KEY(tenant_id,campaign_id,version),
      FOREIGN KEY(tenant_id,campaign_id) REFERENCES talent_campaigns(tenant_id,id),
      FOREIGN KEY(tenant_id,author) REFERENCES users(tenant_id,id))"""
    )
    op.execute(
        """CREATE TABLE campaign_recipients(
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),tenant_id uuid NOT NULL,campaign_id uuid NOT NULL,
      version int NOT NULL,permission_id uuid,address text,source text NOT NULL,kind text NOT NULL,
      state text NOT NULL DEFAULT 'pending',updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
      CHECK(kind IN ('registered','sourced')),
      CHECK(state IN ('pending','claimed','sent','delivered','failed','uncertain','suppressed','cancelled')),
      UNIQUE(tenant_id,campaign_id,address),
      FOREIGN KEY(tenant_id,campaign_id,version) REFERENCES campaign_versions(tenant_id,campaign_id,version),
      FOREIGN KEY(tenant_id,permission_id) REFERENCES campaign_permissions(tenant_id,id))"""
    )
    op.execute("CREATE INDEX ix_campaign_recipients ON campaign_recipients(tenant_id,campaign_id,state,id)")
    op.execute("CREATE INDEX ix_campaign_permission ON campaign_recipients(tenant_id,permission_id)")
    op.execute(
        """CREATE TABLE campaign_dispatch(
      tenant_id uuid NOT NULL,campaign_id uuid NOT NULL,version int NOT NULL,due_at timestamptz NOT NULL,
      revision int NOT NULL,PRIMARY KEY(tenant_id,campaign_id),
      FOREIGN KEY(tenant_id,campaign_id,version) REFERENCES talent_campaigns(tenant_id,id,version))"""
    )
    op.execute("CREATE INDEX ix_campaign_due ON campaign_dispatch(due_at,campaign_id)")
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC,ats_app")
    for table in ("talent_campaigns", "campaign_versions"):
        op.execute(f"GRANT SELECT ON {table} TO ats_app")
        op.execute(
            f"""CREATE POLICY campaign_manager ON {table} FOR SELECT TO ats_app USING (
          app_current_scope()='tenant' AND tenant_id=app_current_tenant() AND EXISTS(
          SELECT FROM users WHERE id=app_current_user_id() AND tenant_id=app_current_tenant()
          AND is_active AND role IN ('Admin','HR_Manager')))"""
        )
    op.execute(
        """CREATE FUNCTION campaign_retire() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
      SET search_path=pg_catalog AS $$ BEGIN
      IF TG_TABLE_NAME='campaign_permissions' THEN
        UPDATE public.campaign_recipients SET permission_id=NULL,address=NULL,updated_at=clock_timestamp(),
          state=CASE WHEN state IN ('pending','claimed') THEN 'suppressed' ELSE state END
          WHERE tenant_id=OLD.tenant_id AND permission_id=OLD.id;
        INSERT INTO public.audit(id,tenant_id,resource_id,action)
          VALUES(gen_random_uuid(),OLD.tenant_id,OLD.id,'crm.campaign.revoked');
      ELSIF TG_TABLE_NAME='talent_pool_members' THEN
        DELETE FROM public.campaign_permissions WHERE tenant_id=OLD.tenant_id AND member_id=OLD.id;
      ELSE
        DELETE FROM public.campaign_permissions WHERE tenant_id=OLD.tenant_id AND sourced_id=OLD.id;
      END IF;
      IF TG_OP='DELETE' THEN RETURN OLD; END IF; RETURN NEW; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION campaign_retire() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER campaign_retire BEFORE DELETE ON campaign_permissions
        FOR EACH ROW EXECUTE FUNCTION campaign_retire()"""
    )
    op.execute(
        """CREATE TRIGGER campaign_retire BEFORE UPDATE ON talent_pool_members FOR EACH ROW
        WHEN (NEW.removed_at IS NOT NULL OR NEW.consent_state NOT IN ('granted','expiring')
        OR NEW.consent_granted_at IS DISTINCT FROM OLD.consent_granted_at
        OR NEW.candidate_id IS DISTINCT FROM OLD.candidate_id) EXECUTE FUNCTION campaign_retire()"""
    )
    op.execute(
        """CREATE TRIGGER campaign_retire BEFORE UPDATE OF profile,pool_id ON sourced_candidates
        FOR EACH ROW EXECUTE FUNCTION campaign_retire()"""
    )


def downgrade():
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM talent_campaigns) OR EXISTS(SELECT FROM campaign_permissions)
       OR EXISTS(SELECT FROM campaign_suppressions) THEN RAISE EXCEPTION 'Campaign history; downgrade refused';
       END IF; END $$"""
    )
    for table in ("talent_pool_members", "sourced_candidates", "campaign_permissions"):
        op.execute(f"DROP TRIGGER campaign_retire ON {table}")
    op.execute("DROP FUNCTION campaign_retire()")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")

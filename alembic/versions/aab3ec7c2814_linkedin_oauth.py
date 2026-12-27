"""اتصال شخصی لینکدین در محدودهٔ سازمان."""

from alembic import op

revision = "aab3ec7c2814"
down_revision = "f12c09b873ae"
branch_labels = depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    op.execute(
        """CREATE TABLE linkedin_connections (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id uuid NOT NULL REFERENCES companies(id), user_id uuid NOT NULL,
        UNIQUE(tenant_id,user_id), FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id) ON DELETE CASCADE,
        state text NOT NULL DEFAULT 'disconnected' CHECK(state IN ('connected','disconnected','revoked')),
        attempt uuid, version uuid NOT NULL DEFAULT gen_random_uuid(),
        credentials text, expires_at timestamptz, refresh_until timestamptz,
        busy uuid, busy_until timestamptz,
        CHECK ((busy IS NULL)=(busy_until IS NULL)),
        CHECK (CASE WHEN state='connected' THEN credentials IS NOT NULL AND expires_at IS NOT NULL
            ELSE credentials IS NULL AND expires_at IS NULL AND refresh_until IS NULL AND busy IS NULL END)
    )"""
    )
    op.execute("ALTER TABLE linkedin_connections ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON linkedin_connections FROM PUBLIC,ats_app")
    op.execute(
        """GRANT SELECT(id,tenant_id,user_id,state,expires_at,refresh_until)
        ON linkedin_connections TO ats_app"""
    )
    op.execute(
        """CREATE POLICY linkedin_owner ON linkedin_connections FOR SELECT TO ats_app USING (
        app_current_scope()='tenant' AND tenant_id=app_current_tenant() AND user_id=app_current_user_id()
        AND EXISTS(SELECT FROM users u WHERE u.id=app_current_user_id() AND u.tenant_id=app_current_tenant()
        AND u.is_active AND u.anonymized_at IS NULL AND u.role IN ('Admin','HR_Manager')))"""
    )
    op.execute(
        """CREATE FUNCTION linkedin_disable() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $$ BEGIN
        WITH removed AS (
            DELETE FROM public.linkedin_connections WHERE user_id=OLD.id AND tenant_id=OLD.tenant_id
            RETURNING id,tenant_id,user_id
        ) INSERT INTO public.audit(id,tenant_id,user_id,resource_id,action)
          SELECT gen_random_uuid(),tenant_id,user_id,id,'linkedin.disabled' FROM removed;
        RETURN NEW; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION linkedin_disable() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER linkedin_disable BEFORE UPDATE OF role,is_active,tenant_id,anonymized_at ON users
        FOR EACH ROW WHEN (OLD.tenant_id IS DISTINCT FROM NEW.tenant_id OR NOT NEW.is_active
        OR NEW.anonymized_at IS NOT NULL OR NEW.role NOT IN ('Admin','HR_Manager'))
        EXECUTE FUNCTION linkedin_disable()"""
    )


def downgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    op.execute("LOCK TABLE linkedin_connections IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM linkedin_connections WHERE state='connected') THEN
        RAISE EXCEPTION 'Disconnect LinkedIn accounts before downgrade'; END IF; END $$"""
    )
    op.execute("DROP TRIGGER linkedin_disable ON users")
    op.execute("DROP FUNCTION linkedin_disable()")
    op.execute("DROP TABLE linkedin_connections")

"""Separate verified matching scope for imported profiles."""

from alembic import op

revision = "f51ea204bd13"
down_revision = "e713c9ad425b"


def upgrade():
    op.execute("ALTER TABLE sourced_candidates ADD CONSTRAINT uq_matching_source UNIQUE(tenant_id,id)")
    op.execute(
        """CREATE TABLE sourced_matching_grants(
        tenant_id uuid NOT NULL, sourced_id uuid NOT NULL, receipt uuid NOT NULL UNIQUE,
        granted_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
        CHECK(isfinite(granted_at) AND isfinite(expires_at) AND granted_at<expires_at),
        PRIMARY KEY(tenant_id,sourced_id),
        FOREIGN KEY(tenant_id,sourced_id) REFERENCES sourced_candidates(tenant_id,id) ON DELETE CASCADE)"""
    )
    op.execute("ALTER TABLE sourced_matching_grants ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON sourced_matching_grants FROM PUBLIC,ats_app")
    op.execute(
        """CREATE VIEW matching_sources AS
        SELECT s.tenant_id,s.id,s.profile FROM sourced_candidates s
        JOIN sourced_matching_grants g ON (g.tenant_id,g.sourced_id)=(s.tenant_id,s.id)
        JOIN sourcing_imports i ON (i.tenant_id,i.id)=(s.tenant_id,s.import_id)
        JOIN talent_pools p ON (p.tenant_id,p.id)=(s.tenant_id,s.pool_id)
        WHERE s.indexed AND g.granted_at>=s.added_at AND g.granted_at<=statement_timestamp()
        AND least(g.expires_at,i.expires_at)>statement_timestamp()
        AND i.state='completed' AND p.archived_at IS NULL"""
    )
    op.execute("REVOKE ALL ON matching_sources FROM PUBLIC,ats_app")
    op.execute(
        """ALTER TABLE job_talent_suggestions DROP CONSTRAINT job_talent_suggestions_pkey,
        ALTER COLUMN member_id DROP NOT NULL, ALTER COLUMN candidate_id DROP NOT NULL,
        ADD COLUMN sourced_id uuid,
        ADD CONSTRAINT match_identity CHECK((sourced_id IS NULL AND candidate_id IS NOT NULL AND member_id IS NOT NULL)
        OR (sourced_id IS NOT NULL AND candidate_id IS NULL AND member_id IS NULL)),
        ADD CONSTRAINT match_registered UNIQUE(tenant_id,job_id,candidate_id),
        ADD UNIQUE(tenant_id,job_id,sourced_id),
        ADD FOREIGN KEY(tenant_id,sourced_id) REFERENCES sourced_matching_grants ON DELETE CASCADE"""
    )
    op.execute(
        """CREATE INDEX ix_suggestion_source ON job_talent_suggestions(tenant_id,sourced_id)
        WHERE sourced_id IS NOT NULL"""
    )
    op.execute(
        """CREATE FUNCTION source_matching_audit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$ BEGIN
        INSERT INTO public.audit(id,tenant_id,resource_id,action)
        VALUES(gen_random_uuid(),COALESCE(NEW.tenant_id,OLD.tenant_id),COALESCE(NEW.receipt,OLD.receipt),
        CASE WHEN TG_OP='INSERT' THEN 'crm.matching.source.grant' ELSE 'crm.matching.source.revoke' END);
        RETURN NULL; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION source_matching_audit() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER source_matching_audit AFTER INSERT OR DELETE ON sourced_matching_grants
        FOR EACH ROW EXECUTE FUNCTION source_matching_audit()"""
    )
    op.execute(
        """CREATE FUNCTION source_match_visible(t uuid,s uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
        SELECT public.app_current_scope()='tenant' AND public.app_current_tenant()=t
        AND EXISTS(SELECT FROM public.users WHERE id=public.app_current_user_id() AND tenant_id=t
                   AND is_active AND role IN ('Admin','HR_Manager'))
        AND EXISTS(SELECT FROM public.matching_sources WHERE tenant_id=t AND id=s) $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION source_match_visible(uuid,uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION source_match_visible(uuid,uuid) TO ats_app")
    op.execute(
        """CREATE POLICY sourced_manager ON job_talent_suggestions FOR SELECT TO ats_app
        USING (tenant_id=app_current_tenant() AND sourced_id IS NOT NULL
            AND source_match_visible(tenant_id,sourced_id))"""
    )
    op.execute(
        """CREATE FUNCTION invalidate_source_matching() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$ BEGIN
        DELETE FROM public.sourced_matching_grants WHERE tenant_id=OLD.tenant_id AND sourced_id=OLD.id;
        RETURN NEW; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION invalidate_source_matching() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER invalidate_source_matching BEFORE UPDATE OF profile,pool_id ON sourced_candidates
        FOR EACH ROW EXECUTE FUNCTION invalidate_source_matching()"""
    )


def downgrade():
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM sourced_matching_grants)
        THEN RAISE EXCEPTION 'Active matching receipts; downgrade refused'; END IF; END $$"""
    )
    op.execute("DROP TRIGGER invalidate_source_matching ON sourced_candidates")
    op.execute("DROP FUNCTION invalidate_source_matching()")
    op.execute("DROP POLICY sourced_manager ON job_talent_suggestions")
    op.execute("DROP FUNCTION source_match_visible(uuid,uuid)")
    op.execute(
        """ALTER TABLE job_talent_suggestions DROP COLUMN sourced_id,
        DROP CONSTRAINT match_registered, ALTER COLUMN member_id SET NOT NULL,
        ALTER COLUMN candidate_id SET NOT NULL, ADD PRIMARY KEY(tenant_id,job_id,candidate_id)"""
    )
    op.execute("DROP VIEW matching_sources")
    op.execute("DROP TABLE sourced_matching_grants")
    op.execute("DROP FUNCTION source_matching_audit()")
    op.execute("ALTER TABLE sourced_candidates DROP CONSTRAINT uq_matching_source")

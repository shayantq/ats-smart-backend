"""Private fast-track invitations and independent contact scope."""

from alembic import op

revision = "a6f231d87bc4"
down_revision = "f51ea204bd13"


def upgrade():
    for table in ("talent_matching_grants", "sourced_matching_grants"):
        op.execute(f"ALTER TABLE {table} ADD COLUMN invitations boolean NOT NULL DEFAULT false")
    op.execute(
        """CREATE TABLE invitation_blocks(
        tenant_id uuid REFERENCES companies(id), address text NOT NULL, created_at timestamptz DEFAULT now(),
        PRIMARY KEY(tenant_id,address))"""
    )
    op.execute(
        """CREATE TABLE job_invitations(
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),tenant_id uuid NOT NULL,job_id uuid NOT NULL,
        revision uuid NOT NULL, member_id uuid,candidate_id uuid,sourced_id uuid, address text NOT NULL,
        actor uuid NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL DEFAULT now()+interval '72 hours',
        state text NOT NULL DEFAULT 'queued' CHECK(state IN
        ('queued','sending','sent','uncertain','failed','invalid','accepted','rejected','blocked','expired')),
        due_at timestamptz DEFAULT now(), application_id uuid UNIQUE REFERENCES applications(id) ON DELETE SET NULL,
        CHECK((member_id IS NULL AND candidate_id IS NULL AND sourced_id IS NOT NULL)
          OR (member_id IS NOT NULL AND candidate_id IS NOT NULL AND sourced_id IS NULL)),
        FOREIGN KEY(tenant_id,actor) REFERENCES users(tenant_id,id),
        FOREIGN KEY(tenant_id,job_id) REFERENCES jobs(tenant_id,id) ON DELETE CASCADE,
        FOREIGN KEY(tenant_id,member_id,candidate_id)
            REFERENCES talent_matching_grants(tenant_id,member_id,candidate_id)
            ON DELETE CASCADE,
        FOREIGN KEY(tenant_id,sourced_id) REFERENCES sourced_matching_grants ON DELETE CASCADE)"""
    )
    op.execute(
        """CREATE UNIQUE INDEX uq_live_invitation ON job_invitations(tenant_id,job_id,address)
        WHERE state IN ('queued','sending','sent','uncertain','accepted','rejected')"""
    )
    op.execute("CREATE INDEX ix_invitation_send ON job_invitations(due_at,id) WHERE state='queued'")
    op.execute("CREATE INDEX ix_invitation_job ON job_invitations(tenant_id,job_id,created_at)")
    for table in ("job_invitations", "invitation_blocks"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC,ats_app")
    op.execute(
        """CREATE FUNCTION invitation_audit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$ BEGIN
        INSERT INTO public.audit(id,tenant_id,user_id,resource_id,action)
        VALUES(gen_random_uuid(),NEW.tenant_id,CASE WHEN TG_OP='INSERT' THEN NEW.actor
        ELSE public.app_current_user_id() END,NEW.id,'crm.invitation.'||NEW.state);
        RETURN NEW; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION invitation_audit() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER invitation_audit AFTER INSERT OR UPDATE OF state ON job_invitations
        FOR EACH ROW EXECUTE FUNCTION invitation_audit()"""
    )
    op.execute(
        """CREATE FUNCTION fast_track_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$ BEGIN
        PERFORM pg_advisory_xact_lock(hashtextextended(NEW.job_id::text||NEW.candidate_id::text,0));
        IF EXISTS(SELECT FROM public.applications a WHERE a.tenant_id=NEW.tenant_id AND a.job_id=NEW.job_id
            AND a.candidate_id=NEW.candidate_id AND (a.source_metadata->>'method'='fast_track'
            OR NEW.source_metadata->>'method'='fast_track')) THEN
            RAISE EXCEPTION 'duplicate application' USING ERRCODE='23505';
        END IF; RETURN NEW; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION fast_track_guard() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER fast_track_guard BEFORE INSERT ON applications FOR EACH ROW
        EXECUTE FUNCTION fast_track_guard()"""
    )


def downgrade():
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM job_invitations) OR EXISTS(SELECT FROM invitation_blocks)
        THEN RAISE EXCEPTION 'Invitation history or preferences exist; downgrade refused'; END IF; END $$"""
    )
    op.execute("DROP TRIGGER fast_track_guard ON applications")
    op.execute("DROP FUNCTION fast_track_guard()")
    op.execute("DROP TABLE job_invitations,invitation_blocks")
    op.execute("DROP FUNCTION invitation_audit()")
    for table in ("talent_matching_grants", "sourced_matching_grants"):
        op.execute(f"ALTER TABLE {table} DROP COLUMN invitations")

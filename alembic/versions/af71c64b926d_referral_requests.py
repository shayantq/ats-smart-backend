"""Private, expiring requests. Verified registrations are distinct from job attribution."""

from alembic import op

revision = "af71c64b926d"
down_revision = "d963e40fa172"


def upgrade():
    op.execute(
        """CREATE TABLE referral_requests (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id uuid NOT NULL REFERENCES companies(id),
        actor uuid NOT NULL, job_id uuid, link_id uuid,
        kind text NOT NULL CHECK(kind IN ('Employee','Finance','direct','link')),
        address text, email text, resume text,
        state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','accepted','declined','expired','revoked')),
        created_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL DEFAULT now()+interval '72 hours',
        answered_at timestamptz, account uuid REFERENCES users(id), consent_version text,
        registered boolean NOT NULL DEFAULT false,
        delivery text NOT NULL DEFAULT 'queued' CHECK(delivery IN ('queued','sending','sent','uncertain')),
        due_at timestamptz DEFAULT now(),
        FOREIGN KEY(tenant_id,actor) REFERENCES users(tenant_id,id),
        FOREIGN KEY(tenant_id,job_id) REFERENCES jobs(tenant_id,id),
        FOREIGN KEY(tenant_id,job_id,actor,link_id) REFERENCES referral_links(tenant_id,job_id,employee_id,id),
        CHECK((kind IN ('direct','link'))=(job_id IS NOT NULL)),
        CHECK((kind='link')=(link_id IS NOT NULL)),
        CHECK(state<>'pending' OR (email IS NOT NULL AND address IS NOT NULL)),
        CHECK(state<>'accepted' OR (account IS NOT NULL AND consent_version IS NOT NULL AND answered_at IS NOT NULL)),
        CHECK(NOT registered OR state='accepted'),
        CHECK(resume IS NULL OR (kind='direct' AND state IN ('pending','accepted')))
    )"""
    )
    op.execute(
        """CREATE UNIQUE INDEX referral_pending_address ON referral_requests
        (tenant_id,actor,kind,job_id,address) NULLS NOT DISTINCT WHERE state='pending'"""
    )
    op.execute("CREATE INDEX referral_pending_mail ON referral_requests(due_at,id) WHERE state='pending'")
    op.execute(
        "CREATE INDEX referral_request_retention ON referral_requests(expires_at) "
        "WHERE email IS NOT NULL OR resume IS NOT NULL"
    )
    op.execute("CREATE INDEX referral_request_feed ON referral_requests(tenant_id,actor,created_at,id)")
    op.execute("CREATE UNIQUE INDEX referral_signup_once ON referral_requests(account) WHERE registered")
    op.execute("ALTER TABLE referral_requests ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON referral_requests FROM PUBLIC,ats_app")
    # Acquire the counter's update lock before the foundation trigger takes
    # FOR SHARE, avoiding lock upgrades for simultaneous distinct candidates.
    op.execute(
        """CREATE FUNCTION referral_link_lock() RETURNS trigger LANGUAGE plpgsql
      SET search_path=pg_catalog,public AS $$
      BEGIN
        PERFORM FROM referral_links WHERE tenant_id=NEW.tenant_id AND id=NEW.link_id FOR UPDATE;
        RETURN NEW;
      END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION referral_link_lock() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER before_ref_attribution BEFORE INSERT ON referrals
        FOR EACH ROW WHEN (NEW.link_id IS NOT NULL) EXECUTE FUNCTION referral_link_lock()"""
    )
    op.execute(
        """CREATE FUNCTION referral_count() RETURNS trigger LANGUAGE plpgsql
        SET search_path=pg_catalog,public AS $$
        BEGIN
          IF TG_TABLE_NAME='referrals' THEN
            UPDATE referral_links SET applications=applications+1 WHERE id=NEW.link_id AND tenant_id=NEW.tenant_id;
          ELSIF NEW.registered AND NOT OLD.registered THEN
            UPDATE referral_links SET registrations=registrations+1 WHERE id=NEW.link_id AND tenant_id=NEW.tenant_id;
          END IF;
          RETURN NEW;
        END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION referral_count() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER referral_signup AFTER UPDATE OF registered ON referral_requests
                  FOR EACH ROW WHEN (NEW.link_id IS NOT NULL) EXECUTE FUNCTION referral_count()"""
    )
    op.execute(
        """CREATE TRIGGER referral_application AFTER INSERT ON referrals
                  FOR EACH ROW WHEN (NEW.link_id IS NOT NULL) EXECUTE FUNCTION referral_count()"""
    )


def downgrade():
    op.execute("LOCK TABLE referral_requests IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM referral_requests)
                THEN RAISE EXCEPTION 'Referral requests present'; END IF; END $$"""
    )
    op.execute("DROP TRIGGER referral_application ON referrals")
    op.execute("DROP TRIGGER before_ref_attribution ON referrals")
    op.execute("DROP FUNCTION referral_link_lock()")
    op.execute("DROP TABLE referral_requests")
    op.execute("DROP FUNCTION referral_count()")

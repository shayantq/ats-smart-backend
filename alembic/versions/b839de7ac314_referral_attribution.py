"""Tenant-local identity evidence, decisions and exact upload replay."""

from alembic import op

revision = "b839de7ac314"
down_revision = "af71c64b926d"
TABLES = ("referral_staff_identity", "referral_application_keys", "referral_decisions", "referral_replays")


def upgrade():
    op.execute("ALTER TABLE referral_requests ADD registration_account uuid REFERENCES users(id)")
    op.execute(
        """CREATE INDEX referral_confirmed ON referral_requests(tenant_id,account,job_id,answered_at,id)
                  WHERE state='accepted'"""
    )
    op.execute(
        """CREATE TABLE referral_staff_identity(
       tenant_id uuid NOT NULL,employee_id uuid NOT NULL,phone_key text NOT NULL,
       verified_by uuid NOT NULL,verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
       PRIMARY KEY(tenant_id,employee_id), UNIQUE(tenant_id,phone_key),
       CHECK(employee_id<>verified_by),
       FOREIGN KEY(tenant_id,employee_id) REFERENCES users(tenant_id,id),
       FOREIGN KEY(tenant_id,verified_by) REFERENCES users(tenant_id,id))"""
    )
    op.execute(
        """CREATE TABLE referral_application_keys(
        tenant_id uuid NOT NULL,job_id uuid NOT NULL,candidate_id uuid NOT NULL,application_id uuid NOT NULL,
        token text NOT NULL,created_at timestamptz NOT NULL,
        PRIMARY KEY(tenant_id,application_id,token),
        FOREIGN KEY(tenant_id,job_id,candidate_id,application_id)
        REFERENCES applications(tenant_id,job_id,candidate_id,id)
        ON DELETE CASCADE)"""
    )
    op.execute("CREATE INDEX referral_window ON referral_application_keys(tenant_id,token,created_at DESC)")
    op.execute(
        """CREATE TABLE referral_decisions(
       tenant_id uuid NOT NULL,job_id uuid NOT NULL,candidate_id uuid NOT NULL,application_id uuid PRIMARY KEY,
       request_id uuid REFERENCES referral_requests(id),referral_id uuid UNIQUE,
       reason text NOT NULL CHECK(reason IN ('verified','verification_required','unavailable',
         'self','identity_conflict',
         'prior_application','already_attributed','no_policy','consent','conflict')),
       checked_at timestamptz NOT NULL DEFAULT clock_timestamp(), competing boolean NOT NULL DEFAULT false,
       CHECK((reason='verified')=(referral_id IS NOT NULL)),CHECK(referral_id IS NULL OR request_id IS NOT NULL),
       FOREIGN KEY(tenant_id,job_id,candidate_id,application_id)
       REFERENCES applications(tenant_id,job_id,candidate_id,id),
       FOREIGN KEY(tenant_id,referral_id) REFERENCES referrals(tenant_id,id))"""
    )
    op.execute(
        """CREATE UNIQUE INDEX referral_request_used ON referral_decisions(request_id)
                  WHERE referral_id IS NOT NULL"""
    )
    op.execute("CREATE INDEX referral_review ON referral_decisions(tenant_id,checked_at DESC,application_id)")
    op.execute(
        """CREATE TABLE referral_replays(
       tenant_id uuid NOT NULL,job_id uuid NOT NULL,candidate_id uuid NOT NULL,application_id uuid UNIQUE NOT NULL,
       nonce text NOT NULL, fingerprint text NOT NULL, PRIMARY KEY(tenant_id,job_id,candidate_id,nonce),
       FOREIGN KEY(tenant_id,job_id,candidate_id,application_id)
       REFERENCES applications(tenant_id,job_id,candidate_id,id)
       ON DELETE CASCADE)"""
    )
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON referral_decisions
       FOR EACH ROW EXECUTE FUNCTION ref_check()"""
    )
    op.execute(
        """CREATE FUNCTION referral_decision_scope() RETURNS trigger LANGUAGE plpgsql
      SET search_path=pg_catalog,public AS $$
      BEGIN
       IF NEW.request_id IS NOT NULL AND NOT EXISTS(
           SELECT FROM referral_requests q JOIN candidates c ON c.user_id=q.account
           WHERE q.id=NEW.request_id AND q.tenant_id=NEW.tenant_id AND q.job_id=NEW.job_id
            AND c.id=NEW.candidate_id AND q.state='accepted' AND (NEW.referral_id IS NULL OR EXISTS(
             SELECT FROM referrals r WHERE r.tenant_id=q.tenant_id AND r.id=NEW.referral_id
              AND r.application_id=NEW.application_id AND r.employee_id=q.actor
              AND r.link_id IS NOT DISTINCT FROM q.link_id)))
       THEN RAISE EXCEPTION 'Invalid attribution evidence' USING ERRCODE='23514'; END IF;
       RETURN NEW;
      END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION referral_decision_scope() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER decision_scope BEFORE INSERT ON referral_decisions
                  FOR EACH ROW EXECUTE FUNCTION referral_decision_scope()"""
    )
    op.execute(
        """CREATE FUNCTION referral_forget_keys() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
       SET search_path=pg_catalog AS $$
       BEGIN
        DELETE FROM public.referral_application_keys WHERE candidate_id IN
           (SELECT id FROM public.candidates WHERE user_id=NEW.id);
        DELETE FROM public.referral_staff_identity WHERE employee_id=NEW.id;
        RETURN NEW;
       END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION referral_forget_keys() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER referral_forget AFTER UPDATE OF anonymized_at ON users
       FOR EACH ROW WHEN (NEW.anonymized_at IS NOT NULL) EXECUTE FUNCTION referral_forget_keys()"""
    )


def downgrade():
    for table in TABLES:
        op.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
        op.execute(
            f"DO $$ BEGIN IF EXISTS(SELECT FROM {table}) THEN RAISE EXCEPTION 'Attribution data'; END IF; END $$"
        )
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM referral_requests WHERE registration_account IS NOT NULL)
          THEN RAISE EXCEPTION 'Pending registration'; END IF; END $$"""
    )
    op.execute("DROP TRIGGER referral_forget ON users")
    op.execute("DROP FUNCTION referral_forget_keys()")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP FUNCTION referral_decision_scope()")
    op.execute("DROP INDEX referral_confirmed")
    op.execute("ALTER TABLE referral_requests DROP COLUMN registration_account")

"""رضایت صریح، دفتر شواهد و صندوق کار پایدار."""

from alembic import op

revision = "d86b2e401ca7"
down_revision = "b9f0e528dc73"
branch_labels = depends_on = None

PRIVATE = ("pool_retention", "pool_consent_work", "pool_consent_events")
SHARED = ("candidate_notes", "candidate_tag_links", "talent_recommendations")


def upgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    op.execute(
        """ALTER TABLE audit ALTER COLUMN user_id DROP NOT NULL,
        ADD CONSTRAINT ck_system_crm CHECK (user_id IS NOT NULL OR
        (tenant_id IS NOT NULL AND resource_id IS NOT NULL AND action LIKE 'crm.%'))"""
    )
    op.execute(
        """ALTER TABLE talent_pool_members
        ALTER COLUMN candidate_id DROP NOT NULL, ALTER COLUMN application_id DROP NOT NULL,
        ALTER COLUMN consent_granted_at DROP NOT NULL, ALTER COLUMN consent_expires_at DROP NOT NULL,
        ALTER COLUMN consent_version DROP NOT NULL, DROP CONSTRAINT ck_member_consent,
        ADD UNIQUE(tenant_id,id),
        ADD COLUMN consent_state text NOT NULL DEFAULT 'legacy',
        ADD CONSTRAINT ck_member_identity CHECK (
          CASE WHEN consent_state='anonymized' THEN candidate_id IS NULL AND application_id IS NULL
          AND removed_at IS NOT NULL ELSE candidate_id IS NOT NULL AND application_id IS NOT NULL END),
        ADD CONSTRAINT ck_member_consent CHECK (
          consent_state IN ('legacy','pending','granted','expiring','expired','withdrawn','manual_review','anonymized')
          AND (consent_state NOT IN ('granted','expiring') OR
            (consent_version IS NOT NULL AND consent_granted_at IS NOT NULL AND consent_expires_at IS NOT NULL
            AND isfinite(consent_granted_at) AND isfinite(consent_expires_at)
            AND consent_granted_at < consent_expires_at)))"""
    )
    op.execute("ALTER TABLE talent_pool_members ALTER COLUMN consent_state SET DEFAULT 'pending'")
    op.execute(
        """ALTER POLICY crm_insert ON talent_pool_members WITH CHECK (
        app_current_scope()='tenant' AND tenant_id=app_current_tenant() AND added_by=app_current_user_id()
        AND EXISTS(SELECT FROM users u WHERE u.id=app_current_user_id() AND u.tenant_id=app_current_tenant()
        AND u.is_active AND u.role IN ('Admin','HR_Manager'))
        AND removed_at IS NULL AND removed_by IS NULL AND added_at=now() AND consent_state='pending'
        AND consent_granted_at IS NULL AND consent_version IS NULL AND consent_expires_at IS NULL
        AND EXISTS(SELECT FROM talent_pools p WHERE p.id=pool_id AND p.archived_at IS NULL))"""
    )
    op.execute("DROP TRIGGER crm_audit ON talent_pool_members")
    op.execute(
        """CREATE TRIGGER crm_audit AFTER INSERT OR UPDATE OF removed_at OR DELETE ON talent_pool_members
        FOR EACH ROW EXECUTE FUNCTION crm_audit_change()"""
    )
    op.execute(
        """CREATE TABLE pool_retention(
        tenant_id uuid PRIMARY KEY REFERENCES companies(id), version varchar(80) NOT NULL CHECK(btrim(version)<>''),
        purpose varchar(2000) NOT NULL CHECK(btrim(purpose)<>''),
        duration_days int NOT NULL CHECK(duration_days BETWEEN 1 AND 36500),
        lead_days int NOT NULL CHECK(lead_days>0 AND lead_days<duration_days),
        reminder_days int NOT NULL CHECK(reminder_days BETWEEN 1 AND 36500),
        grace_days int NOT NULL CHECK(grace_days BETWEEN 0 AND 36500),
        invitation_days int NOT NULL CHECK(invitation_days BETWEEN 1 AND 36500),
        allow_cleanup boolean NOT NULL DEFAULT false)"""
    )
    op.execute(
        """CREATE TABLE pool_consent_work(
        tenant_id uuid NOT NULL, member_id uuid PRIMARY KEY, due_at timestamptz, lease uuid,
        token_hash bytea UNIQUE, token_until timestamptz, offer jsonb, address_hash bytea,
        exit_hash bytea UNIQUE, exit_until timestamptz, exit_address bytea,
        deadline timestamptz, erase_after timestamptz, failures int NOT NULL DEFAULT 0, accepted jsonb,
        legal_hold boolean NOT NULL DEFAULT false, independent_basis boolean NOT NULL DEFAULT false,
        exclusive_resume uuid, storage_key text, reason text,
        FOREIGN KEY(tenant_id,member_id) REFERENCES talent_pool_members(tenant_id,id))"""
    )
    op.execute("""CREATE INDEX ix_consent_due ON pool_consent_work(due_at,member_id) WHERE due_at IS NOT NULL""")
    op.execute(
        """CREATE TABLE pool_consent_events(
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, tenant_id uuid NOT NULL, member_id uuid NOT NULL,
        event text NOT NULL, occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(), evidence jsonb,
        FOREIGN KEY(tenant_id,member_id) REFERENCES talent_pool_members(tenant_id,id))"""
    )
    op.execute("CREATE INDEX ix_consent_history ON pool_consent_events(tenant_id,member_id,id)")
    for table in PRIVATE:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC,ats_app")
    op.execute(
        """CREATE FUNCTION pool_event_audit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,public AS $$ BEGIN
        INSERT INTO public.audit(id,tenant_id,resource_id,user_id,action,operation_id,operation_kind)
        VALUES(gen_random_uuid(),NEW.tenant_id,NEW.member_id,NULL,'crm.consent.'||NEW.event,NULL,NULL);
        RETURN NULL; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION pool_event_audit() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER pool_event AFTER INSERT ON pool_consent_events
        FOR EACH ROW EXECUTE FUNCTION pool_event_audit()"""
    )
    op.execute(
        """INSERT INTO pool_consent_work(tenant_id,member_id,due_at)
        SELECT tenant_id,id,now() FROM talent_pool_members"""
    )
    op.execute(
        """INSERT INTO pool_consent_events(tenant_id,member_id,event)
        SELECT tenant_id,id,'legacy' FROM talent_pool_members"""
    )
    op.execute(
        """CREATE FUNCTION pool_start() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,public AS $$ BEGIN
        IF TG_OP='INSERT' THEN
          INSERT INTO public.pool_consent_work(tenant_id,member_id,due_at) VALUES(NEW.tenant_id,NEW.id,now());
          INSERT INTO public.pool_consent_events(tenant_id,member_id,event) VALUES(NEW.tenant_id,NEW.id,'pending');
        ELSIF NEW.removed_by IS NOT NULL AND OLD.removed_at IS NULL THEN
          UPDATE public.pool_consent_work SET due_at=now(),lease=NULL,token_hash=NULL,exit_hash=NULL
            WHERE member_id=NEW.id;
        END IF;
        RETURN NULL; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION pool_start() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER pool_start AFTER INSERT OR UPDATE OF removed_at ON talent_pool_members
        FOR EACH ROW EXECUTE FUNCTION pool_start()"""
    )
    op.execute(
        """CREATE FUNCTION pool_archive_due() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $$ BEGIN
        UPDATE public.pool_consent_work w SET due_at=now(),lease=NULL,token_hash=NULL,exit_hash=NULL
        FROM public.talent_pool_members m WHERE m.pool_id=NEW.id AND m.tenant_id=NEW.tenant_id
        AND w.member_id=m.id AND w.tenant_id=NEW.tenant_id AND m.removed_at IS NULL
        AND m.consent_state IN ('pending','granted','expiring');
        RETURN NULL; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION pool_archive_due() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER pool_archive_due AFTER UPDATE OF archived_at ON talent_pools
        FOR EACH ROW WHEN (OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL)
        EXECUTE FUNCTION pool_archive_due()"""
    )
    op.execute(
        """CREATE FUNCTION pool_visible(t uuid,c uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path=pg_catalog,public AS $$
        SELECT t=public.app_current_tenant() AND (
          NOT EXISTS(SELECT FROM public.talent_pool_members m WHERE m.tenant_id=t AND m.candidate_id=c
             AND (m.consent_state IN ('legacy','expired','withdrawn','manual_review')
              OR m.consent_expires_at<=statement_timestamp()))
          OR EXISTS(SELECT FROM public.talent_pool_members m WHERE m.tenant_id=t AND m.candidate_id=c
             AND m.removed_at IS NULL AND m.consent_state IN ('granted','expiring')
             AND m.consent_expires_at>statement_timestamp())) $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION pool_visible(uuid,uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION pool_visible(uuid,uuid) TO ats_app")
    for table in SHARED:
        op.execute(
            f"""CREATE POLICY pool_access ON {table} AS RESTRICTIVE TO ats_app
            USING (pool_visible(tenant_id,candidate_id))"""
        )
    op.execute(
        """CREATE POLICY pool_access ON talent_pool_members AS RESTRICTIVE FOR SELECT TO ats_app
        USING (consent_state='pending' OR (consent_state IN ('granted','expiring')
          AND consent_expires_at>statement_timestamp()))"""
    )


def downgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    op.execute("LOCK TABLE talent_pool_members,pool_retention,pool_consent_events IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM pool_consent_events) OR EXISTS(SELECT FROM pool_retention)
        OR EXISTS(SELECT FROM audit WHERE user_id IS NULL) THEN
        RAISE EXCEPTION 'Consent evidence or policy exists; downgrade refused'; END IF; END $$"""
    )
    for table in (*SHARED, "talent_pool_members"):
        op.execute(f"DROP POLICY pool_access ON {table}")
    op.execute("DROP FUNCTION pool_visible(uuid,uuid)")
    op.execute("DROP TRIGGER pool_archive_due ON talent_pools")
    op.execute("DROP FUNCTION pool_archive_due()")
    op.execute("DROP TRIGGER pool_start ON talent_pool_members")
    op.execute("DROP FUNCTION pool_start()")
    op.execute("DROP TABLE pool_consent_events,pool_consent_work,pool_retention")
    op.execute("DROP FUNCTION pool_event_audit()")
    op.execute("DROP TRIGGER crm_audit ON talent_pool_members")
    op.execute(
        """CREATE TRIGGER crm_audit AFTER INSERT OR UPDATE OR DELETE ON talent_pool_members
        FOR EACH ROW EXECUTE FUNCTION crm_audit_change()"""
    )
    op.execute(
        """ALTER POLICY crm_insert ON talent_pool_members WITH CHECK (
        app_current_scope()='tenant' AND tenant_id=app_current_tenant() AND added_by=app_current_user_id()
        AND EXISTS(SELECT FROM users u WHERE u.id=app_current_user_id() AND u.tenant_id=app_current_tenant()
        AND u.is_active AND u.role IN ('Admin','HR_Manager'))
        AND removed_at IS NULL AND added_at=now() AND consent_expires_at>clock_timestamp()
        AND EXISTS(SELECT FROM talent_pools p WHERE p.id=pool_id AND p.archived_at IS NULL))"""
    )
    op.execute(
        """ALTER TABLE talent_pool_members DROP COLUMN consent_state,
        DROP CONSTRAINT talent_pool_members_tenant_id_id_key,
        ALTER COLUMN candidate_id SET NOT NULL, ALTER COLUMN application_id SET NOT NULL,
        ALTER COLUMN consent_granted_at SET NOT NULL, ALTER COLUMN consent_expires_at SET NOT NULL,
        ALTER COLUMN consent_version SET NOT NULL"""
    )
    op.execute(
        """ALTER TABLE talent_pool_members ADD CONSTRAINT ck_member_consent CHECK
        (consent_granted_at<=added_at AND added_at<consent_expires_at
        AND isfinite(consent_expires_at) AND isfinite(consent_granted_at))"""
    )
    op.execute("ALTER TABLE audit DROP CONSTRAINT ck_system_crm, ALTER COLUMN user_id SET NOT NULL")

"""پیشنهاد داخلی پس از رد معتبر و تحویل پایدار اعلان سازمانی."""

from alembic import op

revision = "b9f0e528dc73"
down_revision = "a6c124fe2b09"
branch_labels = None
depends_on = None

STAFF = """app_current_scope()='tenant' AND tenant_id=app_current_tenant() AND EXISTS (
    SELECT 1 FROM users u WHERE u.id=app_current_user_id() AND u.tenant_id=app_current_tenant()
    AND u.is_active AND u.role IN ('Admin','HR_Manager'))"""
ADMIN = STAFF.replace("u.role IN ('Admin','HR_Manager')", "u.role='Admin'")


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""CREATE TABLE talent_thresholds (
        id uuid PRIMARY KEY, tenant_id uuid NOT NULL UNIQUE REFERENCES companies(id),
        threshold integer CHECK (threshold BETWEEN 0 AND 100),
        updated_by uuid NOT NULL, updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        FOREIGN KEY (tenant_id,updated_by) REFERENCES users(tenant_id,id)
    )""")
    op.execute("""CREATE TABLE talent_recommendations (
        id uuid PRIMARY KEY REFERENCES status_history(id),
        tenant_id uuid NOT NULL REFERENCES companies(id), candidate_id uuid NOT NULL, application_id uuid NOT NULL,
        previous_status varchar(50) NOT NULL, score_snapshot integer CHECK (score_snapshot BETWEEN 0 AND 100),
        threshold_snapshot integer CHECK (threshold_snapshot BETWEEN 0 AND 100),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        status varchar(12) NOT NULL DEFAULT 'pending',
        resolved_at timestamptz, resolved_by uuid, membership_id uuid REFERENCES talent_pool_members(id),
        UNIQUE (tenant_id,id),
        FOREIGN KEY (tenant_id,candidate_id,application_id) REFERENCES applications(tenant_id,candidate_id,id),
        FOREIGN KEY (tenant_id,resolved_by) REFERENCES users(tenant_id,id),
        CHECK (previous_status IN ('Technical Interview','HR Interview')
               OR (score_snapshot > threshold_snapshot) IS TRUE),
        CHECK ((status='pending' AND resolved_at IS NULL AND resolved_by IS NULL AND membership_id IS NULL)
            OR (resolved_at IS NOT NULL AND resolved_by IS NOT NULL AND resolved_at>=created_at
                AND ((status='dismissed' AND membership_id IS NULL)
                     OR (status='added' AND membership_id IS NOT NULL))))
    )""")
    op.execute("CREATE INDEX ix_rec_page ON talent_recommendations(tenant_id,status,created_at,id)")
    op.execute("CREATE INDEX ix_rec_application ON talent_recommendations(tenant_id,application_id)")
    for table in ("talent_thresholds","talent_recommendations"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM ats_app")
        op.execute(f"GRANT SELECT ON {table} TO ats_app")
        op.execute(f"CREATE POLICY staff_read ON {table} FOR SELECT TO ats_app USING ({STAFF})")
        op.execute(f"""CREATE TRIGGER crm_audit AFTER INSERT OR UPDATE ON {table}
                     FOR EACH ROW EXECUTE FUNCTION crm_audit_change()""")
    op.execute("GRANT INSERT, UPDATE(threshold,updated_by) ON talent_thresholds TO ats_app")
    op.execute("CREATE TRIGGER threshold_time BEFORE UPDATE ON talent_thresholds FOR EACH ROW EXECUTE FUNCTION crm_touch()")
    op.execute(f"""CREATE POLICY threshold_insert ON talent_thresholds FOR INSERT TO ats_app
        WITH CHECK ({ADMIN} AND updated_by=app_current_user_id())""")
    op.execute(f"""CREATE POLICY threshold_update ON talent_thresholds FOR UPDATE TO ats_app
        USING ({ADMIN}) WITH CHECK ({ADMIN} AND updated_by=app_current_user_id())""")
    op.execute("GRANT UPDATE(status,resolved_by,resolved_at,membership_id) ON talent_recommendations TO ats_app")
    op.execute(f"""CREATE POLICY resolve_recommendation ON talent_recommendations FOR UPDATE TO ats_app
        USING ({STAFF} AND status='pending')
        WITH CHECK ({STAFF} AND resolved_by=app_current_user_id() AND status IN ('added','dismissed')
            AND (membership_id IS NULL OR EXISTS (
                SELECT 1 FROM talent_pool_members m WHERE m.id=talent_recommendations.membership_id
                AND m.tenant_id=talent_recommendations.tenant_id AND m.removed_at IS NULL
                AND m.application_id=talent_recommendations.application_id
                AND m.candidate_id=talent_recommendations.candidate_id AND m.added_by=app_current_user_id())))""")

    op.execute("""CREATE TABLE recommendation_outbox (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL,
        recommendation_id uuid NOT NULL, user_id uuid NOT NULL,
        due_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        FOREIGN KEY (tenant_id,recommendation_id) REFERENCES talent_recommendations(tenant_id,id),
        UNIQUE(recommendation_id,user_id)
    )""")
    op.execute("CREATE INDEX ix_recommendation_due ON recommendation_outbox(due_at,id)")
    op.execute("ALTER TABLE recommendation_outbox ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON recommendation_outbox FROM ats_app")
    op.execute("GRANT SELECT, DELETE ON recommendation_outbox TO ats_app")
    op.execute("""CREATE POLICY recommendation_delivery ON recommendation_outbox TO ats_app
        USING (app_current_scope()='tenant' AND tenant_id=app_current_tenant() AND user_id=app_current_user_id())""")

    # برای پاسخ کارجو به Offer هیچ مجوز مستقیمی به تنظیمات یا پیشنهادهای داخلی داده نمی‌شود.
    op.execute("""CREATE FUNCTION crm_on_rejection() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            transition_id uuid := nullif(current_setting('app.rejection_event',true),'')::uuid;
            cutoff integer;
            score integer := CASE WHEN OLD.score_ai BETWEEN 0 AND 100 THEN OLD.score_ai END;
        BEGIN
            IF transition_id IS NULL THEN RETURN NEW; END IF;
            IF NOT EXISTS (
                SELECT FROM public.status_history h JOIN public.users u ON u.id=h.changed_by
                WHERE h.id=transition_id AND h.application_id=NEW.id AND h.tenant_id=NEW.tenant_id
                  AND h.old_status=OLD.current_status AND h.new_status=NEW.current_status
                  AND h.changed_by=public.app_current_user_id() AND u.is_active
                  AND ((public.app_current_scope()='tenant' AND u.role IN ('Admin','HR_Manager')
                        AND u.tenant_id=NEW.tenant_id AND NEW.tenant_id=public.app_current_tenant())
                    OR (public.app_current_scope()='candidate' AND u.role='Candidate'
                        AND OLD.current_status='Offer' AND NEW.candidate_id=public.app_current_candidate_id()))
            ) THEN RAISE EXCEPTION 'Invalid rejection context' USING ERRCODE='42501'; END IF;
            SELECT threshold INTO cutoff FROM public.talent_thresholds WHERE tenant_id=NEW.tenant_id;
            IF OLD.current_status IN ('Technical Interview','HR Interview') OR score > cutoff THEN
                INSERT INTO public.talent_recommendations
                    (id,tenant_id,candidate_id,application_id,previous_status,score_snapshot,threshold_snapshot)
                VALUES (transition_id,NEW.tenant_id,NEW.candidate_id,NEW.id,OLD.current_status,score,cutoff)
                ON CONFLICT (id) DO NOTHING;
                IF FOUND THEN
                    INSERT INTO public.recommendation_outbox(tenant_id,recommendation_id,user_id)
                    SELECT NEW.tenant_id,transition_id,u.id FROM public.users u
                    WHERE u.tenant_id=NEW.tenant_id AND u.is_active AND u.role IN ('Admin','HR_Manager');
                END IF;
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("REVOKE ALL ON FUNCTION crm_on_rejection() FROM PUBLIC, ats_app")
    op.execute("""CREATE TRIGGER application_rejected AFTER UPDATE OF current_status ON applications
        FOR EACH ROW WHEN (NEW.current_status='Rejected' AND OLD.current_status<>NEW.current_status)
        EXECUTE FUNCTION crm_on_rejection()""")
    op.execute("ALTER TABLE notifications ADD COLUMN recommendation_id uuid REFERENCES talent_recommendations(id)")
    op.execute("""ALTER TABLE notifications ADD CONSTRAINT ck_notification_one_reference
        CHECK (mention_id IS NULL OR recommendation_id IS NULL) NOT VALID""")
    op.execute("""CREATE UNIQUE INDEX uq_recommendation_notice ON notifications(recommendation_id,user_id)
        WHERE recommendation_id IS NOT NULL""")
    op.execute("""ALTER POLICY notification_existing ON notifications
        USING (mention_id IS NULL AND recommendation_id IS NULL)
        WITH CHECK (mention_id IS NULL AND recommendation_id IS NULL)""")
    visible = """user_id=app_current_user_id() AND EXISTS (
        SELECT FROM talent_recommendations r WHERE r.id=notifications.recommendation_id
        AND r.tenant_id=app_current_tenant())"""
    op.execute(f"""CREATE POLICY recommendation_notice ON notifications TO ats_app
        USING ({visible}) WITH CHECK ({visible})""")


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE talent_thresholds, talent_recommendations IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT FROM talent_thresholds) OR EXISTS(SELECT FROM talent_recommendations)
        THEN RAISE EXCEPTION 'Archive recommendation data before downgrade'; END IF;
    END $$""")
    op.execute("DROP POLICY recommendation_notice ON notifications")
    op.execute("ALTER POLICY notification_existing ON notifications USING (mention_id IS NULL) WITH CHECK (mention_id IS NULL)")
    op.execute("ALTER TABLE notifications DROP COLUMN recommendation_id")
    op.execute("DROP TRIGGER application_rejected ON applications")
    op.execute("DROP FUNCTION crm_on_rejection()")
    op.drop_table("recommendation_outbox")
    op.drop_table("talent_recommendations")
    op.drop_table("talent_thresholds")

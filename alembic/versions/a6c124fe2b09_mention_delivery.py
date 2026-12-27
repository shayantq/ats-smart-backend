"""ارسال پایدار منشن و محدودیت خواندن اعلان به گیرندهٔ مجاز."""

from alembic import op

revision = "a6c124fe2b09"
down_revision = "f2b938cd517a"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""CREATE TABLE mention_outbox (
        mention_id uuid PRIMARY KEY REFERENCES candidate_note_mentions(id) ON DELETE CASCADE,
        tenant_id uuid NOT NULL,
        user_id uuid NOT NULL,
        due_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id)
    )""")
    op.execute("CREATE INDEX ix_mention_due ON mention_outbox (due_at, mention_id)")
    op.execute("ALTER TABLE mention_outbox ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON mention_outbox FROM ats_app")
    op.execute("GRANT SELECT, DELETE ON mention_outbox TO ats_app")
    op.execute("""CREATE POLICY mention_recipient ON mention_outbox TO ats_app USING (
        app_current_scope()='tenant' AND tenant_id=app_current_tenant() AND user_id=app_current_user_id()
    )""")
    op.execute("""CREATE FUNCTION crm_enqueue_mention() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            INSERT INTO public.mention_outbox(mention_id,tenant_id,user_id)
            VALUES(NEW.id,NEW.tenant_id,NEW.user_id);
            RETURN NEW;
        END $$""")
    op.execute("REVOKE ALL ON FUNCTION crm_enqueue_mention() FROM PUBLIC, ats_app")
    op.execute("""CREATE TRIGGER mention_created AFTER INSERT ON candidate_note_mentions
        FOR EACH ROW EXECUTE FUNCTION crm_enqueue_mention()""")

    op.execute("""ALTER TABLE notifications ADD COLUMN mention_id uuid
        REFERENCES candidate_note_mentions(id) ON DELETE CASCADE""")
    op.execute("CREATE UNIQUE INDEX uq_notification_mention ON notifications(mention_id) WHERE mention_id IS NOT NULL")
    op.execute("ALTER TABLE notifications ENABLE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY notification_existing ON notifications TO ats_app
        USING (mention_id IS NULL) WITH CHECK (mention_id IS NULL)""")
    # سیاست‌های یادداشت و منشن نقش، فعال بودن، سازمان و محرمانگی را دوباره بررسی می‌کنند.
    allowed = """user_id=app_current_user_id() AND EXISTS (
        SELECT 1 FROM candidate_note_mentions m
        JOIN candidate_notes n ON n.id=m.note_id AND n.tenant_id=m.tenant_id
        WHERE m.id=notifications.mention_id AND m.user_id=notifications.user_id
          AND m.tenant_id=app_current_tenant() AND NOT n.is_private
    )"""
    op.execute(f"""CREATE POLICY notification_mention ON notifications TO ats_app
        USING ({allowed}) WITH CHECK ({allowed})""")


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE candidate_note_mentions, mention_outbox, notifications IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT FROM mention_outbox) OR EXISTS(SELECT FROM notifications WHERE mention_id IS NOT NULL)
        THEN RAISE EXCEPTION 'Pending or delivered mentions require secure archival before downgrade';
        END IF;
    END $$""")
    op.execute("DROP POLICY notification_mention ON notifications")
    op.execute("DROP POLICY notification_existing ON notifications")
    op.execute("ALTER TABLE notifications DISABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE notifications DROP COLUMN mention_id")
    op.execute("DROP TRIGGER mention_created ON candidate_note_mentions")
    op.execute("DROP FUNCTION crm_enqueue_mention()")
    op.drop_table("mention_outbox")

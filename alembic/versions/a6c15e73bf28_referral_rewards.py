"""Verified hire accrual, employment evidence and reconciliation."""

from alembic import op

revision = "a6c15e73bf28"
down_revision = "f9a641ce7820"


def upgrade():
    op.execute(
        """CREATE TABLE referral_actions(
       tenant_id uuid NOT NULL,reward_id uuid NOT NULL,actor uuid NOT NULL,operation_id uuid NOT NULL,
       action text NOT NULL CHECK(action IN ('confirm','terminated','approved','paid','cancelled',
         'disputed','reconciled')),
       reason text,reference text,created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
       PRIMARY KEY(tenant_id,operation_id),
       FOREIGN KEY(tenant_id,reward_id) REFERENCES referral_rewards(tenant_id,id),
       FOREIGN KEY(tenant_id,actor) REFERENCES users(tenant_id,id))"""
    )
    op.execute("CREATE INDEX reward_actions ON referral_actions(tenant_id,reward_id,created_at DESC)")
    op.execute(
        """CREATE TABLE referral_checks(
       tenant_id uuid NOT NULL,reward_id uuid PRIMARY KEY,operation_id uuid NOT NULL,
       due_at timestamptz NOT NULL DEFAULT clock_timestamp(),
       FOREIGN KEY(tenant_id,reward_id) REFERENCES referral_rewards(tenant_id,id),
       FOREIGN KEY(tenant_id,operation_id) REFERENCES referral_actions(tenant_id,operation_id))"""
    )
    op.execute("CREATE INDEX reward_schedule ON referral_checks(due_at,reward_id)")
    for table in ("referral_actions", "referral_checks"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON referral_actions
        FOR EACH ROW EXECUTE FUNCTION ref_check()"""
    )
    op.execute(
        """CREATE FUNCTION referral_accrue() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
       BEGIN
        INSERT INTO public.referral_rewards(tenant_id,referral_id,employee_id,hire_event_id)
         SELECT NEW.tenant_id,NEW.referral_id,employee_id,NEW.history_id FROM public.referrals
          WHERE id=NEW.referral_id AND tenant_id=NEW.tenant_id;
        RETURN NEW;
       END $$"""
    )
    op.execute(
        """CREATE TRIGGER accrue AFTER INSERT ON referral_milestones FOR EACH ROW
       WHEN(NEW.stage='hired') EXECUTE FUNCTION referral_accrue()"""
    )
    op.execute(
        """INSERT INTO referral_rewards(tenant_id,referral_id,employee_id,hire_event_id)
       SELECT m.tenant_id,r.id,r.employee_id,m.history_id FROM referral_milestones m
       JOIN referrals r ON r.tenant_id=m.tenant_id AND r.id=m.referral_id
       WHERE m.stage='hired' ON CONFLICT(tenant_id,referral_id) DO NOTHING"""
    )
    op.execute(
        """CREATE FUNCTION reward_evidence() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
      BEGIN
       IF EXISTS(SELECT FROM public.referral_milestones WHERE history_id=OLD.hire_event_id) THEN
         IF NEW.state='eligible' AND NOT EXISTS(
           SELECT FROM public.referral_checks c JOIN public.referral_actions a USING(tenant_id,reward_id,operation_id)
           WHERE c.tenant_id=OLD.tenant_id AND c.reward_id=OLD.id AND a.actor=NEW.actor_id
             AND a.action='confirm' AND a.created_at>=OLD.due_at)
         THEN RAISE EXCEPTION 'Missing employment evidence' USING ERRCODE='23514'; END IF;
         IF NEW.state='paid' AND NEW.actor_id=OLD.approved_by
         THEN RAISE EXCEPTION 'Independent payment recorder required' USING ERRCODE='23514'; END IF;
       END IF;
       RETURN NEW;
      END $$"""
    )
    op.execute(
        """CREATE TRIGGER reward_evidence BEFORE UPDATE ON referral_rewards
       FOR EACH ROW EXECUTE FUNCTION reward_evidence()"""
    )
    op.execute(
        """CREATE FUNCTION reward_notify() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
      BEGIN
       IF EXISTS(SELECT FROM public.referral_milestones WHERE tenant_id=NEW.tenant_id
           AND referral_id=NEW.referral_id AND stage='hired') THEN
        INSERT INTO public.referral_outbox(tenant_id,event_id,channel)
          VALUES(NEW.tenant_id,NEW.id,'in_app'),(NEW.tenant_id,NEW.id,'email');
       END IF;
       RETURN NEW;
      END $$"""
    )
    op.execute(
        """CREATE TRIGGER reward_notify AFTER INSERT ON referral_events FOR EACH ROW
        WHEN(NEW.kind IN ('eligible','approved','paid','cancelled')) EXECUTE FUNCTION reward_notify()"""
    )
    op.execute(
        """CREATE VIEW referral_stream AS
       SELECT tenant_id,referral_id,event_id,stage,
        CASE stage WHEN 'applied' THEN 1 WHEN 'interview' THEN 2 WHEN 'offer' THEN 3 ELSE 4 END AS seq
        FROM referral_milestones
       UNION ALL SELECT tenant_id,referral_id,id,kind,
         CASE kind WHEN 'eligible' THEN 5 WHEN 'approved' THEN 6 ELSE 7 END
         FROM referral_events WHERE kind IN ('eligible','approved','paid','cancelled')"""
    )
    op.execute("REVOKE ALL ON referral_stream FROM PUBLIC,ats_app")


def downgrade():
    op.execute("LOCK TABLE referral_rewards,referral_actions IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM referral_actions) OR EXISTS(
        SELECT FROM referral_rewards r JOIN referral_milestones m ON r.hire_event_id=m.history_id)
       THEN RAISE EXCEPTION 'Reward records exist'; END IF; END $$"""
    )
    op.execute("DROP VIEW referral_stream")
    for trigger, table, fn in [
        ("reward_notify", "referral_events", "reward_notify"),
        ("reward_evidence", "referral_rewards", "reward_evidence"),
        ("accrue", "referral_milestones", "referral_accrue"),
    ]:
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
        op.execute(f"DROP FUNCTION {fn}()")
    op.execute("DROP TABLE referral_checks,referral_actions")

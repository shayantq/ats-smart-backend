"""Bind employee milestones to validated, same-transaction history."""

from alembic import op

revision = "f9a641ce7820"
down_revision = "b839de7ac314"


def upgrade():
    op.execute(
        """CREATE TABLE referral_milestones(
      seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      tenant_id uuid NOT NULL, referral_id uuid NOT NULL, event_id uuid NOT NULL UNIQUE,
      history_id uuid NOT NULL UNIQUE, stage text NOT NULL,
      UNIQUE(tenant_id,referral_id,stage),
      FOREIGN KEY(tenant_id,referral_id) REFERENCES referrals(tenant_id,id),
      FOREIGN KEY(tenant_id,event_id) REFERENCES referral_events(tenant_id,id),
      FOREIGN KEY(tenant_id,history_id) REFERENCES status_history(tenant_id,id))"""
    )
    op.execute("ALTER TABLE referral_milestones ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON referral_milestones FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON referral_milestones
      FOR EACH ROW EXECUTE FUNCTION ref_check()"""
    )
    op.execute(
        """ALTER TABLE referral_outbox ADD COLUMN retry_after timestamptz,
       ADD COLUMN outcome text NOT NULL DEFAULT 'queued'
       CHECK(outcome IN ('queued','sending','sent','uncertain','suppressed','failed'))"""
    )
    op.execute("UPDATE referral_outbox SET outcome='uncertain' WHERE completed_at IS NOT NULL")
    op.execute(
        """CREATE FUNCTION referral_history_guard() RETURNS trigger LANGUAGE plpgsql
      SECURITY DEFINER SET search_path=pg_catalog AS $$
      BEGIN
        IF EXISTS(SELECT FROM public.referral_milestones WHERE history_id=OLD.id)
        THEN RAISE EXCEPTION 'Immutable milestone history' USING ERRCODE='23514'; END IF;
        RETURN NEW;
      END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION referral_history_guard() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER referral_history_guard BEFORE UPDATE ON status_history
        FOR EACH ROW EXECUTE FUNCTION referral_history_guard()"""
    )
    op.execute(
        """CREATE FUNCTION referral_progress() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
      SET search_path=pg_catalog,public AS $$
      DECLARE rid uuid; hid uuid; eid uuid; milestone text; prev text;
        path text[]:=ARRAY['Draft','Applied','Screening','Technical Interview',
                           'HR Interview','Offer','Accepted','Hired'];
      BEGIN
        SELECT r.id,r.state INTO rid,prev FROM public.referrals r
          JOIN public.referral_decisions d ON d.referral_id=r.id AND d.tenant_id=r.tenant_id
          WHERE r.tenant_id=NEW.tenant_id AND r.application_id=NEW.id AND d.reason='verified'
          AND r.state<>'void' FOR UPDATE OF r;
        IF NOT FOUND THEN RETURN NEW; END IF;
        hid:=nullif(current_setting('app.referral_history',true),'')::uuid;
        IF array_position(path,OLD.current_status::text) IS NULL OR OLD.current_status='Hired'
          OR (NEW.current_status<>'Rejected' AND
              array_position(path,NEW.current_status::text) IS DISTINCT FROM
                array_position(path,OLD.current_status::text)+1)
          OR NOT EXISTS(SELECT FROM public.status_history h WHERE h.id=hid AND h.application_id=NEW.id
            AND h.tenant_id=NEW.tenant_id AND h.old_status=OLD.current_status AND h.new_status=NEW.current_status
            AND EXISTS(SELECT FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='transactionid'
               AND transactionid=h.xmin AND mode='ExclusiveLock' AND granted))
        THEN RAISE EXCEPTION 'Missing valid referral transition' USING ERRCODE='23514'; END IF;
        milestone:=CASE NEW.current_status WHEN 'Applied' THEN 'applied' WHEN 'Screening' THEN 'applied'
          WHEN 'Technical Interview' THEN 'interview' WHEN 'HR Interview' THEN 'interview'
          WHEN 'Offer' THEN 'offer' WHEN 'Accepted' THEN 'offer' WHEN 'Hired' THEN 'hired'
          WHEN 'Rejected' THEN 'rejected' END;
        IF prev=milestone THEN RETURN NEW; END IF;
        UPDATE public.referrals SET state=milestone WHERE id=rid AND tenant_id=NEW.tenant_id;
        SELECT id INTO STRICT eid FROM public.referral_events WHERE tenant_id=NEW.tenant_id
          AND referral_id=rid AND kind=milestone;
        INSERT INTO public.referral_milestones(tenant_id,referral_id,event_id,history_id,stage)
          VALUES(NEW.tenant_id,rid,eid,hid,milestone);
        INSERT INTO public.referral_outbox(tenant_id,event_id,channel)
          VALUES(NEW.tenant_id,eid,'in_app'),(NEW.tenant_id,eid,'email');
        RETURN NEW;
      END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION referral_progress() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER referral_progress AFTER UPDATE OF current_status ON applications
      FOR EACH ROW WHEN(NEW.current_status IS DISTINCT FROM OLD.current_status)
      EXECUTE FUNCTION referral_progress()"""
    )


def downgrade():
    op.execute("DROP TRIGGER referral_progress ON applications")
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM referral_milestones) THEN
        RAISE EXCEPTION 'Referral history exists'; END IF; END $$"""
    )
    op.execute("DROP FUNCTION referral_progress()")
    op.execute("DROP TRIGGER referral_history_guard ON status_history")
    op.execute("DROP FUNCTION referral_history_guard()")
    op.execute("DROP TABLE referral_milestones")
    op.execute("ALTER TABLE referral_outbox DROP COLUMN outcome, DROP COLUMN retry_after")

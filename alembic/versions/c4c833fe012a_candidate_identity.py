"""شناسه‌های کور، بررسی تعارض و تصمیم‌های ادغام در محدودهٔ سازمان."""

from alembic import op

revision = "c4c833fe012a"
down_revision = "f3107bca6d21"
branch_labels = depends_on = None


def states(up):
    kinds = ",'api'" if up else ""
    extra = ",'conflict','merged'" if up else ""
    op.execute(
        f"""ALTER TABLE sourcing_imports DROP CONSTRAINT sourcing_imports_kind_check,
        DROP CONSTRAINT sourcing_imports_state_check,
        ADD CONSTRAINT sourcing_imports_kind_check CHECK(kind IN ('pdf','json'{kinds})),
        ADD CONSTRAINT sourcing_imports_state_check CHECK(state IN
        ('queued','processing','retrying','failed','completed','erased'{extra}))"""
    )


def upgrade():
    states(True)
    op.execute("ALTER TABLE sourced_candidates ADD COLUMN indexed boolean NOT NULL DEFAULT false")
    op.execute("CREATE INDEX ix_sourced_missing ON sourced_candidates(tenant_id,id) WHERE NOT indexed")
    op.execute(
        """CREATE TABLE identity_dirty(tenant_id uuid NOT NULL,candidate_id uuid NOT NULL,
        PRIMARY KEY(tenant_id,candidate_id))"""
    )
    op.execute(
        """CREATE TABLE candidate_keys(
        tenant_id uuid NOT NULL REFERENCES companies(id),token varchar(32) NOT NULL,
        owner_id uuid NOT NULL,origin_id uuid NOT NULL,registered boolean NOT NULL,
        reserved boolean NOT NULL, PRIMARY KEY(tenant_id,token,origin_id))"""
    )
    op.execute("CREATE UNIQUE INDEX uq_reserved_identity ON candidate_keys(tenant_id,token) WHERE reserved")
    op.execute("CREATE INDEX ix_keys_owner ON candidate_keys(tenant_id,owner_id)")
    op.execute("CREATE INDEX ix_keys_origin ON candidate_keys(origin_id)")
    op.execute(
        """CREATE TABLE candidate_reviews(
        import_id uuid PRIMARY KEY, tenant_id uuid NOT NULL,pool_id uuid NOT NULL,
        incoming text NOT NULL, matched jsonb NOT NULL,
        target_id uuid,registered boolean,decision jsonb, confirmed_by uuid,confirmed_at timestamptz,
        FOREIGN KEY(tenant_id,pool_id,import_id) REFERENCES sourcing_imports(tenant_id,pool_id,id),
        FOREIGN KEY(tenant_id,confirmed_by) REFERENCES users(tenant_id,id),
        CHECK(num_nonnulls(target_id,registered,decision,confirmed_by,confirmed_at) IN (0,5)))"""
    )
    op.execute("CREATE INDEX ix_review_target ON candidate_reviews(tenant_id,target_id,confirmed_at)")
    for table in ("identity_dirty", "candidate_keys", "candidate_reviews"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC,ats_app")
    op.execute(
        """CREATE FUNCTION identity_changed() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $$
        DECLARE cid uuid; tid uuid;
        BEGIN
        IF TG_TABLE_NAME='users' THEN
            SELECT id INTO cid FROM public.candidates WHERE user_id=NEW.id;
        ELSIF TG_TABLE_NAME='candidates' THEN cid:=NEW.id;
        ELSE
            IF TG_OP<>'INSERT' THEN
                INSERT INTO public.identity_dirty VALUES(OLD.tenant_id,OLD.candidate_id)
                    ON CONFLICT(tenant_id,candidate_id) DO UPDATE SET candidate_id=excluded.candidate_id;
            END IF;
            IF TG_OP<>'DELETE' THEN
                INSERT INTO public.identity_dirty VALUES(NEW.tenant_id,NEW.candidate_id)
                    ON CONFLICT(tenant_id,candidate_id) DO UPDATE SET candidate_id=excluded.candidate_id;
            END IF;
            RETURN NULL;
        END IF;
        IF cid IS NULL THEN RETURN NULL; END IF;
        FOR tid IN SELECT DISTINCT tenant_id FROM public.applications WHERE candidate_id=cid ORDER BY 1 LOOP
            INSERT INTO public.identity_dirty VALUES(tid,cid)
                ON CONFLICT(tenant_id,candidate_id) DO UPDATE SET candidate_id=excluded.candidate_id;
        END LOOP;
        IF TG_TABLE_NAME='users' THEN
            IF NEW.anonymized_at IS NOT NULL THEN
                DELETE FROM public.candidate_keys WHERE owner_id=cid AND registered;
                UPDATE public.sourcing_imports SET state='erased', fingerprint=NULL
                    WHERE id IN (SELECT import_id FROM public.candidate_reviews WHERE
                        (target_id=cid AND registered) OR (target_id IS NULL AND jsonb_array_length(matched)=1
                        AND NOT EXISTS(SELECT FROM public.sourced_candidates s
                            WHERE s.import_id=public.candidate_reviews.import_id) AND matched @>
                        jsonb_build_array(jsonb_build_object('id',cid::text,'registered',true))));
            END IF;
        END IF;
        RETURN NULL; END $$"""
    )
    op.execute(
        """CREATE FUNCTION identity_cleanup() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,pg_temp AS $$ BEGIN
        IF TG_TABLE_NAME='sourced_candidates' THEN
            DELETE FROM public.candidate_keys WHERE tenant_id=OLD.tenant_id AND owner_id=OLD.id AND NOT registered;
            UPDATE public.sourcing_imports SET state='erased',fingerprint=NULL
                WHERE state='merged' AND id IN (SELECT import_id FROM public.candidate_reviews
                WHERE tenant_id=OLD.tenant_id AND target_id=OLD.id AND NOT registered);
        ELSE
            DELETE FROM public.candidate_keys WHERE origin_id=OLD.id AND tenant_id=OLD.tenant_id;
            DELETE FROM public.candidate_reviews WHERE import_id=OLD.id AND tenant_id=OLD.tenant_id;
            DELETE FROM public.sourced_candidates WHERE import_id=OLD.id AND tenant_id=OLD.tenant_id;
        END IF;
        RETURN NULL; END $$"""
    )
    for fn in ("identity_changed", "identity_cleanup"):
        op.execute(f"REVOKE ALL ON FUNCTION {fn}() FROM PUBLIC,ats_app")
    for table, events in (
        ("applications", "INSERT OR DELETE OR UPDATE OF candidate_id,tenant_id,resume_id"),
        ("resumes", "INSERT OR DELETE OR UPDATE OF parsed_data,candidate_id,tenant_id"),
        ("candidates", "UPDATE OF phone,user_id"),
        ("users", "UPDATE OF email,is_active,anonymized_at,role"),
    ):
        op.execute(
            f"CREATE TRIGGER mark_identity AFTER {events} ON {table} FOR EACH ROW EXECUTE FUNCTION identity_changed()"
        )
    op.execute(
        """CREATE TRIGGER remove_identity AFTER DELETE ON sourced_candidates
        FOR EACH ROW EXECUTE FUNCTION identity_cleanup()"""
    )
    op.execute(
        """CREATE TRIGGER erase_review AFTER UPDATE OF state ON sourcing_imports
        FOR EACH ROW WHEN(NEW.state='erased') EXECUTE FUNCTION identity_cleanup()"""
    )
    op.execute(
        "INSERT INTO identity_dirty SELECT DISTINCT tenant_id,candidate_id FROM applications ON CONFLICT DO NOTHING"
    )


def downgrade():
    op.execute("LOCK TABLE sourcing_imports IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM candidate_reviews) OR EXISTS(
        SELECT FROM sourcing_imports WHERE kind='api' AND fingerprint IS NOT NULL) THEN
        RAISE EXCEPTION 'Active identity data exists; downgrade refused'; END IF; END $$"""
    )
    for table in ("applications", "resumes", "candidates", "users"):
        op.execute(f"DROP TRIGGER mark_identity ON {table}")
    op.execute("DROP TRIGGER remove_identity ON sourced_candidates")
    op.execute("DROP TRIGGER erase_review ON sourcing_imports")
    op.execute("DROP FUNCTION identity_cleanup()")
    op.execute("DROP FUNCTION identity_changed()")
    op.execute("DROP TABLE candidate_reviews,candidate_keys,identity_dirty")
    op.execute("ALTER TABLE sourced_candidates DROP COLUMN indexed")
    op.execute("UPDATE sourcing_imports SET kind='json' WHERE kind='api'")
    states(False)

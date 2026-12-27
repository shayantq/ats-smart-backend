"""ثبت منشأ تغییرناپذیر و تاریخچهٔ ورود در محدودهٔ سازمان."""

from alembic import op

revision = "d8a10b93ef45"
down_revision = "c4c833fe012a"
branch_labels = depends_on = None

FACTS = """SELECT i.id,i.tenant_id,i.created_at,i.kind,coalesce(r.target_id,s.id),
    coalesce(r.registered,false),i.state='merged'
    FROM public.sourcing_imports i LEFT JOIN public.sourced_candidates s ON s.import_id=i.id AND s.tenant_id=i.tenant_id
    LEFT JOIN public.candidate_reviews r ON r.import_id=i.id AND r.tenant_id=i.tenant_id
    WHERE (i.state IN ('merged','completed') OR (i.state='conflict' AND s.id IS NOT NULL))"""


def upgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    for table in ("applications", "candidates"):
        op.execute(
            f"""ALTER TABLE {table} ADD source varchar(32) NOT NULL DEFAULT 'unknown',
            ADD source_metadata jsonb NOT NULL DEFAULT '{{}}' CHECK(jsonb_typeof(source_metadata)='object')"""
        )
    op.execute("ALTER TABLE sourced_candidates ADD source_metadata jsonb NOT NULL DEFAULT '{}'::jsonb")
    op.execute(
        """UPDATE sourced_candidates s SET source_metadata=jsonb_build_object('method',i.kind)
        FROM sourcing_imports i WHERE i.id=s.import_id AND i.tenant_id=s.tenant_id"""
    )
    op.execute("GRANT SELECT(source_metadata) ON sourced_candidates TO ats_app")
    op.execute(
        """CREATE FUNCTION protect_origin() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,public AS $$
        BEGIN
        IF TG_OP='UPDATE' THEN
            IF (NEW.source,NEW.source_metadata) IS DISTINCT FROM (OLD.source,OLD.source_metadata) THEN
                RAISE EXCEPTION 'immutable origin' USING ERRCODE='23514';
            END IF;
        ELSIF TG_TABLE_NAME='sourced_candidates' THEN
            SELECT jsonb_build_object('method',kind) INTO NEW.source_metadata
                FROM public.sourcing_imports WHERE id=NEW.import_id AND tenant_id=NEW.tenant_id;
        ELSIF TG_TABLE_NAME='applications' THEN
            NEW.source_metadata := NEW.source_metadata || jsonb_build_object('pool_member',EXISTS(
                SELECT FROM public.talent_pool_members m JOIN public.talent_pools p
                ON p.id=m.pool_id AND p.tenant_id=m.tenant_id
                WHERE m.tenant_id=NEW.tenant_id AND m.candidate_id=NEW.candidate_id AND p.archived_at IS NULL
                AND m.removed_at IS NULL AND m.added_at<=NEW.created_at AND m.consent_state IN ('granted','expiring')
                AND m.consent_granted_at<=NEW.created_at AND m.consent_expires_at>NEW.created_at));
        END IF;
        RETURN NEW;
        END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION protect_origin() FROM PUBLIC,ats_app")
    for table in ("applications", "candidates", "sourced_candidates"):
        op.execute(
            f"""CREATE TRIGGER protect_origin BEFORE INSERT OR UPDATE OF source,source_metadata ON {table}
            FOR EACH ROW EXECUTE FUNCTION protect_origin()"""
        )
    op.execute(
        """CREATE INDEX ix_app_origin ON applications(tenant_id,candidate_id,created_at,id)
        INCLUDE(source,current_status,job_id)"""
    )
    op.execute("CREATE INDEX ix_app_period ON applications(tenant_id,created_at,job_id)")
    op.execute("CREATE INDEX ix_import_period ON sourcing_imports(tenant_id,created_at) INCLUDE(kind,state)")
    op.execute(
        """CREATE TABLE recruitment_origins(
        import_id uuid PRIMARY KEY REFERENCES sourcing_imports(id) ON DELETE CASCADE,
        tenant_id uuid NOT NULL,created_at timestamptz NOT NULL,method text NOT NULL,
        person_id uuid,registered boolean NOT NULL,merged boolean NOT NULL)"""
    )
    op.execute("INSERT INTO recruitment_origins " + FACTS)
    op.execute("CREATE INDEX ix_origins_person ON recruitment_origins(tenant_id,person_id,created_at)")
    op.execute("ALTER TABLE recruitment_origins ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON recruitment_origins FROM PUBLIC,ats_app")
    op.execute("GRANT SELECT ON recruitment_origins TO ats_app")
    op.execute(
        """CREATE POLICY read_origins ON recruitment_origins FOR SELECT TO ats_app USING (
        app_current_scope()='tenant' AND tenant_id=app_current_tenant()
        AND EXISTS(SELECT FROM users u WHERE u.id=app_current_user_id() AND u.tenant_id=app_current_tenant()
        AND u.is_active AND u.anonymized_at IS NULL AND u.role IN ('Admin','HR_Manager')))"""
    )
    op.execute(
        f"""CREATE FUNCTION capture_origin() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog,public AS $$
        BEGIN
        IF TG_TABLE_NAME='sourced_candidates' THEN
            UPDATE public.recruitment_origins o SET person_id=NEW.id
            WHERE o.import_id=NEW.import_id AND o.tenant_id=NEW.tenant_id AND o.person_id IS NULL
            AND EXISTS(SELECT FROM public.sourcing_imports i WHERE i.id=o.import_id AND i.state='completed');
        ELSIF NEW.state='erased' THEN
            UPDATE public.recruitment_origins SET person_id=NULL,registered=false
            WHERE import_id=NEW.id AND tenant_id=NEW.tenant_id;
        ELSIF NEW.state IN ('completed','merged') THEN
            INSERT INTO public.recruitment_origins {FACTS}
            AND i.id=NEW.id AND i.tenant_id=NEW.tenant_id
            ON CONFLICT(import_id) DO UPDATE SET person_id=excluded.person_id,
                registered=excluded.registered,merged=excluded.merged;
        END IF;
        RETURN NEW; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION capture_origin() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER capture_profile AFTER INSERT ON sourced_candidates
        FOR EACH ROW EXECUTE FUNCTION capture_origin()"""
    )
    op.execute(
        """CREATE TRIGGER capture_origin AFTER INSERT OR UPDATE OF state ON sourcing_imports
        FOR EACH ROW EXECUTE FUNCTION capture_origin()"""
    )


def downgrade():
    op.execute("DROP TRIGGER capture_profile ON sourced_candidates")
    op.execute("DROP TRIGGER capture_origin ON sourcing_imports")
    op.execute("DROP FUNCTION capture_origin()")
    op.execute("DROP TABLE recruitment_origins")
    for idx in ("ix_import_period", "ix_app_period", "ix_app_origin"):
        op.execute(f"DROP INDEX {idx}")
    for table in ("applications", "candidates", "sourced_candidates"):
        op.execute(f"DROP TRIGGER protect_origin ON {table}")
        op.execute(f"ALTER TABLE {table} DROP COLUMN source_metadata")
        if table != "sourced_candidates":
            op.execute(f"ALTER TABLE {table} DROP COLUMN source")
    op.execute("DROP FUNCTION protect_origin()")

"""ورود موقت و رمز‌شدهٔ پروفایل‌های فاقد درخواست استخدام."""

from alembic import op

revision = "f3107bca6d21"
down_revision = "aab3ec7c2814"
branch_labels = depends_on = None


def upgrade():
    op.execute(
        """CREATE TABLE sourcing_imports (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL, user_id uuid NOT NULL,
        pool_id uuid NOT NULL, kind text NOT NULL CHECK(kind IN ('pdf','json')),
        fingerprint text, payload text, state text NOT NULL DEFAULT 'queued',
        attempts int NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),
        error_code text, created_at timestamptz NOT NULL DEFAULT now(),
        due_at timestamptz DEFAULT now(), expires_at timestamptz NOT NULL,
        UNIQUE (tenant_id,pool_id,fingerprint), UNIQUE(tenant_id,pool_id,id),
        FOREIGN KEY(tenant_id,user_id) REFERENCES users(tenant_id,id),
        FOREIGN KEY(tenant_id,pool_id) REFERENCES talent_pools(tenant_id,id),
        CHECK(state IN ('queued','processing','retrying','failed','completed','erased')),
        CHECK((payload IS NOT NULL)=(state IN ('queued','processing','retrying'))),
        CHECK((due_at IS NOT NULL)=(payload IS NOT NULL)),
        CHECK((fingerprint IS NULL)=(state IN ('failed','erased'))),
        CHECK((error_code IS NOT NULL)=(state IN ('failed','retrying'))),
        CHECK(expires_at>created_at AND isfinite(expires_at))
    )"""
    )
    op.execute("CREATE INDEX ix_import_due ON sourcing_imports(due_at,id) WHERE due_at IS NOT NULL")
    op.execute("CREATE INDEX ix_import_expiry ON sourcing_imports(expires_at) WHERE fingerprint IS NOT NULL")
    op.execute(
        """CREATE TABLE sourced_candidates (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL, pool_id uuid NOT NULL,
        import_id uuid NOT NULL UNIQUE, profile text NOT NULL,
        source text NOT NULL DEFAULT 'linkedin' CHECK(source='linkedin'),
        consent_state text NOT NULL DEFAULT 'pending' CHECK(consent_state='pending'),
        added_at timestamptz NOT NULL DEFAULT now(),
        FOREIGN KEY(tenant_id,pool_id,import_id) REFERENCES sourcing_imports(tenant_id,pool_id,id)
    )"""
    )
    op.execute("CREATE INDEX ix_sourced_pool ON sourced_candidates(tenant_id,pool_id,added_at,id)")
    for table, columns in (
        ("sourcing_imports", "id,tenant_id,user_id,pool_id,kind,state,attempts,error_code,created_at,expires_at"),
        ("sourced_candidates", "id,tenant_id,pool_id,import_id,source,consent_state,added_at"),
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC,ats_app")
        op.execute(f"GRANT SELECT({columns}) ON {table} TO ats_app")
        op.execute(
            f"""CREATE POLICY sourcing_manager ON {table} FOR SELECT TO ats_app USING (
          app_current_scope()='tenant' AND tenant_id=app_current_tenant()
          AND EXISTS(SELECT FROM users u WHERE u.id=app_current_user_id() AND u.tenant_id=app_current_tenant()
          AND u.is_active AND u.anonymized_at IS NULL AND u.role IN ('Admin','HR_Manager')))"""
        )
    op.execute(
        """CREATE FUNCTION sourcing_audit() RETURNS trigger LANGUAGE plpgsql
        SET search_path=pg_catalog,pg_temp AS $$ BEGIN
        IF TG_OP='UPDATE' AND NEW.state=OLD.state THEN RETURN NEW; END IF;
        INSERT INTO public.audit(id,tenant_id,user_id,resource_id,action)
        VALUES(gen_random_uuid(),NEW.tenant_id,coalesce(public.app_current_user_id(),NEW.user_id),
        NEW.id,'linkedin.import.'||NEW.state);
        RETURN NEW; END $$"""
    )
    op.execute(
        """CREATE TRIGGER sourcing_state AFTER INSERT OR UPDATE OF state ON sourcing_imports
        FOR EACH ROW EXECUTE FUNCTION sourcing_audit()"""
    )


def downgrade():
    op.execute("LOCK TABLE sourcing_imports,sourced_candidates IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """DO $$ BEGIN IF EXISTS(SELECT FROM sourcing_imports WHERE fingerprint IS NOT NULL) THEN
        RAISE EXCEPTION 'Erase active sourced profiles before downgrade'; END IF; END $$"""
    )
    op.execute("DROP TABLE sourced_candidates")
    op.execute("DROP TABLE sourcing_imports")
    op.execute("DROP FUNCTION sourcing_audit()")

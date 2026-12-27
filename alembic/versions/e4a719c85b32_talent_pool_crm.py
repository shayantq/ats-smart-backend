"""زیرساخت مدیریت استعدادها و ممیزی سازمانی."""

from alembic import op

revision = "e4a719c85b32"
down_revision = "c28f7ab641e3"
branch_labels = None
depends_on = None

TABLES = {
    "talent_pools": ("created_by", "name, description, archived_at"),
    "candidate_tags": ("created_by", "name, description"),
    "candidate_notes": ("author_id", "content, is_private"),
    "candidate_note_mentions": (None, None),
    "candidate_tag_links": ("added_by", None),
    "talent_pool_members": ("added_by", "removed_at, removed_by"),
}

SCOPE = """app_current_scope() = 'tenant' AND tenant_id = app_current_tenant()
    AND EXISTS (SELECT 1 FROM users u WHERE u.id = app_current_user_id()
        AND u.tenant_id = app_current_tenant() AND u.is_active AND u.role IN ('Admin','HR_Manager'))"""
AUTHOR = "author_id = app_current_user_id()"
NOTE = """EXISTS (SELECT 1 FROM candidate_notes n WHERE n.id = note_id
    AND n.tenant_id = app_current_tenant()"""
TARGET = """EXISTS (SELECT 1 FROM users u WHERE u.id = candidate_note_mentions.user_id
    AND u.tenant_id = app_current_tenant() AND u.is_active AND u.role IN ('Admin','HR_Manager'))"""


def policies(table, actor, updates):
    read = write = SCOPE
    if table == "candidate_notes":
        read += f" AND (NOT is_private OR {AUTHOR})"
        write += f" AND {AUTHOR}"
    if table == "candidate_note_mentions":
        read += f" AND {NOTE})"
        write += f" AND {NOTE} AND {AUTHOR})"
    insert = write + (f" AND {actor} = app_current_user_id()" if actor else f" AND {TARGET}")
    if table == "candidate_note_mentions":
        insert += f" AND {NOTE} AND NOT n.is_private)"
    if table == "talent_pool_members":
        insert += """ AND removed_at IS NULL AND added_at = now()
            AND consent_expires_at > clock_timestamp()
            AND EXISTS (SELECT 1 FROM talent_pools p WHERE p.id = pool_id AND p.archived_at IS NULL)"""
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON {table} FROM ats_app")
    op.execute(f"GRANT SELECT, INSERT ON {table} TO ats_app")
    op.execute(f"CREATE POLICY crm_read ON {table} FOR SELECT USING ({read})")
    op.execute(f"CREATE POLICY crm_insert ON {table} FOR INSERT WITH CHECK ({insert})")
    if updates:
        check = write
        if table == "talent_pool_members":
            write += " AND removed_at IS NULL"
            check += " AND removed_at <= clock_timestamp() AND removed_at IS NOT NULL AND removed_by = app_current_user_id()"
        op.execute(f"GRANT UPDATE ({updates}) ON {table} TO ats_app")
        op.execute(f"CREATE POLICY crm_update ON {table} FOR UPDATE USING ({write}) WITH CHECK ({check})")
    if table not in ("talent_pools", "talent_pool_members"):
        op.execute(f"GRANT DELETE ON {table} TO ats_app")
        op.execute(f"CREATE POLICY crm_delete ON {table} FOR DELETE USING ({write})")
    op.execute(f"""CREATE TRIGGER crm_audit AFTER INSERT OR UPDATE OR DELETE ON {table}
        FOR EACH ROW EXECUTE FUNCTION crm_audit_change()""")


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE users ADD CONSTRAINT uq_users_tenant_id_id UNIQUE (tenant_id, id)")
    op.execute("""ALTER TABLE applications ADD CONSTRAINT uq_application_candidate_scope
        UNIQUE (tenant_id, candidate_id, id)""")
    op.execute("""CREATE TABLE candidate_tags (
    name VARCHAR(100) NOT NULL,
    description TEXT,
    created_by UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, created_by) REFERENCES users (tenant_id, id),
    UNIQUE (tenant_id, id),
    CONSTRAINT ck_tag_name CHECK (name ~ '[^[:space:]]'),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""")
    op.execute("""CREATE INDEX ix_candidate_tags_tenant_id ON candidate_tags (tenant_id)""")
    op.execute("""CREATE INDEX ix_tag_cursor ON candidate_tags (tenant_id, created_at, id)""")
    op.execute("""CREATE UNIQUE INDEX uq_tag_name ON candidate_tags (tenant_id, lower(btrim(name)))""")
    op.execute("""CREATE TABLE talent_pools (
    name VARCHAR(160) NOT NULL,
    description TEXT,
    created_by UUID NOT NULL,
    archived_at TIMESTAMP WITH TIME ZONE,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, created_by) REFERENCES users (tenant_id, id),
    UNIQUE (tenant_id, id),
    CONSTRAINT ck_pool_name CHECK (name ~ '[^[:space:]]'),
    CONSTRAINT ck_pool_archive CHECK (archived_at >= created_at),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""")
    op.execute("""CREATE INDEX ix_pool_cursor ON talent_pools (tenant_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_talent_pools_tenant_id ON talent_pools (tenant_id)""")
    op.execute("""CREATE UNIQUE INDEX uq_pool_live_name ON talent_pools (tenant_id, lower(btrim(name))) WHERE archived_at IS NULL""")
    op.execute("""CREATE TABLE candidate_notes (
    author_id UUID NOT NULL,
    content TEXT NOT NULL,
    is_private BOOLEAN DEFAULT true NOT NULL,
    application_id UUID NOT NULL,
    candidate_id UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, candidate_id, application_id) REFERENCES applications (tenant_id, candidate_id, id),
    FOREIGN KEY(tenant_id, author_id) REFERENCES users (tenant_id, id),
    UNIQUE (tenant_id, id),
    CONSTRAINT ck_note_content CHECK (content ~ '[^[:space:]]'),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""")
    op.execute("""CREATE INDEX ix_candidate_notes_tenant_id ON candidate_notes (tenant_id)""")
    op.execute("""CREATE INDEX ix_note_cursor ON candidate_notes (tenant_id, candidate_id, created_at, id)""")
    op.execute("""CREATE TABLE candidate_tag_links (
    tag_id UUID NOT NULL,
    added_by UUID NOT NULL,
    application_id UUID NOT NULL,
    candidate_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, candidate_id, application_id) REFERENCES applications (tenant_id, candidate_id, id),
    FOREIGN KEY(tenant_id, tag_id) REFERENCES candidate_tags (tenant_id, id),
    FOREIGN KEY(tenant_id, added_by) REFERENCES users (tenant_id, id),
    UNIQUE (tenant_id, candidate_id, tag_id),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""")
    op.execute("""CREATE INDEX ix_candidate_tag_links_tenant_id ON candidate_tag_links (tenant_id)""")
    op.execute("""CREATE INDEX ix_tag_candidates ON candidate_tag_links (tenant_id, tag_id, candidate_id)""")
    op.execute("""CREATE INDEX ix_tag_link_cursor ON candidate_tag_links (tenant_id, candidate_id, created_at, id)""")
    op.execute("""CREATE TABLE talent_pool_members (
    pool_id UUID NOT NULL,
    source VARCHAR(64) NOT NULL,
    added_by UUID NOT NULL,
    added_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    consent_granted_at TIMESTAMP WITH TIME ZONE NOT NULL,
    consent_version VARCHAR(80) NOT NULL,
    consent_expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    removed_at TIMESTAMP WITH TIME ZONE,
    removed_by UUID,
    application_id UUID NOT NULL,
    candidate_id UUID NOT NULL,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, candidate_id, application_id) REFERENCES applications (tenant_id, candidate_id, id),
    FOREIGN KEY(tenant_id, pool_id) REFERENCES talent_pools (tenant_id, id),
    FOREIGN KEY(tenant_id, added_by) REFERENCES users (tenant_id, id),
    FOREIGN KEY(tenant_id, removed_by) REFERENCES users (tenant_id, id),
    CONSTRAINT ck_member_source CHECK (source ~ '[^[:space:]]' AND consent_version ~ '[^[:space:]]'),
    CONSTRAINT ck_member_consent CHECK (consent_granted_at <= added_at AND added_at < consent_expires_at AND isfinite(consent_expires_at) AND isfinite(consent_granted_at)),
    CONSTRAINT ck_member_end CHECK (removed_at >= added_at AND (removed_at IS NOT NULL OR removed_by IS NULL)),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""")
    op.execute("""CREATE INDEX ix_member_cursor ON talent_pool_members (tenant_id, pool_id, added_at, id)""")
    op.execute("""CREATE INDEX ix_member_expiry ON talent_pool_members (tenant_id, consent_expires_at, id) WHERE removed_at IS NULL""")
    op.execute("""CREATE INDEX ix_member_history ON talent_pool_members (tenant_id, candidate_id, added_at, id)""")
    op.execute("""CREATE INDEX ix_talent_pool_members_tenant_id ON talent_pool_members (tenant_id)""")
    op.execute("""CREATE UNIQUE INDEX uq_member_open ON talent_pool_members (tenant_id, pool_id, candidate_id) WHERE removed_at IS NULL""")
    op.execute("""CREATE TABLE candidate_note_mentions (
    note_id UUID NOT NULL,
    user_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, note_id) REFERENCES candidate_notes (tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY(tenant_id, user_id) REFERENCES users (tenant_id, id),
    UNIQUE (tenant_id, note_id, user_id),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""")
    op.execute("""CREATE INDEX ix_candidate_note_mentions_tenant_id ON candidate_note_mentions (tenant_id)""")
    op.execute("""CREATE INDEX ix_mention_user ON candidate_note_mentions (tenant_id, user_id, created_at, id)""")
    op.execute("""ALTER TABLE audit ADD COLUMN tenant_id uuid REFERENCES companies(id),
        ADD COLUMN resource_id uuid""")
    op.execute("CREATE INDEX ix_audit_crm ON audit (tenant_id, resource_id, timestamp) WHERE tenant_id IS NOT NULL")
    op.execute("ALTER TABLE audit ENABLE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY audit_legacy ON audit FOR ALL TO ats_app
        USING (tenant_id IS NULL) WITH CHECK (tenant_id IS NULL AND resource_id IS NULL AND action NOT LIKE 'crm.%')""")
    op.execute(f"""CREATE POLICY audit_crm ON audit FOR SELECT TO ats_app
        USING ({SCOPE} AND user_id = app_current_user_id())""")
    op.execute("""CREATE FUNCTION crm_audit_change() RETURNS trigger LANGUAGE plpgsql
        SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            item record;
            operation text := TG_OP;
        BEGIN
            IF TG_OP = 'DELETE' THEN item := OLD; ELSE item := NEW; END IF;
            IF TG_TABLE_NAME = 'talent_pool_members' AND TG_OP = 'UPDATE' THEN
                operation := 'REMOVE';
            ELSIF TG_TABLE_NAME = 'talent_pools' AND TG_OP = 'UPDATE' THEN
                IF OLD.archived_at IS DISTINCT FROM NEW.archived_at THEN
                    operation := CASE WHEN NEW.archived_at IS NULL THEN 'RESTORE' ELSE 'ARCHIVE' END;
                END IF;
            END IF;
            INSERT INTO public.audit (id, tenant_id, user_id, action, resource_id)
            VALUES (gen_random_uuid(), item.tenant_id, public.app_current_user_id(),
                    'crm.' || TG_TABLE_NAME || '.' || operation, item.id);
            RETURN NULL;
        END $$""")
    op.execute("REVOKE ALL ON FUNCTION crm_audit_change() FROM PUBLIC, ats_app")
    op.execute("""CREATE FUNCTION crm_touch() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at := clock_timestamp();
            RETURN NEW;
        END $$""")
    for table, (actor, updates) in TABLES.items():
        policies(table, actor, updates)
    for table in ("talent_pools", "candidate_notes"):
        op.execute(f"""CREATE TRIGGER crm_time BEFORE UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION crm_touch()""")


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    # حذف ستون‌های تفکیک سازمان، سوابق قبلی را در دسترس سایر سازمان‌ها قرار می‌دهد.
    op.execute("LOCK TABLE audit IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM audit WHERE tenant_id IS NOT NULL) THEN
            RAISE EXCEPTION 'Archive tenant audit records securely before downgrade';
        END IF;
    END $$""")
    for table in reversed(TABLES):
        op.drop_table(table)
    op.execute("DROP FUNCTION crm_touch()")
    op.execute("DROP FUNCTION crm_audit_change()")
    op.execute("DROP POLICY audit_crm ON audit")
    op.execute("DROP POLICY audit_legacy ON audit")
    op.execute("ALTER TABLE audit DISABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit DROP COLUMN resource_id, DROP COLUMN tenant_id")
    op.drop_constraint("uq_application_candidate_scope", "applications", type_="unique")
    op.drop_constraint("uq_users_tenant_id_id", "users", type_="unique")

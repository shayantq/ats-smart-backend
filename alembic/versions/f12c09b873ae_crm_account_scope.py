"""بستن دسترسی CRM به حساب غیرفعال و کنترل ارجاع پیشنهادها."""

from alembic import op

revision = "f12c09b873ae"
down_revision = "d86b2e401ca7"
branch_labels = depends_on = None

TABLES = ("candidate_notes", "candidate_tag_links", "talent_pool_members", "talent_recommendations")


def upgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    op.execute(
        "CREATE INDEX ix_member_account ON talent_pool_members(candidate_id,tenant_id) WHERE candidate_id IS NOT NULL"
    )
    op.execute("CREATE INDEX ix_rec_candidate ON talent_recommendations(tenant_id,candidate_id,created_at,id)")
    op.execute(
        """ALTER TABLE talent_pool_members ADD CONSTRAINT uq_member_binding
        UNIQUE(tenant_id,candidate_id,application_id,id)"""
    )
    op.execute(
        """ALTER TABLE talent_recommendations ADD CONSTRAINT fk_rec_binding
        FOREIGN KEY(tenant_id,candidate_id,application_id,membership_id)
        REFERENCES talent_pool_members(tenant_id,candidate_id,application_id,id)"""
    )
    op.execute(
        """CREATE FUNCTION crm_live_applicant(t uuid,c uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
        SELECT public.app_current_scope()='tenant' AND t=public.app_current_tenant()
        AND EXISTS(SELECT FROM public.users staff WHERE staff.id=public.app_current_user_id()
            AND staff.tenant_id=t AND staff.is_active AND staff.role IN ('Admin','HR_Manager'))
        AND EXISTS(SELECT FROM public.candidates a JOIN public.users u ON a.user_id=u.id
            WHERE a.id=c AND u.is_active AND u.anonymized_at IS NULL AND u.role='Candidate'
            AND EXISTS(SELECT FROM public.applications x WHERE x.tenant_id=t AND x.candidate_id=c))
        $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION crm_live_applicant(uuid,uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION crm_live_applicant(uuid,uuid) TO ats_app")
    for table in TABLES:
        op.execute(
            f"""CREATE POLICY crm_live ON {table} AS RESTRICTIVE TO ats_app
            USING (crm_live_applicant(tenant_id,candidate_id))"""
        )


def downgrade():
    op.execute("SET LOCAL lock_timeout='5s'")
    for table in TABLES:
        op.execute(f"DROP POLICY crm_live ON {table}")
    op.execute("DROP FUNCTION crm_live_applicant(uuid,uuid)")
    op.execute("ALTER TABLE talent_recommendations DROP CONSTRAINT fk_rec_binding")
    op.execute("ALTER TABLE talent_pool_members DROP CONSTRAINT uq_member_binding")
    op.execute("DROP INDEX ix_rec_candidate")
    op.execute("DROP INDEX ix_member_account")

"""Purpose-bound matching grants, coalescing job outbox and ranked results."""

from alembic import op

revision = "e713c9ad425b"
down_revision = "d8a10b93ef45"

PRIVATE = ("talent_matching_grants", "talent_matching_runs", "job_talent_suggestions")


def upgrade():
    op.execute("ALTER TABLE jobs ADD CONSTRAINT uq_matching_job UNIQUE(tenant_id,id)")
    op.execute(
        """CREATE TABLE talent_matching_grants(
        tenant_id uuid NOT NULL, member_id uuid NOT NULL, candidate_id uuid NOT NULL,
        application_id uuid NOT NULL, granted_at timestamptz NOT NULL,
        PRIMARY KEY(tenant_id,member_id), UNIQUE(tenant_id,member_id,candidate_id),
        FOREIGN KEY(tenant_id,candidate_id,application_id,member_id)
        REFERENCES talent_pool_members(tenant_id,candidate_id,application_id,id) ON DELETE CASCADE)"""
    )
    op.execute(
        """CREATE TABLE talent_matching_runs(
        tenant_id uuid NOT NULL, job_id uuid NOT NULL, revision uuid NOT NULL DEFAULT gen_random_uuid(),
        due_at timestamptz DEFAULT now(), completed_at timestamptz, attempts integer NOT NULL DEFAULT 0,
        PRIMARY KEY(tenant_id,job_id), UNIQUE(tenant_id,job_id,revision),
        FOREIGN KEY(tenant_id,job_id) REFERENCES jobs(tenant_id,id) ON DELETE CASCADE)"""
    )
    op.execute("CREATE INDEX ix_matching_due ON talent_matching_runs(due_at,job_id) WHERE due_at IS NOT NULL")
    op.execute(
        """CREATE TABLE job_talent_suggestions(
        tenant_id uuid NOT NULL REFERENCES companies(id), job_id uuid NOT NULL, revision uuid NOT NULL,
        member_id uuid NOT NULL, candidate_id uuid NOT NULL, rank integer NOT NULL CHECK(rank BETWEEN 1 AND 20),
        score integer NOT NULL CHECK(score BETWEEN 1 AND 100), evidence jsonb NOT NULL,
        PRIMARY KEY(tenant_id,job_id,candidate_id), UNIQUE(tenant_id,job_id,rank),
        FOREIGN KEY(tenant_id,job_id,revision)
        REFERENCES talent_matching_runs(tenant_id,job_id,revision) ON DELETE CASCADE,
        FOREIGN KEY(tenant_id,member_id,candidate_id)
        REFERENCES talent_matching_grants(tenant_id,member_id,candidate_id) ON DELETE CASCADE)"""
    )
    op.execute("CREATE INDEX ix_matching_member ON job_talent_suggestions(tenant_id,member_id)")
    op.execute("CREATE INDEX ix_matching_existing ON applications(tenant_id,job_id,candidate_id)")
    for table in PRIVATE:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC,ats_app")

    op.execute(
        """CREATE VIEW matching_eligible AS
        SELECT g.tenant_id,g.member_id,g.candidate_id,c.skills,r.skill_analysis
        FROM talent_matching_grants g JOIN talent_pool_members m ON (m.tenant_id,m.id)=(g.tenant_id,g.member_id)
        JOIN talent_pools p ON (p.tenant_id,p.id)=(m.tenant_id,m.pool_id)
        JOIN candidates c ON c.id=g.candidate_id JOIN users u ON u.id=c.user_id
        JOIN applications a ON (a.tenant_id,a.candidate_id,a.id)=(g.tenant_id,g.candidate_id,g.application_id)
        LEFT JOIN resumes r ON (r.tenant_id,r.candidate_id,r.id)=(a.tenant_id,a.candidate_id,a.resume_id)
        WHERE u.is_active AND u.anonymized_at IS NULL AND u.role='Candidate'
        AND m.removed_at IS NULL AND p.archived_at IS NULL AND m.consent_state IN ('granted','expiring')
        AND g.granted_at=m.consent_granted_at AND g.granted_at<=statement_timestamp()
        AND m.consent_expires_at>statement_timestamp()"""
    )
    op.execute("REVOKE ALL ON matching_eligible FROM PUBLIC,ats_app")
    op.execute(
        """CREATE FUNCTION matching_visible(t uuid,j uuid,m uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
        SELECT public.app_current_scope()='tenant' AND public.app_current_tenant()=t
        AND EXISTS(SELECT FROM public.users WHERE id=public.app_current_user_id() AND tenant_id=t
                   AND is_active AND role IN ('Admin','HR_Manager'))
        AND EXISTS(SELECT FROM public.matching_eligible e WHERE e.tenant_id=t AND e.member_id=m
            AND NOT EXISTS(SELECT FROM public.applications a WHERE a.tenant_id=t AND a.job_id=j
                           AND a.candidate_id=e.candidate_id)) $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION matching_visible(uuid,uuid,uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION matching_visible(uuid,uuid,uuid) TO ats_app")
    op.execute("GRANT SELECT ON job_talent_suggestions TO ats_app")
    op.execute(
        """CREATE POLICY matching_manager ON job_talent_suggestions FOR SELECT TO ats_app
        USING (tenant_id=app_current_tenant() AND matching_visible(tenant_id,job_id,member_id))"""
    )
    op.execute(
        """CREATE FUNCTION matching_publish() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$ BEGIN
        DELETE FROM public.talent_matching_runs WHERE tenant_id=NEW.tenant_id AND job_id=NEW.id;
        IF NEW.status='Active' THEN
            INSERT INTO public.talent_matching_runs(tenant_id,job_id) VALUES(NEW.tenant_id,NEW.id);
        END IF;
        RETURN NEW; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION matching_publish() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER matching_publish AFTER INSERT OR UPDATE OF status,title,skills_required,
        description,required_seniority,required_education,location ON jobs
        FOR EACH ROW EXECUTE FUNCTION matching_publish()"""
    )
    op.execute(
        """CREATE FUNCTION matching_revoke() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$ BEGIN
        DELETE FROM public.talent_matching_grants WHERE tenant_id=OLD.tenant_id AND member_id=OLD.id;
        RETURN NEW; END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION matching_revoke() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER matching_revoke BEFORE UPDATE ON talent_pool_members FOR EACH ROW
        WHEN (NEW.removed_at IS NOT NULL OR NEW.consent_state NOT IN ('granted','expiring')
          OR OLD.consent_granted_at IS DISTINCT FROM NEW.consent_granted_at
          OR OLD.candidate_id IS DISTINCT FROM NEW.candidate_id)
        EXECUTE FUNCTION matching_revoke()"""
    )


def downgrade():
    op.execute("DROP TRIGGER matching_revoke ON talent_pool_members")
    op.execute("DROP FUNCTION matching_revoke()")
    op.execute("DROP TRIGGER matching_publish ON jobs")
    op.execute("DROP FUNCTION matching_publish()")
    op.execute("DROP TABLE job_talent_suggestions")
    op.execute("DROP FUNCTION matching_visible(uuid,uuid,uuid)")
    op.execute("DROP VIEW matching_eligible")
    op.execute("DROP TABLE talent_matching_grants,talent_matching_runs")
    op.execute("ALTER TABLE jobs DROP CONSTRAINT uq_matching_job")
    op.execute("DROP INDEX ix_matching_existing")

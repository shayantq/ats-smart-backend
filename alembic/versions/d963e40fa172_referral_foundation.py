"""Employee referrals and auditable rewards. Frozen PostgreSQL 16 schema."""

from alembic import op

revision = "d963e40fa172"
down_revision = "c857d92b4ef1"

TABLES = [
    "referral_grants",
    "referral_links",
    "referral_policies",
    "referral_policy_versions",
    "referrals",
    "referral_events",
    "referral_rewards",
    "referral_outbox",
    "referral_payments",
    "referral_reward_history",
]
DDL = [
    """CREATE TABLE referral_grants (
    user_id UUID NOT NULL,
    capability VARCHAR NOT NULL,
    granted_by UUID NOT NULL,
    revoked_at TIMESTAMP WITH TIME ZONE,
    revoked_by UUID,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, user_id) REFERENCES users (tenant_id, id),
    FOREIGN KEY(tenant_id, granted_by) REFERENCES users (tenant_id, id),
    FOREIGN KEY(tenant_id, revoked_by) REFERENCES users (tenant_id, id),
    CHECK (capability IN ('employee','finance')),
    CHECK ((revoked_at IS NULL) = (revoked_by IS NULL) AND revoked_at >= created_at),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""",
    """CREATE INDEX ix_referral_grants_tenant_id ON referral_grants (tenant_id)""",
    """CREATE UNIQUE INDEX referral_active_grant ON referral_grants (tenant_id, user_id, capability)
       WHERE revoked_at IS NULL""",
    """CREATE TABLE referral_links (
    employee_id UUID NOT NULL,
    job_id UUID NOT NULL,
    code VARCHAR NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE,
    revoked_at TIMESTAMP WITH TIME ZONE,
    clicks BIGINT DEFAULT 0 NOT NULL,
    registrations BIGINT DEFAULT 0 NOT NULL,
    applications BIGINT DEFAULT 0 NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, employee_id) REFERENCES users (tenant_id, id),
    FOREIGN KEY(tenant_id, job_id) REFERENCES jobs (tenant_id, id),
    UNIQUE (tenant_id, job_id, employee_id, id),
    CHECK (code ~ '^[A-Za-z0-9_-]{22}$' AND expires_at>created_at AND revoked_at>=created_at),
    CHECK (clicks>=0 AND registrations>=0 AND applications>=0),
    UNIQUE (code),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""",
    """CREATE INDEX ix_referral_links_tenant_id ON referral_links (tenant_id)""",
    """CREATE UNIQUE INDEX referral_live_link ON referral_links (tenant_id, employee_id, job_id)
       WHERE revoked_at IS NULL""",
    """CREATE TABLE referral_policies (
    job_id UUID,
    seniority VARCHAR,
    created_by UUID NOT NULL,
    retired_at TIMESTAMP WITH TIME ZONE,
    retired_by UUID,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (tenant_id, id),
    FOREIGN KEY(tenant_id, job_id) REFERENCES jobs (tenant_id, id),
    FOREIGN KEY(tenant_id, created_by) REFERENCES users (tenant_id, id),
    FOREIGN KEY(tenant_id, retired_by) REFERENCES users (tenant_id, id),
    CHECK (seniority IS NULL OR (seniority=lower(btrim(seniority)) AND length(seniority) BETWEEN 1 AND 50)),
    CHECK ((retired_at IS NULL) = (retired_by IS NULL) AND retired_at >= created_at),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""",
    """CREATE INDEX ix_referral_policies_tenant_id ON referral_policies (tenant_id)""",
    """CREATE UNIQUE INDEX referral_live_policy ON referral_policies (tenant_id, job_id, seniority)
       NULLS NOT DISTINCT WHERE retired_at IS NULL""",
    """CREATE TABLE referral_policy_versions (
    policy_id UUID NOT NULL,
    version INTEGER NOT NULL,
    created_by UUID NOT NULL,
    amount NUMERIC NOT NULL,
    currency VARCHAR NOT NULL,
    probation_days INTEGER NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (tenant_id, id),
    FOREIGN KEY(tenant_id, policy_id) REFERENCES referral_policies (tenant_id, id),
    FOREIGN KEY(tenant_id, created_by) REFERENCES users (tenant_id, id),
    UNIQUE (tenant_id, policy_id, version),
    CHECK (version>0 AND probation_days BETWEEN 0 AND 36500),
    CHECK (amount>0 AND amount<1e18 AND amount=trunc(amount,4) AND currency ~ '^[A-Z]{3}$'),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""",
    """CREATE INDEX ix_referral_policy_versions_tenant_id ON referral_policy_versions (tenant_id)""",
    """CREATE TABLE referrals (
    job_id UUID NOT NULL,
    employee_id UUID NOT NULL,
    candidate_id UUID NOT NULL,
    application_id UUID NOT NULL,
    link_id UUID,
    version_id UUID NOT NULL,
    state VARCHAR DEFAULT 'attributed' NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, employee_id) REFERENCES users (tenant_id, id),
    FOREIGN KEY(tenant_id, job_id) REFERENCES jobs (tenant_id, id),
    FOREIGN KEY(tenant_id, job_id, candidate_id, application_id)
      REFERENCES applications (tenant_id, job_id, candidate_id, id),
    FOREIGN KEY(tenant_id, job_id, employee_id, link_id) REFERENCES referral_links (tenant_id, job_id, employee_id, id),
    FOREIGN KEY(tenant_id, version_id) REFERENCES referral_policy_versions (tenant_id, id),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, employee_id, id),
    UNIQUE (tenant_id, application_id),
    UNIQUE (tenant_id, job_id, candidate_id),
    CHECK (state IN ('attributed','applied','interview','offer','hired','rejected','void')),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""",
    """CREATE INDEX ix_referrals_tenant_id ON referrals (tenant_id)""",
    """CREATE INDEX referral_employee_feed ON referrals (tenant_id, employee_id, created_at, id)""",
    """CREATE TABLE referral_events (
    referral_id UUID NOT NULL,
    kind VARCHAR NOT NULL,
    operation_id UUID NOT NULL,
    actor_id UUID,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, referral_id) REFERENCES referrals (tenant_id, id),
    FOREIGN KEY(tenant_id, actor_id) REFERENCES users (tenant_id, id),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, operation_id),
    CHECK (kind IN ('attributed','applied','interview','offer','hired','rejected','void',
                    'pending','eligible','approved','paid','cancelled')),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""",
    """CREATE INDEX ix_referral_events_tenant_id ON referral_events (tenant_id)""",
    """CREATE INDEX referral_timeline ON referral_events (tenant_id, referral_id, created_at)""",
    """CREATE TABLE referral_rewards (
    referral_id UUID NOT NULL,
    employee_id UUID NOT NULL,
    hire_event_id UUID NOT NULL,
    amount NUMERIC NOT NULL,
    currency VARCHAR NOT NULL,
    hired_at TIMESTAMP WITH TIME ZONE NOT NULL,
    due_at TIMESTAMP WITH TIME ZONE NOT NULL,
    verified_by UUID,
    eligible_at TIMESTAMP WITH TIME ZONE,
    approved_at TIMESTAMP WITH TIME ZONE,
    approved_by UUID,
    state VARCHAR DEFAULT 'pending' NOT NULL,
    actor_id UUID,
    operation_id UUID DEFAULT gen_random_uuid() NOT NULL,
    reason VARCHAR,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, employee_id, referral_id) REFERENCES referrals (tenant_id, employee_id, id),
    FOREIGN KEY(tenant_id, actor_id) REFERENCES users (tenant_id, id),
    FOREIGN KEY(tenant_id, verified_by) REFERENCES users (tenant_id, id),
    FOREIGN KEY(tenant_id, approved_by) REFERENCES users (tenant_id, id),
    FOREIGN KEY(tenant_id, hire_event_id) REFERENCES status_history (tenant_id, id),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, referral_id),
    CHECK (state IN ('pending','eligible','approved','paid','cancelled')),
    CHECK (due_at>=hired_at AND eligible_at>=due_at AND approved_at>=eligible_at),
    UNIQUE (hire_event_id),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""",
    """CREATE INDEX ix_referral_rewards_tenant_id ON referral_rewards (tenant_id)""",
    """CREATE INDEX referral_due ON referral_rewards (due_at, id) WHERE state='pending'""",
    """CREATE INDEX referral_queue ON referral_rewards (tenant_id, state, created_at)""",
    """CREATE TABLE referral_outbox (
    event_id UUID NOT NULL,
    channel VARCHAR NOT NULL,
    due_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    lease UUID,
    attempts INTEGER DEFAULT 0 NOT NULL,
    completed_at TIMESTAMP WITH TIME ZONE,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, event_id) REFERENCES referral_events (tenant_id, id),
    UNIQUE (tenant_id, event_id, channel),
    CHECK (channel IN ('in_app','email') AND attempts>=0),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""",
    """CREATE INDEX ix_referral_outbox_tenant_id ON referral_outbox (tenant_id)""",
    """CREATE INDEX referral_dispatch ON referral_outbox (due_at, id) WHERE completed_at IS NULL""",
    """CREATE TABLE referral_payments (
    reward_id UUID NOT NULL,
    recorded_by UUID NOT NULL,
    operation_id UUID NOT NULL,
    reference VARCHAR NOT NULL,
    paid_at TIMESTAMP WITH TIME ZONE NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, reward_id) REFERENCES referral_rewards (tenant_id, id),
    FOREIGN KEY(tenant_id, recorded_by) REFERENCES users (tenant_id, id),
    UNIQUE (tenant_id, reward_id),
    UNIQUE (tenant_id, operation_id),
    UNIQUE (tenant_id, reference),
    CHECK (reference=btrim(reference) AND length(reference) BETWEEN 1 AND 128 AND paid_at<=created_at),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""",
    """CREATE INDEX ix_referral_payments_tenant_id ON referral_payments (tenant_id)""",
    """CREATE TABLE referral_reward_history (
    reward_id UUID NOT NULL,
    operation_id UUID NOT NULL,
    previous_state VARCHAR,
    state VARCHAR NOT NULL,
    actor_id UUID,
    reason VARCHAR,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    tenant_id UUID NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, reward_id) REFERENCES referral_rewards (tenant_id, id),
    FOREIGN KEY(tenant_id, actor_id) REFERENCES users (tenant_id, id),
    UNIQUE (tenant_id, operation_id),
    UNIQUE (tenant_id, reward_id, state),
    FOREIGN KEY(tenant_id) REFERENCES companies (id)
)""",
    """CREATE INDEX ix_referral_reward_history_tenant_id ON referral_reward_history (tenant_id)""",
]

# Only the trusted service context writes. Ordinary requests have scoped, read-only access.
FUNCTIONS = {
    "ref_check": """
    BEGIN
      RAISE EXCEPTION 'Immutable referral record: %',TG_TABLE_NAME USING ERRCODE='23514';
    END""",
    "ref_config": """
    DECLARE actor uuid; required text; next_version int;
    BEGIN
      IF TG_OP='INSERT' THEN NEW.created_at:=clock_timestamp(); END IF;
      IF TG_TABLE_NAME='referral_grants' THEN
        IF TG_OP='UPDATE' THEN
          IF OLD.revoked_at IS NOT NULL OR NEW.revoked_by IS NULL OR
             to_jsonb(NEW)-ARRAY['revoked_at','revoked_by'] <> to_jsonb(OLD)-ARRAY['revoked_at','revoked_by']
          THEN RAISE EXCEPTION 'Invalid grant change'; END IF;
          NEW.revoked_at:=clock_timestamp(); actor:=NEW.revoked_by;
        ELSE
          IF NEW.revoked_at IS NOT NULL OR NOT EXISTS(
             SELECT FROM users WHERE tenant_id=NEW.tenant_id AND id=NEW.user_id AND is_active
             AND anonymized_at IS NULL AND role IN ('Employee','Interviewer','HR_Manager','Admin','Finance') FOR SHARE)
          THEN RAISE EXCEPTION 'Invalid employee'; END IF;
          actor:=NEW.granted_by;
          IF NEW.capability='finance' AND actor=NEW.user_id THEN RAISE EXCEPTION 'Self grant'; END IF;
        END IF;
        required:='admin';
      ELSIF TG_TABLE_NAME='referral_policies' THEN
        IF TG_OP='UPDATE' THEN
          IF OLD.retired_at IS NOT NULL OR NEW.retired_by IS NULL OR
             to_jsonb(NEW)-ARRAY['retired_at','retired_by'] <> to_jsonb(OLD)-ARRAY['retired_at','retired_by']
          THEN RAISE EXCEPTION 'Invalid policy change'; END IF;
          NEW.retired_at:=clock_timestamp(); actor:=NEW.retired_by;
        ELSE
          IF NEW.retired_at IS NOT NULL THEN RAISE EXCEPTION 'Invalid retirement'; END IF;
          actor:=NEW.created_by;
        END IF;
      ELSE
        actor:=NEW.created_by;
        PERFORM FROM referral_policies WHERE tenant_id=NEW.tenant_id AND id=NEW.policy_id
          AND retired_at IS NULL FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Inactive policy'; END IF;
        SELECT coalesce(max(version),0)+1 INTO next_version FROM referral_policy_versions
          WHERE tenant_id=NEW.tenant_id AND policy_id=NEW.policy_id;
        IF NEW.version IS DISTINCT FROM next_version THEN RAISE EXCEPTION 'Stale policy version'; END IF;
      END IF;
      IF NOT EXISTS(SELECT FROM users WHERE id=actor AND tenant_id=NEW.tenant_id AND is_active
         AND anonymized_at IS NULL AND (role='Admin' OR (required IS NULL AND role='HR_Manager')) FOR SHARE)
      THEN RAISE EXCEPTION 'Policy or grant permission denied'; END IF;
      RETURN NEW;
    END""",
    "ref_attribution": """
    DECLARE level_name text; chosen uuid;
    BEGIN
      IF TG_OP='UPDATE' THEN
        IF TG_TABLE_NAME='referral_links' THEN
          IF OLD.revoked_at IS NOT NULL OR
             to_jsonb(NEW)-ARRAY['clicks','registrations','applications','revoked_at'] <>
             to_jsonb(OLD)-ARRAY['clicks','registrations','applications','revoked_at']
             OR NEW.clicks<OLD.clicks OR NEW.registrations<OLD.registrations OR NEW.applications<OLD.applications
          THEN RAISE EXCEPTION 'Immutable link'; END IF;
          IF NEW.revoked_at IS NOT NULL THEN NEW.revoked_at:=clock_timestamp(); END IF;
        ELSE
          IF to_jsonb(NEW)-'state' <> to_jsonb(OLD)-'state' OR OLD.state IN ('hired','rejected','void')
            OR NEW.state=OLD.state OR (NEW.state NOT IN ('rejected','void') AND
            array_position(ARRAY['attributed','applied','interview','offer','hired'],NEW.state::text) <=
            array_position(ARRAY['attributed','applied','interview','offer','hired'],OLD.state::text))
          THEN RAISE EXCEPTION 'Invalid referral change'; END IF;
        END IF;
        RETURN NEW;
      END IF;
      SELECT lower(btrim(required_seniority)) INTO level_name FROM jobs
        WHERE tenant_id=NEW.tenant_id AND id=NEW.job_id AND status='Active' FOR SHARE;
      IF NOT FOUND OR NOT EXISTS(SELECT FROM referral_grants g JOIN users u ON u.id=g.user_id
         AND u.tenant_id=g.tenant_id WHERE g.tenant_id=NEW.tenant_id AND g.user_id=NEW.employee_id
         AND g.capability='employee' AND g.revoked_at IS NULL AND u.is_active AND u.anonymized_at IS NULL
         AND u.role IN ('Employee','Interviewer','HR_Manager','Admin','Finance') FOR SHARE)
      THEN RAISE EXCEPTION 'Invalid job or employee'; END IF;
      NEW.created_at:=clock_timestamp();
      IF TG_TABLE_NAME='referrals' THEN
        IF NEW.state<>'attributed' THEN RAISE EXCEPTION 'Invalid initial state'; END IF;
        IF NEW.link_id IS NOT NULL AND NOT EXISTS(SELECT FROM referral_links WHERE tenant_id=NEW.tenant_id
           AND id=NEW.link_id AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>clock_timestamp()) FOR SHARE)
        THEN RAISE EXCEPTION 'Invalid link'; END IF;
        SELECT p.id INTO chosen FROM referral_policies p WHERE p.tenant_id=NEW.tenant_id
          AND p.retired_at IS NULL AND (p.job_id IS NULL OR p.job_id=NEW.job_id)
          AND (p.seniority IS NULL OR p.seniority=level_name)
          AND EXISTS(SELECT FROM referral_policy_versions v WHERE v.tenant_id=p.tenant_id AND v.policy_id=p.id)
          ORDER BY (p.job_id IS NOT NULL) DESC,(p.seniority IS NOT NULL) DESC LIMIT 1 FOR SHARE;
        IF NEW.version_id IS DISTINCT FROM (SELECT id FROM referral_policy_versions WHERE tenant_id=NEW.tenant_id
            AND policy_id=chosen ORDER BY version DESC LIMIT 1)
        THEN RAISE EXCEPTION 'Missing or stale policy snapshot'; END IF;
      END IF;
      RETURN NEW;
    END""",
    "ref_finance": """
    DECLARE days int; stamp timestamptz:=clock_timestamp();
    BEGIN
      IF TG_OP='INSERT' THEN
        SELECT h.changed_at,v.amount,v.currency,v.probation_days
        INTO NEW.hired_at,NEW.amount,NEW.currency,days FROM referrals r
        JOIN referral_policy_versions v ON v.tenant_id=r.tenant_id AND v.id=r.version_id
        JOIN applications a ON a.tenant_id=r.tenant_id AND a.id=r.application_id
        JOIN status_history h ON h.tenant_id=r.tenant_id AND h.application_id=a.id
        WHERE r.tenant_id=NEW.tenant_id AND r.id=NEW.referral_id AND r.state='hired'
          AND h.id=NEW.hire_event_id AND h.old_status='Accepted' AND h.new_status='Hired'
          AND h.changed_at<=stamp AND a.current_status='Hired' FOR SHARE;
        IF NOT FOUND OR NEW.state<>'pending' OR NEW.actor_id IS NOT NULL OR NEW.eligible_at IS NOT NULL
           OR NEW.approved_at IS NOT NULL OR NEW.verified_by IS NOT NULL OR NEW.approved_by IS NOT NULL
        THEN RAISE EXCEPTION 'Invalid hiring outcome'; END IF;
        NEW.created_at:=stamp;
        NEW.due_at:=NEW.hired_at + days * interval '24 hours';
        RETURN NEW;
      END IF;
      IF (NEW.id,NEW.tenant_id,NEW.employee_id,NEW.referral_id,NEW.hire_event_id,NEW.hired_at,
          NEW.due_at,NEW.created_at,NEW.amount,NEW.currency,NEW.verified_by,NEW.approved_by,NEW.eligible_at,NEW.approved_at)
         IS DISTINCT FROM
         (OLD.id,OLD.tenant_id,OLD.employee_id,OLD.referral_id,OLD.hire_event_id,OLD.hired_at,
          OLD.due_at,OLD.created_at,OLD.amount,OLD.currency,OLD.verified_by,OLD.approved_by,OLD.eligible_at,OLD.approved_at)
         OR NEW.actor_id IS NULL OR NEW.actor_id=OLD.employee_id OR NEW.operation_id=OLD.operation_id
      THEN RAISE EXCEPTION 'Immutable reward or invalid actor'; END IF;
      IF NEW.state='paid' AND OLD.state='approved' THEN
        IF NOT EXISTS(SELECT FROM referral_payments WHERE tenant_id=NEW.tenant_id AND reward_id=NEW.id
           AND recorded_by=NEW.actor_id AND operation_id=NEW.operation_id AND paid_at>=OLD.approved_at)
        THEN RAISE EXCEPTION 'Missing payment'; END IF;
        IF NOT EXISTS(SELECT FROM referral_grants g JOIN users u ON u.id=g.user_id AND u.tenant_id=g.tenant_id
           WHERE g.tenant_id=NEW.tenant_id AND g.user_id=NEW.actor_id AND g.capability='finance'
           AND g.revoked_at IS NULL AND u.is_active AND u.anonymized_at IS NULL
           AND u.role IN ('Admin','Finance','HR_Manager','Employee','Interviewer') FOR SHARE)
        THEN RAISE EXCEPTION 'Finance permission denied'; END IF;
      ELSE
        IF NOT EXISTS(SELECT FROM users WHERE id=NEW.actor_id AND tenant_id=NEW.tenant_id AND is_active
           AND anonymized_at IS NULL AND role IN ('Admin','HR_Manager') FOR SHARE)
        THEN RAISE EXCEPTION 'HR permission denied'; END IF;
        IF OLD.state='pending' AND NEW.state='eligible' AND stamp>=OLD.due_at THEN
          NEW.verified_by:=NEW.actor_id; NEW.eligible_at:=stamp;
        ELSIF OLD.state='eligible' AND NEW.state='approved' THEN
          NEW.approved_by:=NEW.actor_id; NEW.approved_at:=stamp;
        ELSIF OLD.state IN ('pending','eligible','approved') AND NEW.state='cancelled'
          AND nullif(btrim(NEW.reason),'') IS NOT NULL THEN NULL;
        ELSE RAISE EXCEPTION 'Invalid reward transition'; END IF;
      END IF;
      RETURN NEW;
    END""",
    "ref_stamp": """
    BEGIN
      IF TG_TABLE_NAME='referral_reward_history' AND pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'History must originate from a reward transition';
      END IF;
      NEW.created_at:=clock_timestamp();
      RETURN NEW;
    END""",
    "ref_paid": """
    BEGIN
      UPDATE referral_rewards SET state='paid',actor_id=NEW.recorded_by,operation_id=NEW.operation_id,reason=NULL
        WHERE id=NEW.reward_id AND tenant_id=NEW.tenant_id AND state='approved';
      IF NOT FOUND THEN RAISE EXCEPTION 'Reward not approved'; END IF;
      RETURN NEW;
    END""",
    "ref_log": """
    BEGIN
      IF TG_TABLE_NAME='referrals' THEN
        INSERT INTO referral_events(tenant_id,referral_id,kind,operation_id)
          VALUES(NEW.tenant_id,NEW.id,NEW.state,gen_random_uuid());
      ELSE
        INSERT INTO referral_reward_history(tenant_id,reward_id,operation_id,previous_state,state,actor_id,reason)
          VALUES(NEW.tenant_id,NEW.id,NEW.operation_id,OLD.state,NEW.state,NEW.actor_id,NEW.reason);
        INSERT INTO referral_events(tenant_id,referral_id,kind,operation_id,actor_id)
          VALUES(NEW.tenant_id,NEW.referral_id,NEW.state,NEW.operation_id,NEW.actor_id);
      END IF;
      RETURN NEW;
    END""",
}

ACTIVE = """app_current_scope()='tenant' AND tenant_id=app_current_tenant() AND EXISTS(
 SELECT FROM users u WHERE u.id=app_current_user_id() AND u.tenant_id=app_current_tenant()
 AND u.is_active AND u.anonymized_at IS NULL AND u.role IN ('Admin','HR_Manager','Employee','Finance','Interviewer'))"""
HR = "EXISTS(SELECT FROM users WHERE id=app_current_user_id() AND role IN ('Admin','HR_Manager'))"
EMP = """employee_id=app_current_user_id() AND EXISTS(SELECT FROM referral_grants
 WHERE user_id=app_current_user_id() AND capability='employee' AND revoked_at IS NULL)"""
FINANCE = """EXISTS(SELECT FROM referral_grants WHERE user_id=app_current_user_id()
 AND capability='finance' AND revoked_at IS NULL)"""


PRIVATE_TABLES = (
    "applications",
    "candidates",
    "resumes",
    "interviews",
    "status_history",
    "interview_questions",
    "interview_question_sets",
)


def upgrade():
    # Build outside the DDL transaction. A failed concurrent build can leave
    # an invalid index, so clean up that artifact before retrying.
    with op.get_context().autocommit_block():
        for table, name, columns in (
            ("applications", "uq_ref_app", "tenant_id,job_id,candidate_id,id"),
            ("status_history", "uq_ref_hire", "tenant_id,id"),
        ):
            if (
                not op.get_context().as_sql
                and op.get_bind()
                .exec_driver_sql(f"SELECT 1 FROM pg_index WHERE indexrelid=to_regclass('{name}') AND NOT indisvalid")
                .scalar()
            ):
                op.execute(f"DROP INDEX CONCURRENTLY {name}")
            op.execute(f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {table} ({columns})")
    op.execute("SET LOCAL lock_timeout='5s'")
    # Older tenant policies predate non-recruiting staff. Restrictive policies
    # are ANDed with existing grants and cannot open access to another role.
    for table in PRIVATE_TABLES:
        op.execute(
            f"""CREATE POLICY referral_staff_boundary ON {table} AS RESTRICTIVE TO ats_app
            USING (NOT EXISTS(SELECT FROM users WHERE id=app_current_user_id() AND role IN ('Employee','Finance')))"""
        )
    op.execute("ALTER TABLE applications ADD CONSTRAINT uq_ref_app UNIQUE USING INDEX uq_ref_app")
    op.execute("ALTER TABLE status_history ADD CONSTRAINT uq_ref_hire UNIQUE USING INDEX uq_ref_hire")
    for statement in DDL:
        op.execute(statement)
    # A tenant-scoped request cannot inspect the ledger. Only this narrow
    # trigger needs to check whether the historical record backs a reward.
    op.execute(
        """CREATE FUNCTION ref_protect_hire() RETURNS trigger LANGUAGE plpgsql
      SECURITY DEFINER SET search_path=pg_catalog AS $$
      BEGIN
        IF OLD IS DISTINCT FROM NEW AND EXISTS(
          SELECT FROM public.referral_rewards WHERE hire_event_id=OLD.id AND tenant_id=OLD.tenant_id)
        THEN RAISE EXCEPTION 'Referenced hiring event' USING ERRCODE='23514'; END IF;
        RETURN NEW;
      END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION ref_protect_hire() FROM PUBLIC,ats_app")
    op.execute(
        """CREATE TRIGGER ref_protect_hire BEFORE UPDATE ON status_history
                  FOR EACH ROW WHEN (OLD.new_status='Hired') EXECUTE FUNCTION ref_protect_hire()"""
    )
    for name, body in FUNCTIONS.items():
        op.execute(
            f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql "
            f"SET search_path=pg_catalog,public AS $$ {body} $$"
        )
        op.execute(f"REVOKE ALL ON FUNCTION {name}() FROM PUBLIC,ats_app")
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC,ats_app")
        if table != "referral_outbox":
            immutable = table in (
                "referral_policy_versions",
                "referral_events",
                "referral_reward_history",
                "referral_payments",
            )
            events = "UPDATE OR DELETE" if immutable else "DELETE"
            op.execute(f"CREATE TRIGGER immutable BEFORE {events} ON {table} FOR EACH ROW EXECUTE FUNCTION ref_check()")
        if table in ("referral_outbox", "referral_reward_history", "referral_events"):
            continue
        rule = HR
        columns = ""
        if table == "referral_grants":
            rule = (
                "user_id=app_current_user_id() OR EXISTS(SELECT FROM users "
                "WHERE id=app_current_user_id() AND role='Admin')"
            )
        elif table == "referral_links":
            rule = EMP
        elif table == "referral_rewards":
            rule = f"{HR} OR ({EMP}) OR {FINANCE}"
            columns = (
                "(id,tenant_id,employee_id,amount,currency,state,hired_at,due_at,eligible_at,approved_at,created_at)"
            )
        elif table == "referral_payments":
            rule = FINANCE
        op.execute(f"GRANT SELECT{columns} ON {table} TO ats_app")
        op.execute(f"CREATE POLICY referral_reader ON {table} FOR SELECT TO ats_app USING (({ACTIVE}) AND ({rule}))")
    for table, timing, name in (
        ("referral_grants", "BEFORE INSERT OR UPDATE", "ref_config"),
        ("referral_policies", "BEFORE INSERT OR UPDATE", "ref_config"),
        ("referral_policy_versions", "BEFORE INSERT", "ref_config"),
        ("referral_links", "BEFORE INSERT OR UPDATE", "ref_attribution"),
        ("referrals", "BEFORE INSERT OR UPDATE", "ref_attribution"),
        ("referrals", "AFTER INSERT OR UPDATE", "ref_log"),
        ("referral_rewards", "BEFORE INSERT OR UPDATE", "ref_finance"),
        ("referral_rewards", "AFTER INSERT OR UPDATE", "ref_log"),
        ("referral_reward_history", "BEFORE INSERT", "ref_stamp"),
        ("referral_payments", "BEFORE INSERT", "ref_stamp"),
        ("referral_payments", "AFTER INSERT", "ref_paid"),
    ):
        op.execute(f"CREATE TRIGGER {name} {timing} ON {table} FOR EACH ROW EXECUTE FUNCTION {name}()")


def downgrade():
    for table in TABLES:
        op.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
        op.execute(
            f"DO $$ BEGIN IF EXISTS(SELECT FROM {table}) THEN RAISE EXCEPTION 'Referral data present'; END IF; END $$"
        )
    op.execute("DROP TRIGGER ref_protect_hire ON status_history")
    op.execute("DROP FUNCTION ref_protect_hire()")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
    for name in FUNCTIONS:
        op.execute(f"DROP FUNCTION {name}()")
    op.execute("ALTER TABLE status_history DROP CONSTRAINT uq_ref_hire")
    op.execute("ALTER TABLE applications DROP CONSTRAINT uq_ref_app")
    for table in PRIVATE_TABLES:
        op.execute(f"DROP POLICY referral_staff_boundary ON {table}")

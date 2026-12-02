-- =============================================================================
-- CiteHire / TalentBridge — G3 Database Design v2.1 (PostgreSQL 16 Baseline)
-- Reference: G3_Database_Design_Diagrams.docx (§§2–6)
-- 4 schemas (identity, recruitment, rag, ops) | 17 normalized tables
-- Primary keys: UUID via gen_random_uuid() (PostgreSQL 13+ built-in)
-- Timestamps: UTC-aware timestamptz
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 0. Logical Schemas (§2)
-- -----------------------------------------------------------------------------
CREATE SCHEMA IF NOT EXISTS identity;
CREATE SCHEMA IF NOT EXISTS recruitment;
CREATE SCHEMA IF NOT EXISTS rag;
CREATE SCHEMA IF NOT EXISTS ops;

-- =============================================================================
-- 1. SCHEMA: identity (§§3.1–3.3)
-- =============================================================================

-- 3.1. identity.users
CREATE TABLE identity.users (
    id              uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    email           text        NOT NULL UNIQUE,
    password_hash   text        NOT NULL,
    account_type    text        NOT NULL CHECK (account_type IN ('candidate', 'recruiter', 'admin')),
    full_name       text        NOT NULL,
    auth_provider   text        NOT NULL DEFAULT 'local' CHECK (auth_provider IN ('local', 'google')),
    google_sub      text,
    avatar_url      text,
    phone           text,
    profile_summary text,
    status          text        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- 3.2. identity.organizations
CREATE TABLE identity.organizations (
    id          uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text        NOT NULL,
    status      text        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- 3.3. identity.memberships
CREATE TABLE identity.memberships (
    org_id      uuid        NOT NULL REFERENCES identity.organizations(id),
    user_id     uuid        NOT NULL REFERENCES identity.users(id),
    role        text        NOT NULL CHECK (role IN ('recruiter', 'org_admin')),
    status      text        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, user_id)
);

-- =============================================================================
-- 2. SCHEMA: recruitment (§§3.4–3.10)
-- =============================================================================

-- 3.4. recruitment.jobs
CREATE TABLE recruitment.jobs (
    id                   uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id               uuid        NOT NULL REFERENCES identity.organizations(id),
    created_by           uuid        NOT NULL,
    title                text        NOT NULL,
    status               text        NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'open', 'closed')),
    active_jd_version_id uuid,
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, org_id),
    FOREIGN KEY (org_id, created_by) REFERENCES identity.memberships(org_id, user_id)
);

-- 3.5. recruitment.jd_versions
CREATE TABLE recruitment.jd_versions (
    id          uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id      uuid        NOT NULL REFERENCES recruitment.jobs(id),
    version_no  integer     NOT NULL CHECK (version_no > 0),
    description text        NOT NULL,
    created_by  uuid        NOT NULL REFERENCES identity.users(id),
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (job_id, version_no),
    UNIQUE (id, job_id)
);

-- Additional FK on recruitment.jobs after creating jd_versions (§3.4)
ALTER TABLE recruitment.jobs
    ADD CONSTRAINT fk_jobs_active_jd_version
    FOREIGN KEY (active_jd_version_id, id)
    REFERENCES recruitment.jd_versions(id, job_id);

-- 3.6. recruitment.jd_criteria
CREATE TABLE recruitment.jd_criteria (
    id            uuid    PRIMARY KEY DEFAULT gen_random_uuid(),
    jd_version_id uuid    NOT NULL REFERENCES recruitment.jd_versions(id),
    kind          text    NOT NULL,
    requirement   text    NOT NULL,
    required      boolean NOT NULL DEFAULT false,
    ordinal       integer NOT NULL CHECK (ordinal > 0),
    UNIQUE (jd_version_id, ordinal),
    UNIQUE (id, jd_version_id)
);

-- 3.7. recruitment.cvs
CREATE TABLE recruitment.cvs (
    id           uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    candidate_id uuid        NOT NULL REFERENCES identity.users(id),
    title        text        NOT NULL,
    status       text        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted')),
    created_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, candidate_id)
);

-- 3.8. recruitment.cv_versions
CREATE TABLE recruitment.cv_versions (
    id                uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    cv_id             uuid        NOT NULL,
    candidate_id      uuid        NOT NULL,
    version_no        integer     NOT NULL CHECK (version_no > 0),
    object_key        text        NOT NULL UNIQUE,
    sha256            text        NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    mime_type         text        NOT NULL CHECK (mime_type IN (
        'application/pdf',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    )),
    size_bytes        bigint      NOT NULL CHECK (size_bytes > 0),
    extraction_status text        NOT NULL DEFAULT 'pending' CHECK (extraction_status IN ('pending', 'ready', 'failed', 'deleted')),
    created_at        timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (cv_id, candidate_id) REFERENCES recruitment.cvs(id, candidate_id),
    UNIQUE (cv_id, version_no),
    UNIQUE (id, candidate_id)
);

-- 3.9. recruitment.applications
CREATE TABLE recruitment.applications (
    id            uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id        uuid        NOT NULL,
    job_id        uuid        NOT NULL,
    jd_version_id uuid        NOT NULL,
    candidate_id  uuid        NOT NULL REFERENCES identity.users(id),
    cv_version_id uuid        NOT NULL,
    status        text        NOT NULL DEFAULT 'submitted' CHECK (status IN (
        'submitted', 'in_review', 'shortlisted', 'rejected', 'hired', 'withdrawn'
    )),
    access_epoch  integer     NOT NULL DEFAULT 1 CHECK (access_epoch > 0),
    revoked_at    timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (job_id, org_id) REFERENCES recruitment.jobs(id, org_id),
    FOREIGN KEY (jd_version_id, job_id) REFERENCES recruitment.jd_versions(id, job_id),
    FOREIGN KEY (cv_version_id, candidate_id) REFERENCES recruitment.cv_versions(id, candidate_id),
    UNIQUE (id, jd_version_id),
    UNIQUE (id, cv_version_id)
);

-- 3.10. recruitment.application_history
CREATE TABLE recruitment.application_history (
    id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    application_id uuid        NOT NULL REFERENCES recruitment.applications(id),
    actor_id       uuid        NOT NULL REFERENCES identity.users(id),
    status         text        NOT NULL CHECK (status IN (
        'submitted', 'in_review', 'shortlisted', 'rejected', 'hired', 'withdrawn'
    )),
    note           text,
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- 3.10b. recruitment.notifications
CREATE TABLE recruitment.notifications (
    id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    recipient_id   uuid        NOT NULL REFERENCES identity.users(id),
    sender_id      uuid        REFERENCES identity.users(id),
    org_id         uuid        REFERENCES identity.organizations(id),
    application_id uuid        REFERENCES recruitment.applications(id),
    job_id         uuid        REFERENCES recruitment.jobs(id),
    kind           text        NOT NULL DEFAULT 'status_update' CHECK (kind IN (
        'status_update', 'hr_message', 'interview_invite'
    )),
    title          text        NOT NULL,
    message        text        NOT NULL DEFAULT '',
    status         text,
    is_read        boolean     NOT NULL DEFAULT false,
    read_at        timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- =============================================================================
-- 3. SCHEMA: rag (§§3.11–3.14)
-- =============================================================================

-- 3.11. rag.evidence_chunks
CREATE TABLE rag.evidence_chunks (
    id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    application_id uuid        NOT NULL REFERENCES recruitment.applications(id),
    doc_kind       text        NOT NULL CHECK (doc_kind IN ('CV', 'JD')),
    cv_version_id  uuid,
    jd_version_id  uuid,
    ordinal        integer     NOT NULL CHECK (ordinal > 0),
    page_no        integer     CHECK (page_no > 0),
    paragraph_no   integer     CHECK (paragraph_no > 0),
    content_hash   text        NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    CHECK (
        (doc_kind = 'CV' AND cv_version_id IS NOT NULL AND jd_version_id IS NULL)
        OR
        (doc_kind = 'JD' AND jd_version_id IS NOT NULL AND cv_version_id IS NULL)
    ),
    CHECK (page_no IS NOT NULL OR paragraph_no IS NOT NULL),
    FOREIGN KEY (application_id, cv_version_id) REFERENCES recruitment.applications(id, cv_version_id),
    FOREIGN KEY (application_id, jd_version_id) REFERENCES recruitment.applications(id, jd_version_id),
    UNIQUE (id, application_id)
);

-- 3.12. rag.analysis_reports
CREATE TABLE rag.analysis_reports (
    id                uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    application_id    uuid        NOT NULL REFERENCES recruitment.applications(id),
    requested_by      uuid        NOT NULL REFERENCES identity.users(id),
    access_epoch      integer     NOT NULL CHECK (access_epoch > 0),
    report_type       text        NOT NULL CHECK (report_type IN ('match', 'qa')),
    status            text        NOT NULL CHECK (status IN ('validated', 'insufficient_evidence', 'refused')),
    model_version     text        NOT NULL,
    prompt_version    text        NOT NULL,
    embedding_version text        NOT NULL,
    summary           text,
    question_hash     text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, application_id)
);

-- 3.13. rag.criterion_results
CREATE TABLE rag.criterion_results (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    report_id      uuid NOT NULL,
    application_id uuid NOT NULL,
    jd_version_id  uuid NOT NULL,
    criterion_id   uuid NOT NULL,
    result_status  text NOT NULL CHECK (result_status IN ('match', 'unclear', 'insufficient_evidence')),
    explanation    text NOT NULL,
    FOREIGN KEY (report_id, application_id) REFERENCES rag.analysis_reports(id, application_id),
    FOREIGN KEY (application_id, jd_version_id) REFERENCES recruitment.applications(id, jd_version_id),
    FOREIGN KEY (criterion_id, jd_version_id) REFERENCES recruitment.jd_criteria(id, jd_version_id),
    UNIQUE (report_id, criterion_id),
    UNIQUE (id, report_id, application_id)
);

-- 3.14. rag.citations
CREATE TABLE rag.citations (
    id             uuid    PRIMARY KEY DEFAULT gen_random_uuid(),
    report_id      uuid    NOT NULL,
    application_id uuid    NOT NULL,
    result_id      uuid,
    chunk_id       uuid    NOT NULL,
    snippet        text    NOT NULL,
    start_offset   integer CHECK (start_offset >= 0),
    end_offset     integer CHECK (end_offset >= 0),
    FOREIGN KEY (report_id, application_id) REFERENCES rag.analysis_reports(id, application_id),
    FOREIGN KEY (result_id, report_id, application_id) REFERENCES rag.criterion_results(id, report_id, application_id),
    FOREIGN KEY (chunk_id, application_id) REFERENCES rag.evidence_chunks(id, application_id),
    CHECK (
        (start_offset IS NULL AND end_offset IS NULL)
        OR
        (start_offset IS NOT NULL AND end_offset IS NOT NULL AND end_offset > start_offset)
    )
);

-- =============================================================================
-- 4. SCHEMA: ops (§§3.15–3.17)
-- =============================================================================

-- 3.15. ops.processing_jobs
CREATE TABLE ops.processing_jobs (
    id              uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    cv_version_id   uuid        NOT NULL REFERENCES recruitment.cv_versions(id),
    application_id  uuid,
    kind            text        NOT NULL CHECK (kind IN ('extract', 'index', 'purge_scope', 'purge_file')),
    status          text        NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    access_epoch    integer     CHECK (access_epoch > 0),
    attempts        integer     NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    idempotency_key text        NOT NULL UNIQUE,
    lease_until     timestamptz,
    lease_token     uuid,
    last_error_code text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,
    FOREIGN KEY (application_id, cv_version_id) REFERENCES recruitment.applications(id, cv_version_id),
    CHECK (
        (kind IN ('index', 'purge_scope') AND application_id IS NOT NULL AND access_epoch IS NOT NULL)
        OR
        (kind IN ('extract', 'purge_file') AND application_id IS NULL AND access_epoch IS NULL)
    )
);

-- 3.16. ops.outbox_events
CREATE TABLE ops.outbox_events (
    id              uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id          uuid        NOT NULL REFERENCES ops.processing_jobs(id),
    event_type      text        NOT NULL,
    payload         jsonb       NOT NULL,
    published_at    timestamptz,
    attempts        integer     NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- 3.17. ops.audit_events
CREATE TABLE ops.audit_events (
    id           uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    actor_id     uuid        REFERENCES identity.users(id),
    org_id       uuid        REFERENCES identity.organizations(id),
    action       text        NOT NULL,
    outcome      text        NOT NULL CHECK (outcome IN ('allowed', 'denied', 'success', 'failure')),
    resource_ref uuid,
    request_id   text        NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- =============================================================================
-- 5. Indexes (§4)
-- =============================================================================

-- Tenant membership and job listing
CREATE UNIQUE INDEX uq_identity_users_google_sub
    ON identity.users (google_sub)
    WHERE google_sub IS NOT NULL;

CREATE INDEX idx_memberships_user_status
    ON identity.memberships (user_id, status);

CREATE INDEX idx_jobs_org_status
    ON recruitment.jobs (org_id, status);

-- Authorized lists and purge reference checks
CREATE UNIQUE INDEX uq_applications_active_job_candidate
    ON recruitment.applications (job_id, candidate_id)
    WHERE revoked_at IS NULL AND status <> 'withdrawn';

CREATE INDEX idx_applications_org_status
    ON recruitment.applications (org_id, status);

CREATE INDEX idx_applications_candidate
    ON recruitment.applications (candidate_id);

CREATE INDEX idx_applications_cv_version
    ON recruitment.applications (cv_version_id);

CREATE INDEX idx_application_history_app_created
    ON recruitment.application_history (application_id, created_at);

CREATE INDEX idx_notifications_recipient_read_created
    ON recruitment.notifications (recipient_id, is_read, created_at DESC);

CREATE INDEX idx_notifications_application
    ON recruitment.notifications (application_id);

-- Report history and evidence lookup
CREATE INDEX idx_analysis_reports_app_created
    ON rag.analysis_reports (application_id, created_at DESC);

CREATE INDEX idx_citations_chunk
    ON rag.citations (chunk_id);

CREATE INDEX idx_citations_report
    ON rag.citations (report_id);

-- Prevent duplicate chunks on replay (unique partial indexes per doc_kind)
CREATE UNIQUE INDEX uq_evidence_chunks_cv
    ON rag.evidence_chunks (application_id, cv_version_id, ordinal)
    WHERE doc_kind = 'CV';

CREATE UNIQUE INDEX uq_evidence_chunks_jd
    ON rag.evidence_chunks (application_id, jd_version_id, ordinal)
    WHERE doc_kind = 'JD';

-- Background jobs and pending outbox publication
CREATE INDEX idx_processing_jobs_status_created
    ON ops.processing_jobs (status, created_at);

CREATE INDEX idx_processing_jobs_cv_version
    ON ops.processing_jobs (cv_version_id);

CREATE INDEX idx_outbox_events_pending
    ON ops.outbox_events (next_attempt_at)
    WHERE published_at IS NULL;

-- Audit investigation with tenant and trace IDs
CREATE INDEX idx_audit_events_org_created
    ON ops.audit_events (org_id, created_at DESC);

CREATE INDEX idx_audit_events_request_id
    ON ops.audit_events (request_id);

-- =============================================================================
-- 6. Non-Owner DB Role & Row-Level Security (RLS) Templates (§6)
-- =============================================================================
-- Defense-in-depth second line of defense alongside mandatory Backend API checks.
-- Before production deployment, set per-transaction session variables via SET LOCAL:
--   SET LOCAL app.current_user_id = '<user-uuid>';
--   SET LOCAL app.current_org_id  = '<org-uuid>';
--   SET LOCAL app.current_role    = 'recruiter' | 'candidate' | 'admin';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'citehire_app') THEN
        CREATE ROLE citehire_app
            NOLOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            INHERIT
            NOBYPASSRLS;
    END IF;
END
$$;

-- Least-privilege schema & table grants (audit_events is append-only: SELECT + INSERT only)
GRANT USAGE ON SCHEMA identity, recruitment, rag, ops TO citehire_app;

GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA identity TO citehire_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA recruitment TO citehire_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA rag TO citehire_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.processing_jobs, ops.outbox_events TO citehire_app;
GRANT SELECT, INSERT ON ops.audit_events TO citehire_app;

-- Enable & force RLS on tenant- and scope-sensitive tables
ALTER TABLE recruitment.jobs                ENABLE ROW LEVEL SECURITY;
ALTER TABLE recruitment.jobs                FORCE ROW LEVEL SECURITY;

ALTER TABLE recruitment.applications        ENABLE ROW LEVEL SECURITY;
ALTER TABLE recruitment.applications        FORCE ROW LEVEL SECURITY;

ALTER TABLE recruitment.application_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE recruitment.application_history FORCE ROW LEVEL SECURITY;

ALTER TABLE rag.evidence_chunks             ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.evidence_chunks             FORCE ROW LEVEL SECURITY;

ALTER TABLE rag.analysis_reports            ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.analysis_reports            FORCE ROW LEVEL SECURITY;

ALTER TABLE rag.criterion_results           ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.criterion_results           FORCE ROW LEVEL SECURITY;

ALTER TABLE rag.citations                   ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.citations                   FORCE ROW LEVEL SECURITY;

ALTER TABLE ops.audit_events                ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.audit_events                FORCE ROW LEVEL SECURITY;

-- Policy templates: tenant isolation, candidate self-access, explicit admin scope
CREATE POLICY jobs_tenant_isolation ON recruitment.jobs
    FOR ALL
    TO citehire_app
    USING (
        current_setting('app.current_role', true) = 'admin'
        OR status = 'open'
        OR org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
    )
    WITH CHECK (
        current_setting('app.current_role', true) = 'admin'
        OR org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
    );

CREATE POLICY applications_tenant_and_candidate_isolation ON recruitment.applications
    FOR ALL
    TO citehire_app
    USING (
        current_setting('app.current_role', true) = 'admin'
        OR candidate_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
        OR (
            org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
            AND revoked_at IS NULL
        )
    )
    WITH CHECK (
        current_setting('app.current_role', true) = 'admin'
        OR candidate_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
        OR org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
    );

CREATE POLICY application_history_scope_isolation ON recruitment.application_history
    FOR ALL
    TO citehire_app
    USING (
        current_setting('app.current_role', true) = 'admin'
        OR EXISTS (
            SELECT 1
            FROM recruitment.applications a
            WHERE a.id = application_history.application_id
              AND (
                  a.candidate_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid
                  OR (
                      a.org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
                      AND a.revoked_at IS NULL
                  )
              )
        )
    );

CREATE POLICY evidence_chunks_scope_isolation ON rag.evidence_chunks
    FOR ALL
    TO citehire_app
    USING (
        current_setting('app.current_role', true) = 'admin'
        OR EXISTS (
            SELECT 1
            FROM recruitment.applications a
            WHERE a.id = evidence_chunks.application_id
              AND a.org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
              AND a.revoked_at IS NULL
        )
    );

CREATE POLICY analysis_reports_scope_isolation ON rag.analysis_reports
    FOR ALL
    TO citehire_app
    USING (
        current_setting('app.current_role', true) = 'admin'
        OR EXISTS (
            SELECT 1
            FROM recruitment.applications a
            WHERE a.id = analysis_reports.application_id
              AND a.org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
              AND a.revoked_at IS NULL
        )
    );

CREATE POLICY criterion_results_scope_isolation ON rag.criterion_results
    FOR ALL
    TO citehire_app
    USING (
        current_setting('app.current_role', true) = 'admin'
        OR EXISTS (
            SELECT 1
            FROM recruitment.applications a
            WHERE a.id = criterion_results.application_id
              AND a.org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
              AND a.revoked_at IS NULL
        )
    );

CREATE POLICY citations_scope_isolation ON rag.citations
    FOR ALL
    TO citehire_app
    USING (
        current_setting('app.current_role', true) = 'admin'
        OR EXISTS (
            SELECT 1
            FROM recruitment.applications a
            WHERE a.id = citations.application_id
              AND a.org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
              AND a.revoked_at IS NULL
        )
    );

CREATE POLICY audit_events_tenant_isolation ON ops.audit_events
    FOR SELECT
    TO citehire_app
    USING (
        current_setting('app.current_role', true) = 'admin'
        OR org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
    );

CREATE POLICY audit_events_append_only_insert ON ops.audit_events
    FOR INSERT
    TO citehire_app
    WITH CHECK (true);

COMMIT;

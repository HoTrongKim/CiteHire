"""SQLAlchemy ORM models matching G3 Database Design v2.1 (PostgreSQL 16 + SQLite compatible)."""
from __future__ import annotations

import os
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    inspect,
    or_,
    select,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, synonym

def _normalize_database_url(raw_url: str) -> str:
    if raw_url.startswith("postgres://"):
        return "postgresql+psycopg://" + raw_url[len("postgres://") :]
    if raw_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw_url[len("postgresql://") :]
    return raw_url


engine = create_engine(_normalize_database_url(os.environ["DATABASE_URL"]), pool_pre_ping=True)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# =============================================================================
# 1. Identity models (users, organizations, memberships)
# =============================================================================


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index(
            "uq_users_google_sub",
            "google_sub",
            unique=True,
            sqlite_where=text("google_sub IS NOT NULL"),
            postgresql_where=text("google_sub IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    full_name = synonym("name")
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))
    account_type = synonym("role")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(20), default="active")
    auth_provider: Mapped[str] = mapped_column(String(20), default="local")
    google_sub: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True, default=None)
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True, default=None)
    profile_summary: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        Index("ix_memberships_user_status", "user_id", "status"),
    )

    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(30), default="recruiter")
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


# =============================================================================
# 2. Recruitment models (jobs, jd_versions/revisions, jd_criteria, cvs, cv_versions,
#    applications, application_history/reviews)
# =============================================================================


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_org_status", "org_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"), nullable=True, default=None, index=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_by = synonym("owner_id")
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")  # draft | open | closed
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    active_jd_version_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class JobScope(Base):
    """Backward-compatible job-to-organization bridge table (superseded by Job.org_id)."""

    __tablename__ = "job_organizations"

    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))


class Revision(Base):
    __tablename__ = "job_revisions"
    __table_args__ = (
        Index("ix_job_revisions_job_version", "job_id", "version_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    version_no: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


JDVersion = Revision


class JDCriterion(Base):
    __tablename__ = "jd_criteria"

    id: Mapped[int] = mapped_column(primary_key=True)
    revision_id: Mapped[int] = mapped_column(ForeignKey("job_revisions.id"), index=True)
    jd_version_id = synonym("revision_id")
    kind: Mapped[str] = mapped_column(String(30), default="skill")
    requirement: Mapped[str] = mapped_column(Text)
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    ordinal: Mapped[int] = mapped_column(Integer, default=1)


class CV(Base):
    __tablename__ = "cvs"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    candidate_id = synonym("owner_id")
    filename: Mapped[str] = mapped_column(String(255))
    title = synonym("filename")
    path: Mapped[str] = mapped_column(String(255))
    text: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | deleted
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    mime_type: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class CVVersion(Base):
    __tablename__ = "cv_versions"
    __table_args__ = (
        UniqueConstraint("cv_id", "version_no", name="uq_cv_versions_cv_version_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    cv_id: Mapped[int] = mapped_column(ForeignKey("cvs.id"), index=True)
    candidate_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    version_no: Mapped[int] = mapped_column(Integer, default=1)
    object_key: Mapped[str] = mapped_column(String(512), unique=True)
    sha256: Mapped[str] = mapped_column(String(64))
    mime_type: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(Integer)
    extraction_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | ready | failed | deleted
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (
        Index(
            "uq_applications_active_job_candidate",
            "job_id",
            "candidate_id",
            unique=True,
            sqlite_where=text("revoked_at IS NULL AND status != 'withdrawn'"),
            postgresql_where=text("revoked_at IS NULL AND status != 'withdrawn'"),
        ),
        Index("ix_applications_org_status", "org_id", "status"),
        Index("ix_applications_cv_version", "cv_version_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"), nullable=True, default=None, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    cv_id: Mapped[int] = mapped_column(ForeignKey("cvs.id"), index=True)
    cv_version_id: Mapped[int | None] = mapped_column(ForeignKey("cv_versions.id"), nullable=True, default=None)
    candidate_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(30), default="submitted")
    jd_revision_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    jd_version_id = synonym("jd_revision_id")
    access_epoch: Mapped[int] = mapped_column(Integer, default=1)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ReviewEvent(Base):
    __tablename__ = "application_reviews"
    __table_args__ = (
        Index("ix_application_reviews_app_created", "application_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(30))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


ApplicationHistory = ReviewEvent


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_recipient_read_created", "recipient_id", "is_read", "created_at"),
        Index("ix_notifications_application_id", "application_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    sender_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, default=None)
    org_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"), nullable=True, default=None)
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"), nullable=True, default=None)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), nullable=True, default=None)
    kind: Mapped[str] = mapped_column(String(40), default="status_update")
    title: Mapped[str] = mapped_column(String(255))
    message: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str | None] = mapped_column(String(30), nullable=True, default=None)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


# =============================================================================
# 3. RAG provenance models (evidence_chunks, analysis_reports/reports,
#    criterion_results, citations)
# =============================================================================


class EvidenceChunkRecord(Base):
    __tablename__ = "evidence_chunks"
    __table_args__ = (
        Index(
            "uq_evidence_chunks_cv",
            "application_id",
            "cv_version_id",
            "ordinal",
            unique=True,
            sqlite_where=text("doc_kind = 'CV'"),
            postgresql_where=text("doc_kind = 'CV'"),
        ),
        Index(
            "uq_evidence_chunks_jd",
            "application_id",
            "jd_version_id",
            "ordinal",
            unique=True,
            sqlite_where=text("doc_kind = 'JD'"),
            postgresql_where=text("doc_kind = 'JD'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    doc_kind: Mapped[str] = mapped_column(String(10))  # CV | JD
    cv_version_id: Mapped[int | None] = mapped_column(ForeignKey("cv_versions.id"), nullable=True, default=None, index=True)
    jd_version_id: Mapped[int | None] = mapped_column(ForeignKey("job_revisions.id"), nullable=True, default=None, index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    page_no: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    paragraph_no: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


from processing import tables

ProcessingJob, AnalysisReport = tables(Base)
Task = ProcessingJob
Report = AnalysisReport


class CriterionResultRecord(Base):
    __tablename__ = "criterion_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("reports.id"), index=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    jd_version_id: Mapped[int | None] = mapped_column(ForeignKey("job_revisions.id"), nullable=True, default=None)
    criterion_id: Mapped[int | None] = mapped_column(ForeignKey("jd_criteria.id"), nullable=True, default=None)
    criterion_text: Mapped[str] = mapped_column(Text, default="")
    result_status: Mapped[str] = mapped_column(String(30))  # match | unclear | insufficient_evidence
    explanation: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class CitationRecord(Base):
    __tablename__ = "citations"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("reports.id"), index=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    result_id: Mapped[int | None] = mapped_column(ForeignKey("criterion_results.id"), nullable=True, default=None, index=True)
    chunk_id: Mapped[str] = mapped_column(String(64), index=True)
    snippet: Mapped[str] = mapped_column(Text)
    location: Mapped[str] = mapped_column(String(120), default="")
    start_offset: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    end_offset: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


# =============================================================================
# 4. Ops models (processing_jobs/tasks, outbox_events, audit_events, worker_heartbeats)
# =============================================================================


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        Index(
            "ix_outbox_events_pending",
            "next_attempt_at",
            sqlite_where=text("published_at IS NULL"),
            postgresql_where=text("published_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("processing_tasks.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Audit(Base):
    __tablename__ = "audit"
    __table_args__ = (
        Index("ix_audit_org_created", "org_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    org_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    action: Mapped[str] = mapped_column(String(255))
    outcome: Mapped[str] = mapped_column(String(20), default="allowed")
    resource_ref: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


AuditEvent = Audit


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    status: Mapped[str] = mapped_column(String(30), default="running")
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


# =============================================================================
# 5. Tenant authorization helpers
# =============================================================================


def get_active_org_ids(db, user_id: int) -> list[int]:
    """Return all active organization IDs for a user (multi-org membership support)."""
    return list(
        db.scalars(
            select(Membership.org_id).where(
                Membership.user_id == user_id,
                Membership.status == "active",
            )
        )
    )


def get_primary_membership(db, user_id: int) -> Membership | None:
    """Return the oldest active membership for a user, or None if none are active."""
    return db.scalar(
        select(Membership)
        .where(Membership.user_id == user_id, Membership.status == "active")
        .order_by(Membership.created_at.asc(), Membership.org_id.asc())
        .limit(1)
    )


def allowed_jobs(db, user):
    """SQLAlchemy filter expression matching jobs accessible to `user` across active org memberships."""
    org_ids = get_active_org_ids(db, user.id)
    if org_ids:
        return or_(
            Job.org_id.in_(org_ids),
            Job.id.in_(select(JobScope.job_id).where(JobScope.org_id.in_(org_ids))),
        )
    has_any_membership = db.scalar(select(Membership.org_id).where(Membership.user_id == user.id).limit(1))
    if has_any_membership is not None:
        # All memberships for this recruiter were revoked: deny access to all org jobs
        return Job.id == -1
    return (Job.owner_id == user.id) & Job.org_id.is_(None) & ~Job.id.in_(select(JobScope.job_id))


# Create all tables on startup (idempotent for fresh DBs)
Base.metadata.create_all(engine)


# =============================================================================
# 6. Idempotent legacy migration & backfill
# =============================================================================


def _ensure_column(conn, table_name: str, col_name: str, sql_def: str) -> None:
    insp = inspect(conn)
    if not insp.has_table(table_name):
        return
    existing = {c["name"] for c in insp.get_columns(table_name)}
    if col_name not in existing:
        conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {sql_def}"))


def _qi(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _migrate_applications_unique_constraint(target_engine) -> None:
    """Replace unconditional UNIQUE(job_id, candidate_id) with an active-only partial unique index."""
    insp = inspect(target_engine)
    if not insp.has_table("applications"):
        return

    partial_index_sql = (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_applications_active_job_candidate "
        "ON applications (job_id, candidate_id) "
        "WHERE revoked_at IS NULL AND status != 'withdrawn'"
    )
    dialect = target_engine.dialect.name

    if dialect == "postgresql":
        with target_engine.begin() as conn:
            pg_insp = inspect(conn)
            for uc in pg_insp.get_unique_constraints("applications"):
                if set(uc.get("column_names") or []) == {"job_id", "candidate_id"} and uc.get("name"):
                    conn.execute(text(f"ALTER TABLE applications DROP CONSTRAINT IF EXISTS {_qi(uc['name'])}"))
            for idx in pg_insp.get_indexes("applications"):
                if not idx.get("unique") or set(idx.get("column_names") or []) != {"job_id", "candidate_id"}:
                    continue
                idx_name = idx.get("name") or ""
                if not idx_name or idx_name == "uq_applications_active_job_candidate":
                    continue
                dopts = idx.get("dialect_options") or {}
                if dopts.get("postgresql_where") is not None or dopts.get("where") is not None:
                    continue
                conn.execute(text(f"DROP INDEX IF EXISTS {_qi(idx_name)}"))
            conn.execute(text(partial_index_sql))
        return

    if dialect == "sqlite":
        with target_engine.begin() as conn:
            sq_insp = inspect(conn)
            for idx in sq_insp.get_indexes("applications"):
                if not idx.get("unique") or set(idx.get("column_names") or []) != {"job_id", "candidate_id"}:
                    continue
                idx_name = idx.get("name") or ""
                if (
                    not idx_name
                    or idx_name == "uq_applications_active_job_candidate"
                    or idx_name.startswith("sqlite_autoindex_")
                ):
                    continue
                dopts = idx.get("dialect_options") or {}
                if dopts.get("sqlite_where") is not None or dopts.get("where") is not None:
                    continue
                conn.execute(text(f"DROP INDEX IF EXISTS {_qi(idx_name)}"))

        needs_rebuild = any(
            set(uc.get("column_names") or []) == {"job_id", "candidate_id"}
            for uc in inspect(target_engine).get_unique_constraints("applications")
        )
        if needs_rebuild:
            with target_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                existing_cols = {c["name"] for c in inspect(conn).get_columns("applications")}
                conn.execute(text("PRAGMA foreign_keys = OFF"))
                try:
                    conn.execute(text("BEGIN IMMEDIATE"))
                    try:
                        conn.execute(text("DROP TABLE IF EXISTS _applications_migrated"))
                        tmp_meta = MetaData()
                        server_defaults = {
                            "status": text("'submitted'"),
                            "access_epoch": text("1"),
                            "created_at": text("CURRENT_TIMESTAMP"),
                            "updated_at": text("CURRENT_TIMESTAMP"),
                        }
                        cloned_cols = [
                            Column(
                                col.name,
                                col.type,
                                primary_key=col.primary_key,
                                nullable=col.nullable,
                                server_default=server_defaults.get(col.name, col.server_default),
                                autoincrement=col.autoincrement,
                            )
                            for col in Application.__table__.columns
                        ]
                        tmp_table = Table("_applications_migrated", tmp_meta, *cloned_cols)
                        tmp_table.create(conn)

                        common_cols = [c.name for c in Application.__table__.columns if c.name in existing_cols]
                        cols_sql = ", ".join(_qi(c) for c in common_cols)
                        select_fallbacks = {
                            "status": "COALESCE(\"status\", 'submitted')",
                            "access_epoch": 'COALESCE("access_epoch", 1)',
                            "created_at": 'COALESCE("created_at", CURRENT_TIMESTAMP)',
                            "updated_at": 'COALESCE("updated_at", CURRENT_TIMESTAMP)',
                        }
                        select_sql = ", ".join(select_fallbacks.get(c, _qi(c)) for c in common_cols)
                        conn.execute(
                            text(f"INSERT INTO _applications_migrated ({cols_sql}) SELECT {select_sql} FROM applications")
                        )
                        conn.execute(text("DROP TABLE applications"))
                        conn.execute(text("ALTER TABLE _applications_migrated RENAME TO applications"))
                        for idx_stmt in (
                            "CREATE INDEX IF NOT EXISTS ix_applications_org_id ON applications (org_id)",
                            "CREATE INDEX IF NOT EXISTS ix_applications_job_id ON applications (job_id)",
                            "CREATE INDEX IF NOT EXISTS ix_applications_cv_id ON applications (cv_id)",
                            "CREATE INDEX IF NOT EXISTS ix_applications_candidate_id ON applications (candidate_id)",
                            "CREATE INDEX IF NOT EXISTS ix_applications_org_status ON applications (org_id, status)",
                            "CREATE INDEX IF NOT EXISTS ix_applications_cv_version ON applications (cv_version_id)",
                        ):
                            conn.execute(text(idx_stmt))
                        conn.execute(text("COMMIT"))
                    except Exception:
                        conn.execute(text("ROLLBACK"))
                        raise
                finally:
                    conn.execute(text("PRAGMA foreign_keys = ON"))

        with target_engine.begin() as conn:
            conn.execute(text(partial_index_sql))


def migrate_legacy_data() -> None:
    """Safely upgrade existing tables and backfill G3 v2.1 relational metadata idempotently."""
    from sqlalchemy.orm import Session
    from application.criteria_service import normalize_jd_criteria

    Base.metadata.create_all(engine)

    with engine.begin() as conn:
        # identity
        _ensure_column(conn, "users", "auth_provider", "VARCHAR(20) DEFAULT 'local'")
        _ensure_column(conn, "users", "google_sub", "VARCHAR(128)")
        _ensure_column(conn, "users", "avatar_url", "VARCHAR(512)")
        _ensure_column(conn, "users", "phone", "VARCHAR(40)")
        _ensure_column(conn, "users", "profile_summary", "TEXT")
        _ensure_column(conn, "users", "status", "VARCHAR(20) DEFAULT 'active'")
        _ensure_column(conn, "users", "created_at", "TIMESTAMP")
        _ensure_column(conn, "users", "updated_at", "TIMESTAMP")
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_users_google_sub "
                "ON users (google_sub) WHERE google_sub IS NOT NULL"
            )
        )

        _ensure_column(conn, "organizations", "status", "VARCHAR(20) DEFAULT 'active'")
        _ensure_column(conn, "organizations", "created_at", "TIMESTAMP")

        _ensure_column(conn, "memberships", "role", "VARCHAR(30) DEFAULT 'recruiter'")
        _ensure_column(conn, "memberships", "status", "VARCHAR(20) DEFAULT 'active'")
        _ensure_column(conn, "memberships", "created_at", "TIMESTAMP")

        # recruitment
        _ensure_column(conn, "jobs", "org_id", "INTEGER")
        _ensure_column(conn, "jobs", "status", "VARCHAR(20) DEFAULT 'open'")
        _ensure_column(conn, "jobs", "active_jd_version_id", "INTEGER")
        _ensure_column(conn, "jobs", "created_at", "TIMESTAMP")
        _ensure_column(conn, "jobs", "updated_at", "TIMESTAMP")

        _ensure_column(conn, "job_revisions", "version_no", "INTEGER DEFAULT 1")
        _ensure_column(conn, "job_revisions", "created_by", "INTEGER")
        _ensure_column(conn, "job_revisions", "created_at", "TIMESTAMP")

        _ensure_column(conn, "cvs", "status", "VARCHAR(20) DEFAULT 'active'")
        _ensure_column(conn, "cvs", "sha256", "VARCHAR(64)")
        _ensure_column(conn, "cvs", "mime_type", "VARCHAR(120)")
        _ensure_column(conn, "cvs", "size_bytes", "INTEGER")
        _ensure_column(conn, "cvs", "created_at", "TIMESTAMP")

        _ensure_column(conn, "applications", "org_id", "INTEGER")
        _ensure_column(conn, "applications", "cv_version_id", "INTEGER")
        _ensure_column(conn, "applications", "jd_revision_id", "INTEGER")
        _ensure_column(conn, "applications", "access_epoch", "INTEGER DEFAULT 1")
        _ensure_column(conn, "applications", "revoked_at", "TIMESTAMP")
        _ensure_column(conn, "applications", "created_at", "TIMESTAMP")
        _ensure_column(conn, "applications", "updated_at", "TIMESTAMP")

        _ensure_column(conn, "notifications", "sender_id", "INTEGER")
        _ensure_column(conn, "notifications", "org_id", "INTEGER")
        _ensure_column(conn, "notifications", "application_id", "INTEGER")
        _ensure_column(conn, "notifications", "job_id", "INTEGER")
        _ensure_column(conn, "notifications", "kind", "VARCHAR(40) DEFAULT 'status_update'")
        _ensure_column(conn, "notifications", "status", "VARCHAR(30)")
        _ensure_column(conn, "notifications", "is_read", "BOOLEAN DEFAULT FALSE")
        _ensure_column(conn, "notifications", "read_at", "TIMESTAMP")
        _ensure_column(conn, "notifications", "created_at", "TIMESTAMP")

        # rag & ops
        _ensure_column(conn, "reports", "requested_by", "INTEGER")
        _ensure_column(conn, "reports", "access_epoch", "INTEGER DEFAULT 1")
        _ensure_column(conn, "reports", "report_type", "VARCHAR(20) DEFAULT 'match'")
        _ensure_column(conn, "reports", "status", "VARCHAR(30) DEFAULT 'validated'")
        _ensure_column(conn, "reports", "model_version", "VARCHAR(120) DEFAULT ''")
        _ensure_column(conn, "reports", "prompt_version", "VARCHAR(120) DEFAULT ''")
        _ensure_column(conn, "reports", "embedding_version", "VARCHAR(120) DEFAULT ''")
        _ensure_column(conn, "reports", "summary", "TEXT")
        _ensure_column(conn, "reports", "question_hash", "VARCHAR(64)")
        _ensure_column(conn, "reports", "created_at", "TIMESTAMP")

        _ensure_column(conn, "processing_tasks", "cv_version_id", "INTEGER")
        _ensure_column(conn, "processing_tasks", "application_id", "INTEGER")
        _ensure_column(conn, "processing_tasks", "access_epoch", "INTEGER")
        _ensure_column(conn, "processing_tasks", "idempotency_key", "VARCHAR(160)")
        _ensure_column(conn, "processing_tasks", "lease_until", "TIMESTAMP")
        _ensure_column(conn, "processing_tasks", "lease_token", "VARCHAR(64)")
        _ensure_column(conn, "processing_tasks", "created_at", "TIMESTAMP")
        _ensure_column(conn, "processing_tasks", "finished_at", "TIMESTAMP")

        _ensure_column(conn, "audit", "org_id", "INTEGER")
        _ensure_column(conn, "audit", "outcome", "VARCHAR(20) DEFAULT 'allowed'")
        _ensure_column(conn, "audit", "resource_ref", "VARCHAR(120)")
        _ensure_column(conn, "audit", "request_id", "VARCHAR(64)")

    _migrate_applications_unique_constraint(engine)

    with Session(engine) as db, db.begin():
        # 1. Normalize user & org statuses
        for user in db.scalars(select(User)):
            if not user.status:
                user.status = "active" if user.active else "disabled"
            if not user.auth_provider:
                user.auth_provider = "local"
        for org in db.scalars(select(Organization)):
            if not org.status:
                org.status = "active"

        # 2. Backfill jobs.org_id, jobs.status, initial revisions & active_jd_version_id
        scope_by_job = {s.job_id: s.org_id for s in db.scalars(select(JobScope))}
        for job in db.scalars(select(Job)):
            if job.org_id is None:
                resolved_org = scope_by_job.get(job.id)
                if resolved_org is None:
                    primary = get_primary_membership(db, job.owner_id)
                    resolved_org = primary.org_id if primary else None
                if resolved_org is not None:
                    job.org_id = resolved_org
                    if job.id not in scope_by_job:
                        db.add(JobScope(job_id=job.id, org_id=resolved_org))
                        scope_by_job[job.id] = resolved_org
            if not job.status:
                job.status = "open" if job.active else "closed"
            elif not job.active and job.status == "open":
                job.status = "closed"

            revs = list(db.scalars(select(Revision).where(Revision.job_id == job.id).order_by(Revision.id.asc())))
            if not revs:
                rev = Revision(
                    job_id=job.id,
                    version_no=1,
                    title=job.title,
                    description=job.description,
                    created_by=job.owner_id,
                )
                db.add(rev)
                db.flush()
                revs = [rev]
            else:
                for idx, rev in enumerate(revs, start=1):
                    if not rev.version_no or rev.version_no <= 0:
                        rev.version_no = idx
                    if rev.created_by is None:
                        rev.created_by = job.owner_id

            if job.active_jd_version_id is None and revs:
                job.active_jd_version_id = revs[-1].id

        # 3. Ensure every revision has normalized JD criteria
        for rev in db.scalars(select(Revision).where(~Revision.id.in_(select(JDCriterion.revision_id)))):
            try:
                for spec in normalize_jd_criteria(rev.description):
                    db.add(
                        JDCriterion(
                            revision_id=rev.id,
                            kind=spec.kind,
                            requirement=spec.requirement,
                            required=spec.required,
                            ordinal=spec.ordinal,
                        )
                    )
            except ValueError:
                pass

        # 4. Backfill CVVersion for legacy CVs
        latest_cv_ver_by_cv: dict[int, int] = {}
        for ver in db.scalars(select(CVVersion).order_by(CVVersion.cv_id.asc(), CVVersion.version_no.asc())):
            latest_cv_ver_by_cv[ver.cv_id] = ver.id

        for cv in db.scalars(select(CV)):
            if not cv.status:
                cv.status = "active" if cv.active else "deleted"
            if cv.id not in latest_cv_ver_by_cv:
                object_key = cv.path or f"legacy/cv-{cv.id}"
                # Ensure unique object_key even if two legacy rows share an empty/duplicate path
                existing_key = db.scalar(select(CVVersion.id).where(CVVersion.object_key == object_key).limit(1))
                if existing_key is not None:
                    object_key = f"{object_key}#cv-{cv.id}"
                ver = CVVersion(
                    cv_id=cv.id,
                    candidate_id=cv.owner_id,
                    version_no=1,
                    object_key=object_key,
                    sha256=cv.sha256 or ("0" * 64),
                    mime_type=cv.mime_type or "application/pdf",
                    size_bytes=cv.size_bytes if (cv.size_bytes and cv.size_bytes > 0) else 1,
                    extraction_status="deleted" if not cv.active else "pending",
                )
                db.add(ver)
                db.flush()
                latest_cv_ver_by_cv[cv.id] = ver.id

        # 5. Backfill applications.org_id, applications.cv_version_id, applications.jd_revision_id
        jobs_by_id = {j.id: j for j in db.scalars(select(Job))}
        for app_row in db.scalars(select(Application)):
            job = jobs_by_id.get(app_row.job_id)
            if app_row.org_id is None and job is not None:
                app_row.org_id = job.org_id or scope_by_job.get(job.id)
            if app_row.cv_version_id is None:
                app_row.cv_version_id = latest_cv_ver_by_cv.get(app_row.cv_id)
            if app_row.jd_revision_id is None and job is not None:
                app_row.jd_revision_id = job.active_jd_version_id

        # 6. Backfill processing_tasks.cv_version_id and missing index tasks for active CVs
        for task in db.scalars(select(ProcessingJob).where(ProcessingJob.cv_version_id.is_(None))):
            task.cv_version_id = latest_cv_ver_by_cv.get(task.cv_id)

        for cv in db.scalars(select(CV).where(CV.active == True, ~CV.id.in_(select(Task.cv_id)))):
            db.add(
                ProcessingJob(
                    cv_id=cv.id,
                    cv_version_id=latest_cv_ver_by_cv.get(cv.id),
                    kind="index",
                )
            )
            cv.text = ""

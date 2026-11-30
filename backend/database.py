import os
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    inspect,
    select,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True, default=None)
    profile_summary: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class CV(Base):
    __tablename__ = "cvs"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    filename: Mapped[str] = mapped_column(String(255))
    path: Mapped[str] = mapped_column(String(255))
    text: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    mime_type: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint("job_id", "candidate_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    cv_id: Mapped[int] = mapped_column(ForeignKey("cvs.id"))
    candidate_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(30), default="submitted")
    jd_revision_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    access_epoch: Mapped[int] = mapped_column(Integer, default=1)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)


class Audit(Base):
    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    org_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    action: Mapped[str] = mapped_column(String(255))
    outcome: Mapped[str] = mapped_column(String(20), default="allowed")
    resource_ref: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]


class Membership(Base):
    __tablename__ = "memberships"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))


class JobScope(Base):
    __tablename__ = "job_organizations"
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))


def allowed_jobs(db, user):
    membership = db.get(Membership, user.id)
    if membership:
        return Job.id.in_(select(JobScope.job_id).where(JobScope.org_id == membership.org_id))
    return (Job.owner_id == user.id) & ~Job.id.in_(select(JobScope.job_id))


class Revision(Base):
    __tablename__ = "job_revisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    title: Mapped[str]
    description: Mapped[str] = mapped_column(Text)


class JDCriterion(Base):
    __tablename__ = "jd_criteria"
    id: Mapped[int] = mapped_column(primary_key=True)
    revision_id: Mapped[int] = mapped_column(ForeignKey("job_revisions.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30), default="skill")
    requirement: Mapped[str] = mapped_column(Text)
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    ordinal: Mapped[int] = mapped_column(Integer, default=1)


class ReviewEvent(Base):
    __tablename__ = "application_reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str]
    note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    worker_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    status: Mapped[str] = mapped_column(String(30), default="running")
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


from processing import tables

Task, Report = tables(Base)
Base.metadata.create_all(engine)


def _ensure_column(conn, table_name: str, col_name: str, sql_def: str) -> None:
    insp = inspect(conn)
    existing = {c["name"] for c in insp.get_columns(table_name)}
    if col_name not in existing:
        conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {sql_def}"))


def migrate_legacy_data():
    """Safely upgrade existing tables and initialize derived records for CVs/jobs."""
    from sqlalchemy.orm import Session
    from application.criteria_service import normalize_jd_criteria

    with engine.begin() as conn:
        _ensure_column(conn, "users", "phone", "VARCHAR(40)")
        _ensure_column(conn, "users", "profile_summary", "TEXT")
        _ensure_column(conn, "cvs", "sha256", "VARCHAR(64)")
        _ensure_column(conn, "cvs", "mime_type", "VARCHAR(120)")
        _ensure_column(conn, "cvs", "size_bytes", "INTEGER")
        _ensure_column(conn, "applications", "jd_revision_id", "INTEGER")
        _ensure_column(conn, "applications", "access_epoch", "INTEGER DEFAULT 1")
        _ensure_column(conn, "applications", "revoked_at", "TIMESTAMP")
        _ensure_column(conn, "audit", "org_id", "INTEGER")
        _ensure_column(conn, "audit", "outcome", "VARCHAR(20) DEFAULT 'allowed'")
        _ensure_column(conn, "audit", "resource_ref", "VARCHAR(120)")
        _ensure_column(conn, "audit", "request_id", "VARCHAR(64)")

    with Session(engine) as db, db.begin():
        for job in db.scalars(select(Job).where(~Job.id.in_(select(Revision.job_id)))):
            rev = Revision(job_id=job.id, title=job.title, description=job.description)
            db.add(rev)
            db.flush()
            try:
                for spec in normalize_jd_criteria(job.description):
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
        for cv in db.scalars(select(CV).where(CV.active == True, ~CV.id.in_(select(Task.cv_id)))):
            db.add(Task(cv_id=cv.id, kind="index"))
            cv.text = ""

"""SQLAlchemy DAL Repository Adapter implementing G3 Domain Repository Ports."""
from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from database import (
    AnalysisReport,
    Application,
    Audit,
    CV,
    CVVersion,
    CitationRecord,
    CriterionResultRecord,
    EvidenceChunkRecord,
    JDCriterion,
    Job,
    JobScope,
    Membership,
    Notification,
    Organization,
    OutboxEvent,
    ProcessingJob,
    ReviewEvent,
    Revision,
    User,
    WorkerHeartbeat,
    allowed_jobs,
    get_primary_membership as _db_get_primary_membership,
)
from domain.repositories import (
    ChunkRegistrationSpec,
    IRepositoryUnitOfWork,
    JobStatusCounts,
    PurgeSummary,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _normalize_result_status(raw: str | None) -> str:
    val = (raw or "").strip().lower().replace(" ", "_")
    if val in ("match", "unclear", "insufficient_evidence"):
        return val
    return "insufficient_evidence"


class SQLAlchemyRepositoryAdapter(IRepositoryUnitOfWork):
    """Concrete PostgreSQL 16 / SQLite DAL adapter wrapping a SQLAlchemy Session."""

    def __init__(self, session: Session) -> None:
        self.db = session

    # -------------------------------------------------------------------------
    # Unit-of-Work controls
    # -------------------------------------------------------------------------

    def flush(self) -> None:
        self.db.flush()

    def commit(self) -> None:
        self.db.commit()

    def rollback(self) -> None:
        self.db.rollback()

    def expire_all(self) -> None:
        self.db.expire_all()

    def _is_postgres(self) -> bool:
        bind = self.db.get_bind()
        return bind is not None and bind.dialect.name == "postgresql"

    # -------------------------------------------------------------------------
    # IUserRepository (identity.users, organizations, memberships)
    # -------------------------------------------------------------------------

    def get_user(self, user_id: int) -> User | None:
        return self.db.get(User, user_id)

    def get_user_by_email(self, email: str) -> User | None:
        return self.db.scalar(select(User).where(User.email == email.strip().lower()))

    def get_user_by_google_sub(self, google_sub: str) -> User | None:
        clean_sub = (google_sub or "").strip()
        if not clean_sub:
            return None
        return self.db.scalar(select(User).where(User.google_sub == clean_sub))

    def link_google_account(
        self,
        user_id: int,
        google_sub: str,
        avatar_url: str | None = None,
    ) -> User | None:
        user = self.db.get(User, user_id)
        if user is None:
            return None
        clean_sub = (google_sub or "").strip()
        if not clean_sub:
            raise ValueError("google_sub must not be empty")
        user.google_sub = clean_sub
        if avatar_url is not None and avatar_url.strip():
            user.avatar_url = avatar_url.strip()
        user.updated_at = _utcnow()
        self.db.flush()
        return user

    def create_user(
        self,
        email: str,
        name: str,
        password_hash: str,
        role: str,
        *,
        phone: str | None = None,
        profile_summary: str | None = None,
        auth_provider: str = "local",
        google_sub: str | None = None,
        avatar_url: str | None = None,
    ) -> User:
        clean_sub = google_sub.strip() if isinstance(google_sub, str) and google_sub.strip() else None
        clean_avatar = avatar_url.strip() if isinstance(avatar_url, str) and avatar_url.strip() else None
        user = User(
            email=email.strip().lower(),
            name=name.strip(),
            password_hash=password_hash,
            role=role,
            active=True,
            status="active",
            auth_provider=(auth_provider or "local").strip() or "local",
            google_sub=clean_sub,
            avatar_url=clean_avatar,
            phone=phone,
            profile_summary=profile_summary,
        )
        self.db.add(user)
        self.db.flush()
        return user

    def update_user_profile(
        self,
        user_id: int,
        *,
        name: str,
        phone: str | None = None,
        profile_summary: str | None = None,
    ) -> User | None:
        user = self.db.get(User, user_id)
        if not user:
            return None
        user.name = name.strip()
        if phone is not None:
            user.phone = phone.strip() or None
        if profile_summary is not None:
            user.profile_summary = profile_summary.strip() or None
        user.updated_at = _utcnow()
        self.db.flush()
        return user

    def set_user_active(self, user_id: int, active: bool) -> User | None:
        user = self.db.get(User, user_id)
        if not user:
            return None
        user.active = active
        user.status = "active" if active else "disabled"
        user.updated_at = _utcnow()
        self.db.flush()
        return user

    def list_users(self) -> list[User]:
        return list(self.db.scalars(select(User).order_by(User.id.asc())))

    def create_organization(self, name: str) -> Organization:
        org = Organization(name=name.strip(), status="active")
        self.db.add(org)
        self.db.flush()
        return org

    def get_organization(self, org_id: int) -> Organization | None:
        return self.db.get(Organization, org_id)

    def list_organizations(self) -> list[Organization]:
        return list(self.db.scalars(select(Organization).order_by(Organization.id.asc())))

    def add_or_update_membership(
        self,
        org_id: int,
        user_id: int,
        *,
        role: str = "recruiter",
        status: str = "active",
    ) -> Membership:
        existing = self.db.scalar(
            select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id)
        )
        if existing is not None:
            existing.role = role
            existing.status = status
            self.db.flush()
            return existing
        membership = Membership(org_id=org_id, user_id=user_id, role=role, status=status)
        self.db.add(membership)
        self.db.flush()
        return membership

    def revoke_membership(self, org_id: int, user_id: int) -> bool:
        membership = self.db.scalar(
            select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id)
        )
        if membership is None:
            return False
        membership.status = "revoked"
        self.db.flush()
        return True

    def get_active_memberships(self, user_id: int) -> list[Membership]:
        return list(
            self.db.scalars(
                select(Membership)
                .where(Membership.user_id == user_id, Membership.status == "active")
                .order_by(Membership.created_at.asc(), Membership.org_id.asc())
            )
        )

    def get_primary_membership(self, user_id: int) -> Membership | None:
        return _db_get_primary_membership(self.db, user_id)

    def get_primary_org_id(self, user_id: int) -> int | None:
        m = self.get_primary_membership(user_id)
        return m.org_id if m else None

    def is_active_member(self, user_id: int, org_id: int) -> bool:
        found = self.db.scalar(
            select(Membership.org_id)
            .where(
                Membership.user_id == user_id,
                Membership.org_id == org_id,
                Membership.status == "active",
            )
            .limit(1)
        )
        return found is not None

    # -------------------------------------------------------------------------
    # IJobRepository (recruitment.jobs, jd_versions, jd_criteria)
    # -------------------------------------------------------------------------

    def get_job(self, job_id: int) -> Job | None:
        return self.db.get(Job, job_id)

    def list_open_jobs(self) -> list[Job]:
        return list(
            self.db.scalars(
                select(Job)
                .where(Job.active == True, Job.status == "open")
                .order_by(Job.id.asc())
            )
        )

    def list_org_jobs(self, org_id: int) -> list[Job]:
        return list(
            self.db.scalars(
                select(Job)
                .where(
                    or_(
                        Job.org_id == org_id,
                        Job.id.in_(select(JobScope.job_id).where(JobScope.org_id == org_id)),
                    )
                )
                .order_by(Job.id.desc())
            )
        )

    def user_can_access_job(self, user: User, job_id: int) -> bool:
        return (
            self.db.scalar(
                select(Job.id).where(Job.id == job_id, allowed_jobs(self.db, user)).limit(1)
            )
            is not None
        )

    def _add_revision_and_criteria(
        self,
        job: Job,
        actor_id: int,
        criteria: list[dict[str, Any]],
    ) -> Revision:
        max_ver = self.db.scalar(
            select(func.coalesce(func.max(Revision.version_no), 0)).where(Revision.job_id == job.id)
        )
        rev = Revision(
            job_id=job.id,
            version_no=(max_ver or 0) + 1,
            title=job.title,
            description=job.description,
            created_by=actor_id,
        )
        self.db.add(rev)
        self.db.flush()
        for idx, spec in enumerate(criteria, start=1):
            self.db.add(
                JDCriterion(
                    revision_id=rev.id,
                    kind=str(spec.get("kind", "skill")),
                    requirement=str(spec["requirement"]),
                    required=bool(spec.get("required", True)),
                    ordinal=int(spec.get("ordinal", idx)),
                )
            )
        job.active_jd_version_id = rev.id
        self.db.flush()
        return rev

    def create_job_with_version(
        self,
        owner_id: int,
        org_id: int | None,
        title: str,
        description: str,
        criteria: list[dict[str, Any]],
        *,
        status: str = "open",
    ) -> tuple[Job, Revision]:
        normalized_status = status if status in ("draft", "open", "closed") else "open"
        job = Job(
            owner_id=owner_id,
            org_id=org_id,
            title=title.strip(),
            description=description.strip(),
            status=normalized_status,
            active=(normalized_status != "closed"),
        )
        self.db.add(job)
        self.db.flush()
        if org_id is not None:
            self.db.merge(JobScope(job_id=job.id, org_id=org_id))
        rev = self._add_revision_and_criteria(job, owner_id, criteria)
        return job, rev

    def update_job_with_version(
        self,
        job_id: int,
        actor_id: int,
        title: str,
        description: str,
        criteria: list[dict[str, Any]],
        *,
        status: str | None = None,
    ) -> tuple[Job, Revision]:
        job = self.db.get(Job, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} not found")
        job.title = title.strip()
        job.description = description.strip()
        if status is not None and status in ("draft", "open", "closed"):
            job.status = status
            job.active = status != "closed"
        job.updated_at = _utcnow()
        rev = self._add_revision_and_criteria(job, actor_id, criteria)
        return job, rev

    def close_job(self, job_id: int) -> Job | None:
        job = self.db.get(Job, job_id)
        if job is None:
            return None
        job.status = "closed"
        job.active = False
        job.updated_at = _utcnow()
        self.db.flush()
        return job

    def reopen_job(self, job_id: int) -> Job | None:
        job = self.db.get(Job, job_id)
        if job is None:
            return None
        job.status = "open"
        job.active = True
        job.updated_at = _utcnow()
        self.db.flush()
        return job

    def get_latest_revision(self, job_id: int) -> Revision | None:
        return self.db.scalar(
            select(Revision)
            .where(Revision.job_id == job_id)
            .order_by(Revision.version_no.desc(), Revision.id.desc())
            .limit(1)
        )

    def list_revisions(self, job_id: int) -> list[Revision]:
        return list(
            self.db.scalars(
                select(Revision)
                .where(Revision.job_id == job_id)
                .order_by(Revision.version_no.desc(), Revision.id.desc())
            )
        )

    def get_criteria_for_revision(self, revision_id: int | None) -> list[JDCriterion]:
        if not revision_id:
            return []
        return list(
            self.db.scalars(
                select(JDCriterion)
                .where(JDCriterion.revision_id == revision_id)
                .order_by(JDCriterion.ordinal.asc(), JDCriterion.id.asc())
            )
        )

    # -------------------------------------------------------------------------
    # ICVRepository (recruitment.cvs, recruitment.cv_versions)
    # -------------------------------------------------------------------------

    def get_cv(self, cv_id: int) -> CV | None:
        return self.db.get(CV, cv_id)

    def get_cv_version(self, cv_version_id: int) -> CVVersion | None:
        return self.db.get(CVVersion, cv_version_id)

    def get_latest_cv_version(self, cv_id: int) -> CVVersion | None:
        return self.db.scalar(
            select(CVVersion)
            .where(CVVersion.cv_id == cv_id)
            .order_by(CVVersion.version_no.desc(), CVVersion.id.desc())
            .limit(1)
        )

    def list_candidate_cvs(self, candidate_id: int) -> list[CV]:
        return list(
            self.db.scalars(
                select(CV)
                .where(CV.owner_id == candidate_id, CV.active == True)
                .order_by(CV.id.desc())
            )
        )

    def create_cv_with_version(
        self,
        candidate_id: int,
        filename: str,
        object_key: str,
        sha256: str,
        mime_type: str,
        size_bytes: int,
        *,
        cv_id: int | None = None,
    ) -> tuple[CV, CVVersion]:
        cv: CV | None = None
        if cv_id is not None:
            cv = self.db.get(CV, cv_id)
            if cv is None or cv.owner_id != candidate_id:
                raise ValueError("Parent CV not found for candidate")
            cv.filename = filename
            cv.path = object_key
            cv.sha256 = sha256
            cv.mime_type = mime_type
            cv.size_bytes = size_bytes
            cv.active = True
            cv.status = "active"
            max_ver = self.db.scalar(
                select(func.coalesce(func.max(CVVersion.version_no), 0)).where(CVVersion.cv_id == cv.id)
            )
            next_version_no = (max_ver or 0) + 1
        else:
            cv = CV(
                owner_id=candidate_id,
                filename=filename,
                path=object_key,
                text="",
                active=True,
                status="active",
                sha256=sha256,
                mime_type=mime_type,
                size_bytes=size_bytes,
            )
            self.db.add(cv)
            self.db.flush()
            next_version_no = 1

        cv_version = CVVersion(
            cv_id=cv.id,
            candidate_id=candidate_id,
            version_no=next_version_no,
            object_key=object_key,
            sha256=sha256,
            mime_type=mime_type,
            size_bytes=size_bytes,
            extraction_status="pending",
        )
        self.db.add(cv_version)
        self.db.flush()
        return cv, cv_version

    def add_cv_version(
        self,
        cv_id: int,
        owner_id: int,
        filename: str,
        stored_path: str,
        sha256: str,
        mime_type: str,
        size_bytes: int,
    ) -> tuple[CV, CVVersion]:
        """Append a new CVVersion (max + 1) and update CV head metadata without mutating existing applications."""
        cv = self.db.get(CV, cv_id)
        if cv is None or not cv.active or cv.owner_id != owner_id:
            raise ValueError("Parent CV not found for candidate")
        return self.create_cv_with_version(
            owner_id,
            filename,
            stored_path,
            sha256,
            mime_type,
            size_bytes,
            cv_id=cv_id,
        )

    def list_cv_versions(self, cv_id: int) -> list[CVVersion]:
        return list(
            self.db.scalars(
                select(CVVersion)
                .where(CVVersion.cv_id == cv_id)
                .order_by(CVVersion.version_no.desc(), CVVersion.id.desc())
            )
        )

    def update_cv_extraction_status(self, cv_version_id: int, extraction_status: str) -> CVVersion | None:
        ver = self.db.get(CVVersion, cv_version_id)
        if ver is None:
            return None
        ver.extraction_status = extraction_status
        self.db.flush()
        return ver

    def mark_cv_deleted(self, cv_id: int) -> tuple[CV | None, list[Application]]:
        cv = self.db.get(CV, cv_id)
        if cv is None:
            return None, []
        now = _utcnow()
        cv.active = False
        cv.status = "deleted"
        cv.text = ""
        for ver in self.db.scalars(select(CVVersion).where(CVVersion.cv_id == cv.id)):
            ver.extraction_status = "deleted"
        apps = list(self.db.scalars(select(Application).where(Application.cv_id == cv.id)))
        for app in apps:
            was_active = app.revoked_at is None and app.status != "withdrawn"
            app.access_epoch = (app.access_epoch or 1) + 1
            app.revoked_at = now
            app.updated_at = now
            if app.status != "withdrawn":
                app.status = "withdrawn"
            if was_active:
                self.db.add(
                    ReviewEvent(
                        application_id=app.id,
                        actor_id=cv.owner_id,
                        status="withdrawn",
                        note="Ứng viên xóa CV & thu hồi quyền truy cập",
                    )
                )
        self.db.flush()
        return cv, apps

    def count_active_references_for_cv_version(
        self,
        cv_version_id: int,
        *,
        exclude_application_id: int | None = None,
    ) -> int:
        stmt = select(func.count(Application.id)).where(
            Application.cv_version_id == cv_version_id,
            Application.revoked_at.is_(None),
        )
        if exclude_application_id is not None:
            stmt = stmt.where(Application.id != exclude_application_id)
        return int(self.db.scalar(stmt) or 0)

    def count_active_references_for_cv(
        self,
        cv_id: int,
        *,
        exclude_application_id: int | None = None,
    ) -> int:
        stmt = select(func.count(Application.id)).where(
            Application.cv_id == cv_id,
            Application.revoked_at.is_(None),
        )
        if exclude_application_id is not None:
            stmt = stmt.where(Application.id != exclude_application_id)
        return int(self.db.scalar(stmt) or 0)

    # -------------------------------------------------------------------------
    # IApplicationRepository (recruitment.applications, application_history)
    # -------------------------------------------------------------------------

    def get_application(self, application_id: int, *, for_update: bool = False) -> Application | None:
        stmt = select(Application).where(Application.id == application_id)
        if for_update and self._is_postgres():
            stmt = stmt.with_for_update()
        return self.db.scalar(stmt)

    def get_application_for_job_and_candidate(
        self,
        job_id: int,
        candidate_id: int,
        *,
        active_only: bool = True,
    ) -> Application | None:
        stmt = select(Application).where(
            Application.job_id == job_id,
            Application.candidate_id == candidate_id,
        )
        if active_only:
            stmt = stmt.where(
                Application.revoked_at.is_(None),
                Application.status != "withdrawn",
            )
        return self.db.scalar(stmt.order_by(Application.id.desc()).limit(1))

    def get_authorized_application(
        self,
        user: User,
        application_id: int,
        *,
        for_update: bool = False,
    ) -> tuple[Application, CV, Job] | None:
        stmt = (
            select(Application, CV, Job)
            .join(CV, Application.cv_id == CV.id)
            .join(Job, Application.job_id == Job.id)
            .where(
                Application.id == application_id,
                Application.revoked_at.is_(None),
                Application.status != "withdrawn",
                CV.active == True,
                allowed_jobs(self.db, user),
                Job.active == True,
            )
        )
        if for_update and self._is_postgres():
            stmt = stmt.with_for_update()
        row = self.db.execute(stmt).first()
        if not row:
            return None
        fresh_user = self.db.get(User, user.id)
        if not fresh_user or not fresh_user.active:
            return None
        return row[0], row[1], row[2]

    def list_applications_for_candidate(self, candidate_id: int) -> list[tuple[Application, Job, CV]]:
        stmt = (
            select(Application, Job, CV)
            .join(Job, Application.job_id == Job.id)
            .join(CV, Application.cv_id == CV.id)
            .where(Application.candidate_id == candidate_id)
            .order_by(Application.id.desc())
        )
        return [(a, j, c) for a, j, c in self.db.execute(stmt)]

    def list_applications_for_recruiter(self, user: User) -> list[tuple[Application, Job, CV]]:
        stmt = (
            select(Application, Job, CV)
            .join(Job, Application.job_id == Job.id)
            .join(CV, Application.cv_id == CV.id)
            .where(
                allowed_jobs(self.db, user),
                Application.revoked_at.is_(None),
                Application.status != "withdrawn",
                CV.active == True,
            )
            .order_by(Application.id.desc())
        )
        return [(a, j, c) for a, j, c in self.db.execute(stmt)]

    def create_application(
        self,
        *,
        org_id: int | None,
        job_id: int,
        jd_version_id: int | None,
        candidate_id: int,
        cv_id: int,
        cv_version_id: int | None,
        initial_note: str = "Ứng viên nộp hồ sơ",
    ) -> Application:
        resolved_cv_version_id = cv_version_id
        if resolved_cv_version_id is None:
            latest_ver = self.get_latest_cv_version(cv_id)
            resolved_cv_version_id = latest_ver.id if latest_ver else None

        app_row = Application(
            org_id=org_id,
            job_id=job_id,
            cv_id=cv_id,
            cv_version_id=resolved_cv_version_id,
            candidate_id=candidate_id,
            jd_revision_id=jd_version_id,
            status="submitted",
            access_epoch=1,
        )
        self.db.add(app_row)
        self.db.flush()
        self.db.add(
            ReviewEvent(
                application_id=app_row.id,
                actor_id=candidate_id,
                status="submitted",
                note=initial_note,
            )
        )
        self.db.flush()
        return app_row

    def update_application_status(
        self,
        application_id: int,
        actor_id: int,
        status: str,
        note: str = "",
    ) -> Application | None:
        app_row = self.db.get(Application, application_id)
        if app_row is None:
            return None
        app_row.status = status
        app_row.updated_at = _utcnow()
        self.db.add(
            ReviewEvent(
                application_id=application_id,
                actor_id=actor_id,
                status=status,
                note=note,
            )
        )
        self.db.flush()
        return app_row

    def revoke_application(
        self,
        application_id: int,
        actor_id: int,
        *,
        note: str = "Ứng viên rút hồ sơ & thu hồi quyền truy cập",
        revoked_at: datetime | None = None,
    ) -> Application | None:
        app_row = self.get_application(application_id, for_update=True)
        if app_row is None:
            return None
        now = revoked_at or _utcnow()
        app_row.status = "withdrawn"
        app_row.revoked_at = now
        app_row.access_epoch = (app_row.access_epoch or 1) + 1
        app_row.updated_at = now
        self.db.add(
            ReviewEvent(
                application_id=application_id,
                actor_id=actor_id,
                status="withdrawn",
                note=note,
            )
        )
        self.db.flush()
        return app_row

    def increment_access_epoch(self, application_id: int) -> int | None:
        app_row = self.get_application(application_id, for_update=True)
        if app_row is None:
            return None
        app_row.access_epoch = (app_row.access_epoch or 1) + 1
        app_row.updated_at = _utcnow()
        self.db.flush()
        return app_row.access_epoch

    def list_application_history(self, application_id: int) -> list[ReviewEvent]:
        return list(
            self.db.scalars(
                select(ReviewEvent)
                .where(ReviewEvent.application_id == application_id)
                .order_by(ReviewEvent.id.asc())
            )
        )

    # -------------------------------------------------------------------------
    # INotificationRepository (recruitment.notifications)
    # -------------------------------------------------------------------------

    def create_notification(
        self,
        recipient_id: int,
        *,
        sender_id: int | None = None,
        org_id: int | None = None,
        application_id: int | None = None,
        job_id: int | None = None,
        kind: str = "status_update",
        title: str,
        message: str = "",
        status: str | None = None,
    ) -> Notification:
        notif = Notification(
            recipient_id=recipient_id,
            sender_id=sender_id,
            org_id=org_id,
            application_id=application_id,
            job_id=job_id,
            kind=kind,
            title=title[:255],
            message=message,
            status=status,
            is_read=False,
        )
        self.db.add(notif)
        self.db.flush()
        return notif

    def _notification_query(self):
        return (
            select(Notification, Job, Organization, User)
            .outerjoin(Job, Notification.job_id == Job.id)
            .outerjoin(Organization, Notification.org_id == Organization.id)
            .outerjoin(User, Notification.sender_id == User.id)
        )

    def list_notifications_for_user(
        self,
        user_id: int,
        *,
        limit: int = 50,
    ) -> list[tuple[Notification, Job | None, Organization | None, User | None]]:
        stmt = (
            self._notification_query()
            .where(Notification.recipient_id == user_id)
            .order_by(Notification.id.desc())
            .limit(limit)
        )
        return [(n, j, o, s) for n, j, o, s in self.db.execute(stmt)]

    def list_notifications_for_application(
        self,
        application_id: int,
        *,
        limit: int = 50,
    ) -> list[tuple[Notification, Job | None, Organization | None, User | None]]:
        stmt = (
            self._notification_query()
            .where(Notification.application_id == application_id)
            .order_by(Notification.id.desc())
            .limit(limit)
        )
        return [(n, j, o, s) for n, j, o, s in self.db.execute(stmt)]

    def count_unread_notifications(self, user_id: int) -> int:
        return int(
            self.db.scalar(
                select(func.count(Notification.id)).where(
                    Notification.recipient_id == user_id,
                    Notification.is_read == False,
                )
            )
            or 0
        )

    def count_unread_notifications_by_application(self, user_id: int) -> dict[int, int]:
        rows = self.db.execute(
            select(Notification.application_id, func.count(Notification.id))
            .where(
                Notification.recipient_id == user_id,
                Notification.is_read == False,
                Notification.application_id.is_not(None),
            )
            .group_by(Notification.application_id)
        ).all()
        return {int(app_id): int(cnt) for app_id, cnt in rows if app_id is not None}

    def mark_notification_read(self, notification_id: int, user_id: int) -> Notification | None:
        notif = self.db.scalar(
            select(Notification).where(
                Notification.id == notification_id,
                Notification.recipient_id == user_id,
            )
        )
        if notif is None:
            return None
        if not notif.is_read:
            notif.is_read = True
            notif.read_at = _utcnow()
            self.db.flush()
        return notif

    def mark_all_notifications_read(self, user_id: int) -> int:
        res = self.db.execute(
            update(Notification)
            .where(Notification.recipient_id == user_id, Notification.is_read == False)
            .values(is_read=True, read_at=_utcnow())
        )
        self.db.flush()
        return int(res.rowcount or 0)

    def get_latest_review_notes_by_application(
        self,
        application_ids: list[int],
    ) -> dict[int, tuple[str, datetime]]:
        if not application_ids:
            return {}
        notes: dict[int, tuple[str, datetime]] = {}
        events = self.db.scalars(
            select(ReviewEvent)
            .where(
                ReviewEvent.application_id.in_(application_ids),
                ReviewEvent.status != "submitted",
            )
            .order_by(ReviewEvent.id.desc())
        )
        for ev in events:
            clean = (ev.note or "").strip()
            if clean and ev.application_id not in notes:
                notes[ev.application_id] = (clean, ev.created_at)
        return notes

    # -------------------------------------------------------------------------
    # IRAGProvenanceRepository (evidence_chunks, analysis_reports, criterion_results, citations)
    # -------------------------------------------------------------------------

    def register_evidence_chunks(
        self,
        application_id: int,
        doc_kind: str,
        chunks: list[ChunkRegistrationSpec | dict[str, Any]],
        *,
        cv_version_id: int | None = None,
        jd_version_id: int | None = None,
    ) -> list[EvidenceChunkRecord]:
        kind = doc_kind.upper()
        if kind not in ("CV", "JD"):
            raise ValueError(f"Invalid doc_kind: {doc_kind}")
        if kind == "CV" and cv_version_id is None:
            raise ValueError("cv_version_id is required when doc_kind == 'CV'")
        if kind == "JD" and jd_version_id is None:
            raise ValueError("jd_version_id is required when doc_kind == 'JD'")

        source_ver = cv_version_id if kind == "CV" else jd_version_id
        records: list[EvidenceChunkRecord] = []

        for item in chunks:
            if isinstance(item, ChunkRegistrationSpec):
                ordinal = item.ordinal
                content_hash = item.content_hash
                explicit_id = item.chunk_id
                page_no = item.page_no
                paragraph_no = item.paragraph_no
            else:
                ordinal = int(item["ordinal"])
                content_hash = str(item.get("content_hash", ""))
                explicit_id = item.get("chunk_id") or item.get("id")
                page_no = item.get("page_no")
                paragraph_no = item.get("paragraph_no")

            if page_no is None and paragraph_no is None:
                paragraph_no = ordinal

            chunk_id = (
                str(explicit_id)
                if explicit_id
                else str(uuid5(NAMESPACE_URL, f"citehire:chunk:{application_id}:{kind}:{source_ver}:{ordinal}"))
            )

            existing = self.db.get(EvidenceChunkRecord, chunk_id)
            if existing is None:
                if kind == "CV":
                    existing = self.db.scalar(
                        select(EvidenceChunkRecord).where(
                            EvidenceChunkRecord.application_id == application_id,
                            EvidenceChunkRecord.doc_kind == "CV",
                            EvidenceChunkRecord.cv_version_id == cv_version_id,
                            EvidenceChunkRecord.ordinal == ordinal,
                        )
                    )
                else:
                    existing = self.db.scalar(
                        select(EvidenceChunkRecord).where(
                            EvidenceChunkRecord.application_id == application_id,
                            EvidenceChunkRecord.doc_kind == "JD",
                            EvidenceChunkRecord.jd_version_id == jd_version_id,
                            EvidenceChunkRecord.ordinal == ordinal,
                        )
                    )

            if existing is not None:
                existing.content_hash = content_hash
                existing.page_no = page_no
                existing.paragraph_no = paragraph_no
                records.append(existing)
            else:
                rec = EvidenceChunkRecord(
                    id=chunk_id,
                    application_id=application_id,
                    doc_kind=kind,
                    cv_version_id=cv_version_id if kind == "CV" else None,
                    jd_version_id=jd_version_id if kind == "JD" else None,
                    ordinal=ordinal,
                    page_no=page_no,
                    paragraph_no=paragraph_no,
                    content_hash=content_hash,
                )
                self.db.add(rec)
                records.append(rec)

        self.db.flush()
        return records

    def list_evidence_chunks(
        self,
        application_id: int,
        *,
        doc_kind: str | None = None,
    ) -> list[EvidenceChunkRecord]:
        stmt = select(EvidenceChunkRecord).where(EvidenceChunkRecord.application_id == application_id)
        if doc_kind is not None:
            stmt = stmt.where(EvidenceChunkRecord.doc_kind == doc_kind.upper())
        stmt = stmt.order_by(EvidenceChunkRecord.ordinal.asc())
        return list(self.db.scalars(stmt))

    def find_cached_report(
        self,
        application_id: int,
        jd_text: str,
        question: str,
        *,
        jd_revision_id: int | None = None,
        access_epoch: int | None = None,
    ) -> AnalysisReport | None:
        stmt = (
            select(AnalysisReport)
            .where(
                AnalysisReport.application_id == application_id,
                AnalysisReport.jd == jd_text,
                AnalysisReport.question == question,
            )
            .order_by(AnalysisReport.id.desc())
        )
        for report in self.db.scalars(stmt):
            res = report.result or {}
            if jd_revision_id is not None and res.get("jd_revision") != jd_revision_id:
                continue
            rep_epoch = report.access_epoch or res.get("access_epoch")
            if access_epoch is not None and rep_epoch != access_epoch:
                continue
            return report
        return None

    def save_analysis_report(
        self,
        *,
        application_id: int,
        requested_by: int | None,
        access_epoch: int,
        report_type: str = "match",
        status: str = "validated",
        jd_text: str = "",
        question: str = "",
        question_hash: str | None = None,
        model_version: str = "",
        prompt_version: str = "",
        embedding_version: str = "",
        summary: str | None = None,
        result_payload: dict[str, Any] | None = None,
        jd_version_id: int | None = None,
        findings: list[dict[str, Any]] | None = None,
    ) -> AnalysisReport:
        payload = dict(result_payload or {})
        q_hash = question_hash
        if q_hash is None and question:
            q_hash = hashlib.sha256(question.strip().lower().encode("utf-8")).hexdigest()

        report = AnalysisReport(
            application_id=application_id,
            requested_by=requested_by,
            access_epoch=access_epoch,
            report_type=report_type if report_type in ("match", "qa") else "match",
            status=status if status in ("validated", "insufficient_evidence", "refused") else "validated",
            model_version=model_version or str(payload.get("model_version", "")),
            prompt_version=prompt_version or str(payload.get("prompt_version", "")),
            embedding_version=embedding_version or str(payload.get("embedding_version", "")),
            summary=summary if summary is not None else (payload.get("message") or None),
            question_hash=q_hash,
            jd=jd_text,
            question=question,
            result=payload,
        )
        self.db.add(report)
        self.db.flush()

        effective_findings = findings if findings is not None else list(payload.get("findings") or [])
        criteria_by_text: dict[str, int] = {}
        if jd_version_id is not None:
            for c in self.get_criteria_for_revision(jd_version_id):
                criteria_by_text[c.requirement.strip().lower()] = c.id

        for item in effective_findings:
            criterion_text = str(item.get("criterion", "")).strip()
            criterion_id = item.get("criterion_id") or criteria_by_text.get(criterion_text.lower())
            cr = CriterionResultRecord(
                report_id=report.id,
                application_id=application_id,
                jd_version_id=jd_version_id,
                criterion_id=criterion_id,
                criterion_text=criterion_text,
                result_status=_normalize_result_status(item.get("status")),
                explanation=str(item.get("explanation", "")),
            )
            self.db.add(cr)
            self.db.flush()

            source_chunk = item.get("source")
            quote = str(item.get("quote") or "").strip()
            if source_chunk and quote:
                start_offset = item.get("start_offset")
                end_offset = item.get("end_offset")
                if start_offset is not None and end_offset is not None and end_offset <= start_offset:
                    start_offset, end_offset = None, None
                self.db.add(
                    CitationRecord(
                        report_id=report.id,
                        application_id=application_id,
                        result_id=cr.id,
                        chunk_id=str(source_chunk),
                        snippet=quote,
                        location=str(item.get("location", "")),
                        start_offset=start_offset,
                        end_offset=end_offset,
                    )
                )

        self.db.flush()
        return report

    def list_reports(
        self,
        application_id: int,
        *,
        jd_text: str | None = None,
    ) -> list[AnalysisReport]:
        stmt = select(AnalysisReport).where(AnalysisReport.application_id == application_id)
        if jd_text is not None:
            stmt = stmt.where(AnalysisReport.jd == jd_text)
        stmt = stmt.order_by(AnalysisReport.id.asc())
        return list(self.db.scalars(stmt))

    def get_report(self, report_id: int) -> AnalysisReport | None:
        return self.db.get(AnalysisReport, report_id)

    def delete_report(self, report_id: int) -> bool:
        report = self.db.get(AnalysisReport, report_id)
        if report is None:
            return False
        self.db.execute(delete(CitationRecord).where(CitationRecord.report_id == report_id))
        self.db.execute(delete(CriterionResultRecord).where(CriterionResultRecord.report_id == report_id))
        self.db.delete(report)
        self.db.flush()
        return True

    def purge_application_rag_data(self, application_id: int) -> PurgeSummary:
        """Delete derived RAG provenance in strict FK dependency order (G3 DB §6)."""
        cit_count = self.db.execute(
            delete(CitationRecord).where(CitationRecord.application_id == application_id)
        ).rowcount or 0
        cr_count = self.db.execute(
            delete(CriterionResultRecord).where(CriterionResultRecord.application_id == application_id)
        ).rowcount or 0
        rep_count = self.db.execute(
            delete(AnalysisReport).where(AnalysisReport.application_id == application_id)
        ).rowcount or 0
        chunk_count = self.db.execute(
            delete(EvidenceChunkRecord).where(EvidenceChunkRecord.application_id == application_id)
        ).rowcount or 0
        self.db.flush()
        return PurgeSummary(
            citations=int(cit_count),
            criterion_results=int(cr_count),
            reports=int(rep_count),
            evidence_chunks=int(chunk_count),
        )

    # -------------------------------------------------------------------------
    # IOpsRepository (processing_jobs, outbox_events, audit_events, heartbeats)
    # -------------------------------------------------------------------------

    def enqueue_processing_job(
        self,
        cv_id: int,
        kind: str,
        *,
        cv_version_id: int | None = None,
        application_id: int | None = None,
        access_epoch: int | None = None,
        idempotency_key: str | None = None,
        event_type: str | None = None,
        event_payload: dict[str, Any] | None = None,
    ) -> tuple[ProcessingJob, OutboxEvent | None]:
        if idempotency_key:
            existing = self.db.scalar(
                select(ProcessingJob).where(ProcessingJob.idempotency_key == idempotency_key)
            )
            if existing is not None:
                return existing, None

        resolved_cv_version_id = cv_version_id
        if resolved_cv_version_id is None:
            latest_ver = self.get_latest_cv_version(cv_id)
            resolved_cv_version_id = latest_ver.id if latest_ver else None

        job = ProcessingJob(
            cv_id=cv_id,
            cv_version_id=resolved_cv_version_id,
            application_id=application_id,
            kind=kind,
            state="queued",
            access_epoch=access_epoch,
            attempts=0,
            idempotency_key=idempotency_key,
            next_run=0.0,
            error="",
        )
        self.db.add(job)
        self.db.flush()

        # Outbox payload contains opaque identifiers only (never CV text or PII — G3 DB §3.16)
        payload = dict(event_payload) if event_payload is not None else {
            "job_id": job.id,
            "kind": kind,
            "cv_id": cv_id,
            "cv_version_id": resolved_cv_version_id,
            "application_id": application_id,
            "access_epoch": access_epoch,
        }
        if "job_id" not in payload:
            payload["job_id"] = job.id

        outbox = OutboxEvent(
            job_id=job.id,
            event_type=event_type or f"job.{kind}.queued",
            payload=payload,
            attempts=0,
            next_attempt_at=_utcnow(),
        )
        self.db.add(outbox)
        self.db.flush()
        return job, outbox

    def get_processing_job(self, job_id: int) -> ProcessingJob | None:
        return self.db.get(ProcessingJob, job_id)

    def get_latest_job_for_cv(self, cv_id: int, *, kind: str | None = None) -> ProcessingJob | None:
        stmt = select(ProcessingJob).where(ProcessingJob.cv_id == cv_id)
        if kind is not None:
            stmt = stmt.where(ProcessingJob.kind == kind)
        stmt = stmt.order_by(ProcessingJob.id.desc()).limit(1)
        return self.db.scalar(stmt)

    def get_latest_job_for_application(
        self,
        application_id: int,
        *,
        kind: str | None = None,
    ) -> ProcessingJob | None:
        stmt = select(ProcessingJob).where(ProcessingJob.application_id == application_id)
        if kind is not None:
            stmt = stmt.where(ProcessingJob.kind == kind)
        stmt = stmt.order_by(ProcessingJob.id.desc()).limit(1)
        return self.db.scalar(stmt)

    def list_processing_jobs(self, limit: int = 100) -> list[ProcessingJob]:
        return list(
            self.db.scalars(
                select(ProcessingJob).order_by(ProcessingJob.id.desc()).limit(limit)
            )
        )

    def count_processing_jobs_by_status(self) -> JobStatusCounts:
        rows = self.db.execute(
            select(ProcessingJob.state, func.count(ProcessingJob.id)).group_by(ProcessingJob.state)
        ).all()
        counts = {str(state): int(cnt) for state, cnt in rows}
        known = {"queued", "running", "succeeded", "done", "failed", "cancelled"}
        return JobStatusCounts(
            queued=counts.get("queued", 0),
            running=counts.get("running", 0),
            succeeded=counts.get("succeeded", 0),
            done=counts.get("done", 0),
            failed=counts.get("failed", 0),
            cancelled=counts.get("cancelled", 0),
            extra={k: v for k, v in counts.items() if k not in known},
        )

    def claim_processing_job(
        self,
        job_id: int | None = None,
        *,
        lease_seconds: int = 120,
    ) -> ProcessingJob | None:
        """Claim a queued job or reclaim an expired-lease running job with a fencing token (A-02)."""
        now = _utcnow()
        now_ts = time.time()

        if job_id is not None:
            stmt = select(ProcessingJob).where(ProcessingJob.id == job_id)
            if self._is_postgres():
                stmt = stmt.with_for_update(skip_locked=True)
            job = self.db.scalar(stmt)
            if job is None:
                return None
            lease_exp = _as_utc(job.lease_until)
            eligible = (
                (job.state == "queued" and (job.next_run or 0.0) <= now_ts)
                or (job.state == "running" and lease_exp is not None and lease_exp <= now)
            )
            if not eligible:
                return None
        else:
            stmt = (
                select(ProcessingJob)
                .where(
                    or_(
                        and_(ProcessingJob.state == "queued", ProcessingJob.next_run <= now_ts),
                        and_(
                            ProcessingJob.state == "running",
                            ProcessingJob.lease_until.is_not(None),
                            ProcessingJob.lease_until <= now,
                        ),
                    )
                )
                .order_by(ProcessingJob.id.asc())
                .limit(1)
            )
            if self._is_postgres():
                stmt = stmt.with_for_update(skip_locked=True)
            job = self.db.scalar(stmt)
            if job is None:
                return None

        job.state = "running"
        job.lease_token = uuid4().hex
        job.lease_until = now + timedelta(seconds=max(5, lease_seconds))
        job.attempts = (job.attempts or 0) + 1
        self.db.flush()
        return job

    def renew_job_lease(
        self,
        job_id: int,
        lease_token: str,
        *,
        lease_seconds: int = 120,
    ) -> bool:
        job = self.db.get(ProcessingJob, job_id)
        if job is None or job.state != "running" or job.lease_token != lease_token:
            return False
        job.lease_until = _utcnow() + timedelta(seconds=max(5, lease_seconds))
        self.db.flush()
        return True

    def complete_processing_job(
        self,
        job_id: int,
        lease_token: str,
        *,
        status: str = "succeeded",
        error_code: str = "",
    ) -> bool:
        job = self.db.get(ProcessingJob, job_id)
        if job is None or job.lease_token != lease_token:
            return False
        job.state = status
        job.error = error_code[:120] if error_code else ""
        job.lease_until = None
        job.finished_at = _utcnow()
        self.db.flush()
        return True

    def fail_or_requeue_processing_job(
        self,
        job_id: int,
        lease_token: str,
        *,
        error_code: str,
        max_attempts: int = 5,
        retry_delay_seconds: float | None = None,
    ) -> ProcessingJob | None:
        job = self.db.get(ProcessingJob, job_id)
        if job is None or job.lease_token != lease_token:
            return None

        now = _utcnow()
        job.error = (error_code or "WorkerError")[:120]
        job.lease_until = None
        job.lease_token = None

        is_purge = job.kind in ("purge", "purge_scope", "purge_file")
        if is_purge or (job.attempts or 0) < max_attempts:
            delay = (
                float(retry_delay_seconds)
                if retry_delay_seconds is not None
                else float(min(60, 2 ** min(job.attempts or 1, 6)))
            )
            job.state = "queued"
            job.next_run = time.time() + delay
            self.db.add(
                OutboxEvent(
                    job_id=job.id,
                    event_type=f"job.{job.kind}.retry",
                    payload={
                        "job_id": job.id,
                        "kind": job.kind,
                        "cv_id": job.cv_id,
                        "cv_version_id": job.cv_version_id,
                        "application_id": job.application_id,
                        "access_epoch": job.access_epoch,
                    },
                    attempts=0,
                    next_attempt_at=now + timedelta(seconds=delay),
                )
            )
        else:
            job.state = "failed"
            job.finished_at = now

        self.db.flush()
        return job

    def retry_failed_job(self, job_id: int) -> ProcessingJob | None:
        job = self.db.get(ProcessingJob, job_id)
        if job is None or job.state != "failed":
            return None
        job.state = "queued"
        job.attempts = 0
        job.next_run = 0.0
        job.error = ""
        job.lease_until = None
        job.lease_token = None
        job.finished_at = None
        self.db.add(
            OutboxEvent(
                job_id=job.id,
                event_type=f"job.{job.kind}.manual_retry",
                payload={
                    "job_id": job.id,
                    "kind": job.kind,
                    "cv_id": job.cv_id,
                    "cv_version_id": job.cv_version_id,
                    "application_id": job.application_id,
                    "access_epoch": job.access_epoch,
                },
                attempts=0,
                next_attempt_at=_utcnow(),
            )
        )
        self.db.flush()
        return job

    def claim_pending_outbox_events(self, limit: int = 50) -> list[OutboxEvent]:
        now = _utcnow()
        stmt = (
            select(OutboxEvent)
            .where(
                OutboxEvent.published_at.is_(None),
                OutboxEvent.next_attempt_at <= now,
            )
            .order_by(OutboxEvent.next_attempt_at.asc(), OutboxEvent.id.asc())
            .limit(limit)
        )
        if self._is_postgres():
            stmt = stmt.with_for_update(skip_locked=True)
        return list(self.db.scalars(stmt))

    def mark_outbox_published(self, event_id: int) -> bool:
        evt = self.db.get(OutboxEvent, event_id)
        if evt is None:
            return False
        evt.published_at = _utcnow()
        self.db.flush()
        return True

    def mark_outbox_failed(self, event_id: int, *, retry_delay_seconds: float = 5.0) -> bool:
        evt = self.db.get(OutboxEvent, event_id)
        if evt is None:
            return False
        evt.attempts = (evt.attempts or 0) + 1
        backoff = min(60.0, retry_delay_seconds * (2 ** min(evt.attempts - 1, 4)))
        evt.next_attempt_at = _utcnow() + timedelta(seconds=backoff)
        self.db.flush()
        return True

    def count_pending_outbox_events(self) -> int:
        return int(
            self.db.scalar(
                select(func.count(OutboxEvent.id)).where(OutboxEvent.published_at.is_(None))
            )
            or 0
        )

    def record_audit(
        self,
        actor_id: int | None,
        action: str,
        *,
        org_id: int | None = None,
        outcome: str = "allowed",
        resource_ref: str | None = None,
        request_id: str | None = None,
    ) -> Audit:
        """Append-only audit event recording (identifiers & redacted metadata only)."""
        resolved_org = org_id
        if resolved_org is None and actor_id is not None:
            resolved_org = self.get_primary_org_id(actor_id)
        row = Audit(
            actor_id=actor_id,
            org_id=resolved_org,
            action=action[:255],
            outcome=outcome,
            resource_ref=resource_ref[:120] if resource_ref else None,
            request_id=request_id or uuid4().hex[:16],
        )
        self.db.add(row)
        self.db.flush()
        return row

    def list_audit_events(self, limit: int = 100, *, org_id: int | None = None) -> list[Audit]:
        stmt = select(Audit)
        if org_id is not None:
            stmt = stmt.where(Audit.org_id == org_id)
        stmt = stmt.order_by(Audit.id.desc()).limit(limit)
        return list(self.db.scalars(stmt))

    def record_worker_heartbeat(self, worker_id: str, status: str = "running") -> WorkerHeartbeat:
        hb = WorkerHeartbeat(
            worker_id=worker_id,
            status=status,
            last_seen=_utcnow(),
        )
        merged = self.db.merge(hb)
        self.db.flush()
        return merged

    def list_worker_heartbeats(self) -> list[WorkerHeartbeat]:
        return list(
            self.db.scalars(
                select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_seen.desc())
            )
        )

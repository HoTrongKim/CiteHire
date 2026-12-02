"""Application Submission (index), Withdrawal (purge_scope), Human Review State Machine & PII Access Service.

Covers FR-05, FR-11, FR-12, FR-13, S-01, S-03, RT-02, RT-03, RT-08.
INVARIANT (C-02): Depends ONLY on Python stdlib, `domain.*`, and `application.*` — zero framework/ORM imports.
"""
from __future__ import annotations

from typing import Any, Callable

from application.auth_service import (
    AuthService,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableEntityError,
    audit_safe,
    commit_safe,
)
from domain.policies import PIIRedactor
from domain.repositories import IRepositoryUnitOfWork

VALID_STATUSES = frozenset({"submitted", "in_review", "shortlisted", "hired", "rejected", "withdrawn"})
TERMINAL_STATUSES = frozenset({"hired", "rejected", "withdrawn"})

# Non-terminal same-state updates allow HR to append review notes while keeping the current stage.
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "submitted": frozenset({"in_review", "shortlisted", "rejected"}),
    "in_review": frozenset({"in_review", "shortlisted", "hired", "rejected"}),
    "shortlisted": frozenset({"shortlisted", "in_review", "hired", "rejected"}),
    "hired": frozenset(),
    "rejected": frozenset(),
    "withdrawn": frozenset(),
}

_LEGACY_STATE_MAP = {
    "reviewing": "in_review",
    "interview": "shortlisted",
    "accepted": "hired",
}


class ReviewService:
    """Orchestrates candidate applications, withdrawal revocation, human review transitions, and PII views."""

    def __init__(
        self,
        repo: IRepositoryUnitOfWork,
        auth: AuthService,
        *,
        invalidate_application_cache: Callable[[int], None] | None = None,
    ) -> None:
        self._repo = repo
        self._auth = auth
        self._invalidate_application_cache = invalidate_application_cache

    def require_authorized_application(
        self,
        user: Any,
        application_id: int,
        *,
        for_update: bool = False,
        request_id: str | None = None,
    ) -> tuple[Any, Any, Any]:
        self._auth.require_role(user, "recruiter", request_id=request_id)
        row = self._repo.get_authorized_application(user, application_id, for_update=for_update)
        if row is None:
            audit_safe(
                self._repo,
                user.id,
                f"denied access to application {application_id}",
                outcome="denied",
                resource_ref=f"app:{application_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise NotFoundError("Application unavailable")
        return row

    def apply(
        self,
        user: Any,
        *,
        job_id: int,
        cv_id: int,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """FR-05 / RT-03: Pin cv_version_id & jd_revision_id and enqueue application-scoped `index` job."""
        self._auth.require_role(user, "candidate", request_id=request_id)
        job = self._repo.get_job(job_id)
        cv = self._repo.get_cv(cv_id)
        job_status = (job.status if job else None) or ("open" if (job and job.active) else "closed")
        if (
            job is None
            or not job.active
            or job_status != "open"
            or cv is None
            or not cv.active
            or cv.owner_id != user.id
        ):
            raise NotFoundError("Job or CV not found")

        if self._repo.get_application_for_job_and_candidate(job.id, user.id, active_only=True) is not None:
            raise ConflictError("Already applied")

        pinned_jd_rev_id = job.active_jd_version_id
        if pinned_jd_rev_id is None:
            latest_rev = self._repo.get_latest_revision(job.id)
            pinned_jd_rev_id = latest_rev.id if latest_rev else None

        latest_cv_ver = self._repo.get_latest_cv_version(cv.id)
        pinned_cv_ver_id = latest_cv_ver.id if latest_cv_ver else None
        org_id = job.org_id if job.org_id is not None else self._repo.get_primary_org_id(job.owner_id)

        application = self._repo.create_application(
            org_id=org_id,
            job_id=job.id,
            jd_version_id=pinned_jd_rev_id,
            candidate_id=user.id,
            cv_id=cv.id,
            cv_version_id=pinned_cv_ver_id,
        )
        index_job, _ = self._repo.enqueue_processing_job(
            cv.id,
            "index",
            cv_version_id=application.cv_version_id,
            application_id=application.id,
            access_epoch=application.access_epoch or 1,
            idempotency_key=f"index:app:{application.id}:ep:{application.access_epoch or 1}",
        )
        audit_safe(
            self._repo,
            user.id,
            "apply to job",
            org_id=org_id,
            resource_ref=f"app:{application.id}",
            request_id=request_id,
        )
        try:
            self._repo.commit()
        except Exception as exc:
            try:
                self._repo.rollback()
            except Exception:
                pass
            if "unique" in str(exc).lower() or "integrity" in type(exc).__name__.lower():
                raise ConflictError("Already applied") from exc
            raise

        return {
            "id": application.id,
            "jd_revision_id": application.jd_revision_id,
            "cv_version_id": application.cv_version_id,
            "job_id": index_job.id,
        }

    def withdraw_application(
        self,
        user: Any,
        application_id: int,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """FR-12 / S-03 / RT-08: Atomically revoke application, purge DB RAG rows, enqueue purge_scope."""
        self._auth.require_role(user, "candidate", request_id=request_id)
        application = self._repo.get_application(application_id)
        if not application or application.candidate_id != user.id:
            audit_safe(
                self._repo,
                user.id,
                f"denied withdraw app {application_id}",
                outcome="denied",
                resource_ref=f"app:{application_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise NotFoundError("Application not found")

        revoked = self._repo.revoke_application(application_id, user.id)
        assert revoked is not None
        self._repo.purge_application_rag_data(revoked.id)
        self._repo.enqueue_processing_job(
            revoked.cv_id,
            "purge_scope",
            cv_version_id=revoked.cv_version_id,
            application_id=revoked.id,
            access_epoch=revoked.access_epoch,
            idempotency_key=f"purge_scope:app:{revoked.id}:ep:{revoked.access_epoch}",
        )
        audit_safe(
            self._repo,
            user.id,
            "withdraw application",
            org_id=revoked.org_id,
            resource_ref=f"app:{revoked.id}",
            request_id=request_id,
            fail_closed=True,
        )
        commit_safe(self._repo, fail_closed_audit=True)

        if self._invalidate_application_cache is not None:
            try:
                self._invalidate_application_cache(revoked.id)
            except Exception:
                pass
        return {"message": "Withdrawn", "access_epoch": revoked.access_epoch}

    def list_applications(self, user: Any) -> list[dict[str, Any]]:
        if user.role == "candidate":
            rows = self._repo.list_applications_for_candidate(user.id)
        elif user.role == "recruiter":
            rows = self._repo.list_applications_for_recruiter(user)
        else:
            raise ForbiddenError("Access denied")
        return [
            {
                "id": a.id,
                "job_id": a.job_id,
                "job": j.title,
                "cv": c.filename if c.active else "Deleted",
                "cv_active": c.active,
                "cv_version_id": a.cv_version_id,
                "status": a.status,
                "revoked": a.revoked_at is not None,
                "jd_revision_id": a.jd_revision_id,
            }
            for a, j, c in rows
        ]

    def update_status(
        self,
        user: Any,
        application_id: int,
        *,
        status: str,
        note: str = "",
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """FR-11 / RT-02: Enforce deterministic Human Review State Machine transitions."""
        self._auth.require_role(user, "recruiter", request_id=request_id)
        application = self._repo.get_application(application_id)
        job = self._repo.get_job(application.job_id) if application else None
        if (
            application is None
            or job is None
            or application.revoked_at is not None
            or not self._repo.user_can_access_job(user, job.id)
        ):
            audit_safe(
                self._repo,
                user.id,
                f"denied status update app {application_id}",
                outcome="denied",
                resource_ref=f"app:{application_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise NotFoundError("Application not found")

        target_status = (status or "").strip().lower()
        if target_status not in VALID_STATUSES:
            raise UnprocessableEntityError("Invalid status")

        current_status = _LEGACY_STATE_MAP.get(application.status, application.status)
        if current_status in TERMINAL_STATUSES:
            raise ConflictError(f"Application is in terminal state '{current_status}'")
        allowed_next = ALLOWED_TRANSITIONS.get(current_status, frozenset())
        if target_status not in allowed_next:
            raise ConflictError(f"Invalid transition from '{current_status}' to '{target_status}'")

        safe_note = PIIRedactor.redact_text((note or "").strip())
        self._repo.update_application_status(application_id, user.id, target_status, safe_note)
        audit_safe(
            self._repo,
            user.id,
            f"update application {application_id} to {target_status}",
            org_id=application.org_id,
            resource_ref=f"app:{application_id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {"message": "Updated", "status": target_status}

    def review_history(
        self,
        user: Any,
        application_id: int,
        *,
        request_id: str | None = None,
    ) -> list[dict[str, Any]]:
        application = self._repo.get_application(application_id)
        if application is None:
            raise NotFoundError("Application not found")
        if user.role == "candidate":
            if application.candidate_id != user.id:
                audit_safe(
                    self._repo,
                    user.id,
                    f"denied history app {application_id}",
                    outcome="denied",
                    resource_ref=f"app:{application_id}",
                    request_id=request_id,
                    fail_closed=True,
                )
                commit_safe(self._repo, fail_closed_audit=True)
                raise NotFoundError("Application not found")
        else:
            self.require_authorized_application(user, application_id, request_id=request_id)

        return [
            {"status": r.status, "note": r.note, "time": r.created_at}
            for r in self._repo.list_application_history(application_id)
        ]

    def view_candidate(
        self,
        user: Any,
        application_id: int,
        *,
        reveal: bool = False,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        application, _, _ = self.require_authorized_application(
            user,
            application_id,
            request_id=request_id,
        )
        person = self._repo.get_user(application.candidate_id)
        if person is None:
            raise NotFoundError("Candidate not found")

        audit_safe(
            self._repo,
            user.id,
            f"view profile ({'full' if reveal else 'masked'}) for application {application_id}",
            org_id=application.org_id,
            resource_ref=f"app:{application_id}",
            request_id=request_id,
            fail_closed=True,
        )
        commit_safe(self._repo, fail_closed_audit=True)
        return {
            "name": person.name,
            "email": person.email if reveal else PIIRedactor.mask_email(person.email),
            "phone": person.phone if reveal else PIIRedactor.mask_phone(person.phone),
            "profile_summary": person.profile_summary,
            "masked": not reveal,
        }

    def resolve_download(
        self,
        user: Any,
        application_id: int,
        *,
        request_id: str | None = None,
    ) -> tuple[str, str]:
        application, cv, _ = self.require_authorized_application(
            user,
            application_id,
            request_id=request_id,
        )
        file_path = cv.path
        if application.cv_version_id is not None:
            cv_ver = self._repo.get_cv_version(application.cv_version_id)
            if cv_ver is not None and cv_ver.object_key:
                file_path = cv_ver.object_key

        audit_safe(
            self._repo,
            user.id,
            f"download CV {cv.id}",
            org_id=application.org_id,
            resource_ref=f"cv:{cv.id}",
            request_id=request_id,
            fail_closed=True,
        )
        commit_safe(self._repo, fail_closed_audit=True)
        return file_path, cv.filename

"""Job Description, Org-Scoped Management, and Criteria Normalization Service (FR-02, FR-06).

INVARIANT (C-02): Depends ONLY on Python stdlib, `domain.*`, and `application.*` — zero framework/ORM imports.
"""
from __future__ import annotations

from typing import Any

from application.auth_service import (
    AuthService,
    NotFoundError,
    UnprocessableEntityError,
    ValidationError,
    audit_safe,
    commit_safe,
)
from application.criteria_service import normalize_jd_criteria
from domain.repositories import IRepositoryUnitOfWork

ALLOWED_JOB_STATUSES = ("draft", "open", "closed")


class JobService:
    """Use cases for job catalog listing, org-scoped CRUD, JD versioning, and criteria preview."""

    def __init__(self, repo: IRepositoryUnitOfWork, auth: AuthService) -> None:
        self._repo = repo
        self._auth = auth

    def _serialize_criteria(self, revision_id: int | None) -> list[dict[str, Any]]:
        if not revision_id:
            return []
        rows = self._repo.get_criteria_for_revision(revision_id)
        return [
            {
                "id": c.id,
                "ordinal": c.ordinal,
                "kind": c.kind,
                "requirement": c.requirement,
                "required": c.required,
            }
            for c in rows
        ]

    def _resolve_active_revision(self, job: Any) -> Any | None:
        revisions = self._repo.list_revisions(job.id)
        if job.active_jd_version_id is not None:
            for rev in revisions:
                if rev.id == job.active_jd_version_id:
                    return rev
        return revisions[0] if revisions else self._repo.get_latest_revision(job.id)

    def _serialize_job(self, job: Any) -> dict[str, Any]:
        active_rev = self._resolve_active_revision(job)
        active_rev_id = active_rev.id if active_rev else None
        active_ver_no = active_rev.version_no if active_rev else None
        status = job.status or ("open" if job.active else "closed")
        return {
            "id": job.id,
            "org_id": job.org_id,
            "title": job.title,
            "description": job.description,
            "owner_id": job.owner_id,
            "status": status,
            "active_revision": active_rev_id,
            "active_version_no": active_ver_no,
            "criteria": self._serialize_criteria(active_rev_id),
        }

    def list_jobs(self, user: Any | None = None, *, include_drafts: bool = False) -> list[dict[str, Any]]:
        if include_drafts and user is not None and user.role in ("recruiter", "org_admin"):
            memberships = self._repo.get_active_memberships(user.id)
            seen_ids: set[int] = set()
            org_jobs: list[Any] = []
            for m in memberships:
                for job in self._repo.list_org_jobs(m.org_id):
                    if job.id not in seen_ids:
                        seen_ids.add(job.id)
                        org_jobs.append(job)
            if org_jobs:
                return [self._serialize_job(j) for j in org_jobs]
        jobs = self._repo.list_open_jobs()
        return [self._serialize_job(j) for j in jobs]

    def preview_criteria(
        self,
        user: Any,
        description: str,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._auth.require_role(user, "recruiter", request_id=request_id)
        try:
            specs = normalize_jd_criteria(description)
        except ValueError as exc:
            raise UnprocessableEntityError(str(exc)) from exc
        return {
            "criteria": [
                {
                    "ordinal": s.ordinal,
                    "kind": s.kind,
                    "requirement": s.requirement,
                    "required": s.required,
                }
                for s in specs
            ]
        }

    def create_job(
        self,
        user: Any,
        *,
        title: str,
        description: str,
        explicit_criteria: list[dict[str, Any]] | None = None,
        status: str | None = "open",
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._auth.require_role(user, "recruiter", request_id=request_id)
        clean_title = (title or "").strip()
        clean_desc = (description or "").strip()
        if not clean_title or not clean_desc:
            raise ValidationError("Title and description are required")

        resolved_status = (status or "open").strip().lower()
        if resolved_status not in ALLOWED_JOB_STATUSES:
            raise UnprocessableEntityError("Invalid job status; must be draft, open, or closed")

        try:
            specs = normalize_jd_criteria(clean_desc, explicit_criteria)
        except ValueError as exc:
            raise UnprocessableEntityError(str(exc)) from exc

        criteria_dicts = [
            {
                "ordinal": s.ordinal,
                "kind": s.kind,
                "requirement": s.requirement,
                "required": s.required,
            }
            for s in specs
        ]
        org_id = self._repo.get_primary_org_id(user.id)
        job, rev = self._repo.create_job_with_version(
            user.id,
            org_id,
            clean_title,
            clean_desc,
            criteria_dicts,
            status=resolved_status,
        )
        audit_safe(
            self._repo,
            user.id,
            "create job",
            org_id=org_id,
            resource_ref=f"job:{job.id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {
            "id": job.id,
            "org_id": job.org_id,
            "status": job.status,
            "revision_id": rev.id,
            "version_no": rev.version_no,
        }

    def update_job(
        self,
        user: Any,
        job_id: int,
        *,
        title: str,
        description: str,
        explicit_criteria: list[dict[str, Any]] | None = None,
        status: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._auth.require_role(user, "recruiter", request_id=request_id)
        job = self._repo.get_job(job_id)
        if not job or not self._repo.user_can_access_job(user, job.id):
            audit_safe(
                self._repo,
                user.id,
                f"denied update job {job_id}",
                outcome="denied",
                resource_ref=f"job:{job_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise NotFoundError("Job not found")

        clean_title = (title or "").strip()
        clean_desc = (description or "").strip()
        if not clean_title or not clean_desc:
            raise ValidationError("Title and description are required")

        resolved_status: str | None = None
        if status is not None:
            resolved_status = status.strip().lower()
            if resolved_status not in ALLOWED_JOB_STATUSES:
                raise UnprocessableEntityError("Invalid job status; must be draft, open, or closed")

        try:
            specs = normalize_jd_criteria(clean_desc, explicit_criteria)
        except ValueError as exc:
            raise UnprocessableEntityError(str(exc)) from exc

        criteria_dicts = [
            {
                "ordinal": s.ordinal,
                "kind": s.kind,
                "requirement": s.requirement,
                "required": s.required,
            }
            for s in specs
        ]
        job, rev = self._repo.update_job_with_version(
            job.id,
            user.id,
            clean_title,
            clean_desc,
            criteria_dicts,
            status=resolved_status,
        )
        audit_safe(
            self._repo,
            user.id,
            "update job",
            org_id=job.org_id,
            resource_ref=f"job:{job.id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {
            "message": "Updated",
            "revision_id": rev.id,
            "version_no": rev.version_no,
            "status": job.status,
        }

    def close_job(
        self,
        user: Any,
        job_id: int,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._auth.require_role(user, "recruiter", request_id=request_id)
        job = self._repo.get_job(job_id)
        if not job or not self._repo.user_can_access_job(user, job.id):
            audit_safe(
                self._repo,
                user.id,
                f"denied close job {job_id}",
                outcome="denied",
                resource_ref=f"job:{job_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise NotFoundError("Job not found")

        self._repo.close_job(job.id)
        audit_safe(
            self._repo,
            user.id,
            "close job",
            org_id=job.org_id,
            resource_ref=f"job:{job.id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {"message": "Closed"}

    def reopen_job(
        self,
        user: Any,
        job_id: int,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._auth.require_role(user, "recruiter", request_id=request_id)
        job = self._repo.get_job(job_id)
        if not job or not self._repo.user_can_access_job(user, job.id):
            audit_safe(
                self._repo,
                user.id,
                f"denied reopen job {job_id}",
                outcome="denied",
                resource_ref=f"job:{job_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise NotFoundError("Job not found")

        self._repo.reopen_job(job.id)
        audit_safe(
            self._repo,
            user.id,
            "reopen job",
            org_id=job.org_id,
            resource_ref=f"job:{job.id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {"message": "Reopened", "status": "open"}

    def list_versions(
        self,
        user: Any,
        job_id: int,
        *,
        request_id: str | None = None,
    ) -> list[dict[str, Any]]:
        self._auth.require_role(user, "recruiter", request_id=request_id)
        job = self._repo.get_job(job_id)
        if not job or not self._repo.user_can_access_job(user, job.id):
            raise NotFoundError("Job not found")
        return [
            {
                "version": r.id,
                "version_no": r.version_no,
                "title": r.title,
                "description": r.description,
                "criteria": self._serialize_criteria(r.id),
            }
            for r in self._repo.list_revisions(job.id)
        ]

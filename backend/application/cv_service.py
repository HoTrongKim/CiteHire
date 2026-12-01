"""CV Upload (extract), Listing, Deletion/Revocation (purge_scope + purge_file), and Job Status Service.

Covers FR-03, FR-04, FR-10, FR-12, S-03, RT-03, RT-08.
INVARIANT (C-02): Depends ONLY on Python stdlib, `domain.*`, and `application.*` — zero framework/ORM imports.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from application.auth_service import (
    AuthService,
    NotFoundError,
    UnprocessableEntityError,
    ValidationError,
    audit_safe,
    commit_safe,
)
from domain.ports import IFileStorage
from domain.repositories import IRepositoryUnitOfWork


class CVService:
    """Orchestrates CV upload (extract only), candidate CV listing, revocation+purge deletion, and job inspection."""

    def __init__(
        self,
        repo: IRepositoryUnitOfWork,
        file_storage: IFileStorage,
        auth: AuthService,
        *,
        invalidate_cv_cache: Callable[[int], None] | None = None,
    ) -> None:
        self._repo = repo
        self._file_storage = file_storage
        self._auth = auth
        self._invalidate_cv_cache = invalidate_cv_cache

    def upload_cv(
        self,
        user: Any,
        *,
        filename: str,
        content: bytes,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._auth.require_role(user, "candidate", request_id=request_id)
        try:
            stored_path, sha256, mime_type, size_bytes = self._file_storage.validate_and_store(
                filename or "",
                content,
            )
        except ValueError as exc:
            raise UnprocessableEntityError(str(exc)) from exc

        safe_name = Path(filename or "cv").name
        try:
            cv, cv_version = self._repo.create_cv_with_version(
                user.id,
                safe_name,
                stored_path,
                sha256,
                mime_type,
                size_bytes,
            )
            extract_job, _ = self._repo.enqueue_processing_job(
                cv.id,
                "extract",
                cv_version_id=cv_version.id,
                idempotency_key=f"extract:cvv:{cv_version.id}",
            )
            audit_safe(
                self._repo,
                user.id,
                "upload CV",
                resource_ref=f"cv:{cv.id}",
                request_id=request_id,
            )
            self._repo.commit()
        except Exception as exc:
            try:
                self._repo.rollback()
            except Exception:
                pass
            self._file_storage.delete(stored_path)
            raise ValidationError("Could not save CV") from exc

        return {
            "id": cv.id,
            "cv_version_id": cv_version.id,
            "version_no": cv_version.version_no,
            "filename": cv.filename,
            "job_id": extract_job.id,
            "sha256": sha256[:12],
            "status": extract_job.state,
        }

    def upload_cv_version(
        self,
        user: Any,
        cv_id: int,
        *,
        filename: str,
        content: bytes,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self._auth.require_role(user, "candidate", request_id=request_id)
        cv = self._repo.get_cv(cv_id)
        if not cv or not cv.active or cv.owner_id != user.id:
            audit_safe(
                self._repo,
                user.id,
                f"denied upload CV version {cv_id}",
                outcome="denied",
                resource_ref=f"cv:{cv_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise NotFoundError("CV not found")

        try:
            stored_path, sha256, mime_type, size_bytes = self._file_storage.validate_and_store(
                filename or "",
                content,
            )
        except ValueError as exc:
            raise UnprocessableEntityError(str(exc)) from exc

        safe_name = Path(filename or "cv").name
        try:
            cv, cv_version = self._repo.add_cv_version(
                cv.id,
                user.id,
                safe_name,
                stored_path,
                sha256,
                mime_type,
                size_bytes,
            )
            extract_job, _ = self._repo.enqueue_processing_job(
                cv.id,
                "extract",
                cv_version_id=cv_version.id,
                idempotency_key=f"extract:cvv:{cv_version.id}",
            )
            audit_safe(
                self._repo,
                user.id,
                "upload CV version",
                resource_ref=f"cv:{cv.id}",
                request_id=request_id,
            )
            self._repo.commit()
        except Exception as exc:
            try:
                self._repo.rollback()
            except Exception:
                pass
            self._file_storage.delete(stored_path)
            raise ValidationError("Could not save CV version") from exc

        return {
            "id": cv.id,
            "cv_version_id": cv_version.id,
            "version_no": cv_version.version_no,
            "filename": safe_name,
            "job_id": extract_job.id,
            "sha256": sha256[:12],
            "status": extract_job.state,
        }

    def list_cv_versions(
        self,
        user: Any,
        cv_id: int,
        *,
        request_id: str | None = None,
    ) -> list[dict[str, Any]]:
        cv = self._repo.get_cv(cv_id)
        authorized = (
            cv is not None
            and cv.active
            and (user.role == "admin" or (user.role == "candidate" and cv.owner_id == user.id))
        )
        if not authorized:
            audit_safe(
                self._repo,
                user.id,
                f"denied list CV versions {cv_id}",
                outcome="denied",
                resource_ref=f"cv:{cv_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise NotFoundError("CV not found")

        versions = self._repo.list_cv_versions(cv.id)
        return [
            {
                "id": v.id,
                "cv_id": v.cv_id,
                "version_no": v.version_no,
                "filename": getattr(v, "filename", None) or cv.filename or Path(v.object_key).name,
                "size_bytes": v.size_bytes,
                "sha256": v.sha256,
                "extraction_status": v.extraction_status,
                "created_at": v.created_at,
            }
            for v in versions
        ]

    def list_cvs(self, user: Any, *, request_id: str | None = None) -> list[dict[str, Any]]:
        self._auth.require_role(user, "candidate", request_id=request_id)
        rows = self._repo.list_candidate_cvs(user.id)
        result: list[dict[str, Any]] = []
        for cv in rows:
            latest_ver = self._repo.get_latest_cv_version(cv.id)
            latest_index = self._repo.get_latest_job_for_cv(cv.id, kind="index")
            latest_extract = self._repo.get_latest_job_for_cv(cv.id, kind="extract")
            latest_any = latest_index or latest_extract or self._repo.get_latest_job_for_cv(cv.id)
            result.append(
                {
                    "id": cv.id,
                    "cv_version_id": latest_ver.id if latest_ver else None,
                    "version_no": latest_ver.version_no if latest_ver else 1,
                    "filename": cv.filename,
                    "size_bytes": cv.size_bytes,
                    "extraction_status": latest_ver.extraction_status if latest_ver else "pending",
                    "index_status": latest_index.state if latest_index else (latest_extract.state if latest_extract else None),
                    "job_id": latest_any.id if latest_any else None,
                }
            )
        return result

    def delete_cv(
        self,
        user: Any,
        cv_id: int,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """FR-12 / S-03 / RT-08: Revocation-first in 1 transaction, followed by async purge_scope & purge_file."""
        cv = self._repo.get_cv(cv_id)
        if not cv or not cv.active or (user.role != "admin" and cv.owner_id != user.id):
            audit_safe(
                self._repo,
                user.id,
                f"denied delete CV {cv_id}",
                outcome="denied",
                resource_ref=f"cv:{cv_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise NotFoundError("CV not found")

        cv, apps = self._repo.mark_cv_deleted(cv.id)
        for app_row in apps:
            self._repo.purge_application_rag_data(app_row.id)
            self._repo.enqueue_processing_job(
                cv.id,
                "purge_scope",
                cv_version_id=app_row.cv_version_id,
                application_id=app_row.id,
                access_epoch=app_row.access_epoch,
                idempotency_key=f"purge_scope:app:{app_row.id}:ep:{app_row.access_epoch}",
            )

        latest_ver = self._repo.get_latest_cv_version(cv.id)
        self._repo.enqueue_processing_job(
            cv.id,
            "purge_file",
            cv_version_id=latest_ver.id if latest_ver else None,
            idempotency_key=f"purge_file:cv:{cv.id}:v:{latest_ver.id if latest_ver else 0}",
        )
        audit_safe(
            self._repo,
            user.id,
            "delete CV and revoke access",
            resource_ref=f"cv:{cv.id}",
            request_id=request_id,
            fail_closed=True,
        )
        commit_safe(self._repo, fail_closed_audit=True)

        if self._invalidate_cv_cache is not None:
            try:
                self._invalidate_cv_cache(cv.id)
            except Exception:
                pass
        return {"message": "Deleted"}

    def get_processing_job(
        self,
        user: Any,
        job_id: int,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """FR-10: Inspect async processing job status for owning candidate, authorized org recruiter, or admin."""
        job = self._repo.get_processing_job(job_id)
        if job is None:
            raise NotFoundError("Processing job not found")

        authorized = False
        if user.role == "admin":
            authorized = True
        elif user.role == "candidate":
            cv = self._repo.get_cv(job.cv_id)
            if cv is not None and cv.owner_id == user.id:
                authorized = True
        elif user.role in ("recruiter", "org_admin") and job.application_id is not None:
            app_row = self._repo.get_application(job.application_id)
            if (
                app_row is not None
                and app_row.revoked_at is None
                and self._repo.user_can_access_job(user, app_row.job_id)
            ):
                authorized = True

        if not authorized:
            audit_safe(
                self._repo,
                user.id,
                f"denied processing job access {job_id}",
                outcome="denied",
                resource_ref=f"job:{job_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            raise NotFoundError("Processing job not found")

        return {
            "id": job.id,
            "cv_id": job.cv_id,
            "cv_version_id": job.cv_version_id,
            "application_id": job.application_id,
            "kind": job.kind,
            "status": job.state,
            "attempts": job.attempts,
            "last_error_code": job.error or "",
            "created_at": job.created_at,
            "finished_at": job.finished_at,
        }

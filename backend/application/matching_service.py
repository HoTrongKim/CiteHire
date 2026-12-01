"""AI Evidence Matching & Report Provenance Application Service (FR-07, FR-08, FR-09, C12, RT-05, S-03).

INVARIANT (C-02): Depends ONLY on Python stdlib, `domain.*`, and `application.*` — zero framework/ORM imports.
"""
from __future__ import annotations

import time
from typing import Any, Callable

from application.auth_service import (
    ConflictError,
    NotFoundError,
    ServiceError,
    audit_safe,
    commit_safe,
)
from application.review_service import ReviewService
from domain.repositories import IRepositoryUnitOfWork
from domain.scope_token import sign_scope_token

DEFAULT_QUESTION = "Đối chiếu các tiêu chí công việc với CV."


class MatchingService:
    """Coordinates pinned-version AI analysis, signed scope tokens (C12), epoch re-verification, and normalized reports."""

    def __init__(
        self,
        repo: IRepositoryUnitOfWork,
        review_service: ReviewService,
        *,
        rag_analyze_fn: Callable[[dict[str, Any], dict[str, str], float], dict[str, Any]] | None = None,
        internal_token: str = "",
        rag_timeout_seconds: float = 15.0,
    ) -> None:
        self._repo = repo
        self._review = review_service
        self._rag_analyze_fn = rag_analyze_fn
        self._internal_token = internal_token.strip()
        self._rag_timeout_seconds = max(1.0, float(rag_timeout_seconds))

    def _resolve_pinned_revision(self, job: Any, application: Any) -> Any | None:
        """FR-02/07/08, RT-05: Always use the JD revision pinned at application time (fallback only if NULL)."""
        revisions = self._repo.list_revisions(job.id)
        if application.jd_revision_id is not None:
            for rev in revisions:
                if rev.id == application.jd_revision_id:
                    return rev
        if job.active_jd_version_id is not None:
            for rev in revisions:
                if rev.id == job.active_jd_version_id:
                    return rev
        return revisions[0] if revisions else self._repo.get_latest_revision(job.id)

    def _resolve_pinned_cv_version_id(self, cv: Any, application: Any) -> int | None:
        if application.cv_version_id is not None:
            return application.cv_version_id
        latest = self._repo.get_latest_cv_version(cv.id)
        return latest.id if latest else None

    def _resolve_tenant_id(self, user: Any, application: Any, job: Any) -> int | None:
        if application.org_id is not None:
            return application.org_id
        if job.org_id is not None:
            return job.org_id
        return self._repo.get_primary_org_id(user.id)

    def _check_index_ready(self, application_id: int, cv_id: int) -> None:
        index_job = self._repo.get_latest_job_for_application(application_id, kind="index")
        if index_job is None:
            index_job = self._repo.get_latest_job_for_cv(cv_id, kind="index")
        if index_job is None or index_job.state not in ("succeeded", "done"):
            raise ConflictError("CV chưa được lập chỉ mục")

    def analyze_application(
        self,
        user: Any,
        application_id: int,
        *,
        question: str = DEFAULT_QUESTION,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        application, cv, job = self._review.require_authorized_application(
            user,
            application_id,
            request_id=request_id,
        )
        self._check_index_ready(application_id, cv.id)

        pinned_rev = self._resolve_pinned_revision(job, application)
        revision_id = pinned_rev.id if pinned_rev is not None else application.jd_revision_id
        jd_text = pinned_rev.description if pinned_rev is not None else job.description
        cv_version_id = self._resolve_pinned_cv_version_id(cv, application)
        criteria_rows = self._repo.get_criteria_for_revision(revision_id)
        criteria_texts = [c.requirement for c in criteria_rows]
        epoch_before = application.access_epoch or 1
        tenant_id = self._resolve_tenant_id(user, application, job)

        # Reuse validated persisted report if pinned revision + access_epoch + question match
        cached = self._repo.find_cached_report(
            application_id,
            jd_text,
            question,
            jd_revision_id=revision_id,
            access_epoch=epoch_before,
        )
        if cached is not None:
            audit_safe(
                self._repo,
                user.id,
                f"reuse analysis for application {application_id}",
                org_id=tenant_id,
                resource_ref=f"app:{application_id}",
                request_id=request_id,
                fail_closed=True,
            )
            commit_safe(self._repo, fail_closed_audit=True)
            cached_result = dict(cached.result or {})
            cached_result.setdefault("cv_id", cv.id)
            cached_result.setdefault("cv_version_id", cv_version_id)
            cached_result.setdefault("jd_revision", revision_id)
            cached_result.setdefault("access_epoch", epoch_before)
            cached_result.setdefault("model_version", cached.model_version or "")
            cached_result.setdefault("prompt_version", cached.prompt_version or "")
            cached_result.setdefault("embedding_version", cached.embedding_version or "")
            cached_result["cached"] = True
            cached_result.setdefault("injection_flagged", False)
            return cached_result

        if self._rag_analyze_fn is None:
            raise ServiceError(503, "Dịch vụ phân tích tạm thời không khả dụng")

        deadline_epoch = time.time() + self._rag_timeout_seconds
        headers: dict[str, str] = {"X-Request-Deadline": f"{deadline_epoch:.3f}"}
        if self._internal_token:
            headers["X-Internal-Token"] = self._internal_token
            headers["X-Scope-Token"] = sign_scope_token(
                {
                    "tenant_id": tenant_id,
                    "application_id": application_id,
                    "cv_id": cv.id,
                    "cv_version_id": cv_version_id,
                    "jd_revision_id": revision_id,
                    "access_epoch": epoch_before,
                },
                self._internal_token,
                ttl_seconds=30,
            )

        rag_payload = {
            "cv": cv.id,
            "jd": jd_text,
            "question": question,
            "criteria": criteria_texts,
            "tenant_id": tenant_id,
            "application_id": application_id,
            "cv_version_id": cv_version_id,
            "jd_revision_id": revision_id,
            "access_epoch": epoch_before,
        }

        try:
            raw_result = self._rag_analyze_fn(rag_payload, headers, self._rag_timeout_seconds)
        except ServiceError as exc:
            audit_safe(
                self._repo,
                user.id,
                f"analysis service returned {exc.status_code} for application {application_id}",
                org_id=tenant_id,
                outcome="failure",
                resource_ref=f"app:{application_id}",
                request_id=request_id,
            )
            self._repo.commit()
            raise

        result: dict[str, Any] = {
            "findings": list(raw_result.get("findings") or []),
            "cv_id": cv.id,
            "cv_version_id": cv_version_id,
            "jd_revision": revision_id,
            "access_epoch": epoch_before,
            "model_version": str(raw_result.get("model_version") or ""),
            "prompt_version": str(raw_result.get("prompt_version") or ""),
            "embedding_version": str(raw_result.get("embedding_version") or ""),
            "cached": bool(raw_result.get("cached", False)),
            "injection_flagged": bool(raw_result.get("injection_flagged", False)),
        }
        if raw_result.get("message"):
            result["message"] = str(raw_result["message"])

        # Final epoch & scope re-authorization with row lock before persisting/returning (RT-05, S-03)
        self._repo.expire_all()
        app_after, _, _ = self._review.require_authorized_application(
            user,
            application_id,
            for_update=True,
            request_id=request_id,
        )
        if (app_after.access_epoch or 1) != epoch_before or app_after.revoked_at is not None:
            raise ConflictError("Quyền truy cập hồ sơ đã thay đổi")
        if app_after.jd_revision_id is not None and revision_id is not None and app_after.jd_revision_id != revision_id:
            raise ConflictError("Phiên bản JD gắn với hồ sơ đã thay đổi")

        is_qa = bool(question.strip() and question.strip() != DEFAULT_QUESTION)
        report_type = "qa" if is_qa else "match"
        if result["injection_flagged"] and not result["findings"]:
            report_status = "refused"
        elif not result["findings"]:
            report_status = "insufficient_evidence"
        else:
            report_status = "validated"

        self._repo.save_analysis_report(
            application_id=application_id,
            requested_by=user.id,
            access_epoch=epoch_before,
            report_type=report_type,
            status=report_status,
            jd_text=jd_text,
            question=question,
            model_version=result["model_version"],
            prompt_version=result["prompt_version"],
            embedding_version=result["embedding_version"],
            summary=result.get("message"),
            result_payload=result,
            jd_version_id=revision_id,
            findings=result["findings"],
        )
        audit_safe(
            self._repo,
            user.id,
            f"analyze application {application_id}",
            org_id=tenant_id,
            resource_ref=f"app:{application_id}",
            request_id=request_id,
            fail_closed=True,
        )
        commit_safe(self._repo, fail_closed_audit=True)
        return result

    def list_reports(
        self,
        user: Any,
        application_id: int,
        *,
        request_id: str | None = None,
    ) -> list[dict[str, Any]]:
        application, _, job = self._review.require_authorized_application(
            user,
            application_id,
            request_id=request_id,
        )
        pinned_rev = self._resolve_pinned_revision(job, application)
        pinned_jd_text = pinned_rev.description if pinned_rev is not None else job.description
        reports = self._repo.list_reports(application_id, jd_text=pinned_jd_text)
        return [
            {
                "id": r.id,
                "question": r.question,
                "result": r.result,
                "report_type": r.report_type,
                "status": r.status,
                "access_epoch": r.access_epoch,
                "model_version": r.model_version,
                "prompt_version": r.prompt_version,
                "embedding_version": r.embedding_version,
                "created_at": r.created_at,
            }
            for r in reports
        ]

    def delete_report(
        self,
        user: Any,
        report_id: int,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        report = self._repo.get_report(report_id)
        if report is None:
            raise NotFoundError("Report not found")
        self._review.require_authorized_application(
            user,
            report.application_id,
            request_id=request_id,
        )
        self._repo.delete_report(report_id)
        audit_safe(
            self._repo,
            user.id,
            "delete report",
            resource_ref=f"report:{report_id}",
            request_id=request_id,
        )
        self._repo.commit()
        return {"deleted": True}

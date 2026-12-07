"""Domain Repository Ports (ABC interfaces — pure Python stdlib only, C-02).

STRICT INVARIANT (C-02): This module MUST NOT import sqlalchemy, fastapi, psycopg,
httpx, redis, pika, or any other infrastructure SDK.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class ChunkRegistrationSpec:
    """Domain input specification for registering scoped evidence chunk provenance."""

    ordinal: int
    content_hash: str
    chunk_id: str | None = None
    page_no: int | None = None
    paragraph_no: int | None = None


@dataclass(frozen=True)
class PurgeSummary:
    """Counts of derived RAG records purged for a revoked application scope."""

    citations: int = 0
    criterion_results: int = 0
    reports: int = 0
    evidence_chunks: int = 0


@dataclass(frozen=True)
class JobStatusCounts:
    """Aggregate processing job counts for admin operational monitoring (FR-14)."""

    queued: int = 0
    running: int = 0
    succeeded: int = 0
    done: int = 0
    failed: int = 0
    cancelled: int = 0
    extra: dict[str, int] = field(default_factory=dict)


class IUserRepository(ABC):
    """Port for identity.users, identity.organizations, and identity.memberships."""

    @abstractmethod
    def get_user(self, user_id: int) -> Any | None:
        ...

    @abstractmethod
    def get_user_by_email(self, email: str) -> Any | None:
        ...

    @abstractmethod
    def get_user_by_google_sub(self, google_sub: str) -> Any | None:
        ...

    @abstractmethod
    def link_google_account(
        self,
        user_id: int,
        google_sub: str,
        avatar_url: str | None = None,
    ) -> Any | None:
        ...

    @abstractmethod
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
    ) -> Any:
        ...

    @abstractmethod
    def update_user_profile(
        self,
        user_id: int,
        *,
        name: str,
        phone: str | None = None,
        profile_summary: str | None = None,
    ) -> Any | None:
        ...

    @abstractmethod
    def set_user_active(self, user_id: int, active: bool) -> Any | None:
        ...

    @abstractmethod
    def list_users(self) -> list[Any]:
        ...

    @abstractmethod
    def create_organization(self, name: str) -> Any:
        ...

    @abstractmethod
    def get_organization(self, org_id: int) -> Any | None:
        ...

    @abstractmethod
    def list_organizations(self) -> list[Any]:
        ...

    @abstractmethod
    def add_or_update_membership(
        self,
        org_id: int,
        user_id: int,
        *,
        role: str = "recruiter",
        status: str = "active",
    ) -> Any:
        ...

    @abstractmethod
    def revoke_membership(self, org_id: int, user_id: int) -> bool:
        ...

    @abstractmethod
    def get_active_memberships(self, user_id: int) -> list[Any]:
        ...

    @abstractmethod
    def get_primary_membership(self, user_id: int) -> Any | None:
        ...

    @abstractmethod
    def get_primary_org_id(self, user_id: int) -> int | None:
        ...

    @abstractmethod
    def is_active_member(self, user_id: int, org_id: int) -> bool:
        ...


class IJobRepository(ABC):
    """Port for recruitment.jobs, recruitment.jd_versions, and recruitment.jd_criteria."""

    @abstractmethod
    def get_job(self, job_id: int) -> Any | None:
        ...

    @abstractmethod
    def list_open_jobs(self) -> list[Any]:
        ...

    @abstractmethod
    def list_org_jobs(self, org_id: int) -> list[Any]:
        ...

    @abstractmethod
    def user_can_access_job(self, user: Any, job_id: int) -> bool:
        ...

    @abstractmethod
    def create_job_with_version(
        self,
        owner_id: int,
        org_id: int | None,
        title: str,
        description: str,
        criteria: list[dict[str, Any]],
        *,
        status: str = "open",
    ) -> tuple[Any, Any]:
        ...

    @abstractmethod
    def update_job_with_version(
        self,
        job_id: int,
        actor_id: int,
        title: str,
        description: str,
        criteria: list[dict[str, Any]],
        *,
        status: str | None = None,
    ) -> tuple[Any, Any]:
        ...

    @abstractmethod
    def close_job(self, job_id: int) -> Any | None:
        ...

    @abstractmethod
    def reopen_job(self, job_id: int) -> Any | None:
        ...

    @abstractmethod
    def get_latest_revision(self, job_id: int) -> Any | None:
        ...

    @abstractmethod
    def list_revisions(self, job_id: int) -> list[Any]:
        ...

    @abstractmethod
    def get_criteria_for_revision(self, revision_id: int | None) -> list[Any]:
        ...


class ICVRepository(ABC):
    """Port for recruitment.cvs and recruitment.cv_versions."""

    @abstractmethod
    def get_cv(self, cv_id: int) -> Any | None:
        ...

    @abstractmethod
    def get_cv_version(self, cv_version_id: int) -> Any | None:
        ...

    @abstractmethod
    def get_latest_cv_version(self, cv_id: int) -> Any | None:
        ...

    @abstractmethod
    def list_candidate_cvs(self, candidate_id: int) -> list[Any]:
        ...

    @abstractmethod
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
    ) -> tuple[Any, Any]:
        ...

    @abstractmethod
    def add_cv_version(
        self,
        cv_id: int,
        owner_id: int,
        filename: str,
        stored_path: str,
        sha256: str,
        mime_type: str,
        size_bytes: int,
    ) -> tuple[Any, Any]:
        ...

    @abstractmethod
    def list_cv_versions(self, cv_id: int) -> list[Any]:
        ...

    @abstractmethod
    def update_cv_extraction_status(self, cv_version_id: int, extraction_status: str) -> Any | None:
        ...

    @abstractmethod
    def mark_cv_deleted(self, cv_id: int) -> tuple[Any | None, list[Any]]:
        ...

    @abstractmethod
    def count_active_references_for_cv_version(
        self,
        cv_version_id: int,
        *,
        exclude_application_id: int | None = None,
    ) -> int:
        ...

    @abstractmethod
    def count_active_references_for_cv(
        self,
        cv_id: int,
        *,
        exclude_application_id: int | None = None,
    ) -> int:
        ...


class IApplicationRepository(ABC):
    """Port for recruitment.applications and recruitment.application_history."""

    @abstractmethod
    def get_application(self, application_id: int, *, for_update: bool = False) -> Any | None:
        ...

    @abstractmethod
    def get_application_for_job_and_candidate(
        self,
        job_id: int,
        candidate_id: int,
        *,
        active_only: bool = True,
    ) -> Any | None:
        ...

    @abstractmethod
    def get_authorized_application(
        self,
        user: Any,
        application_id: int,
        *,
        for_update: bool = False,
    ) -> tuple[Any, Any, Any] | None:
        ...

    @abstractmethod
    def list_applications_for_candidate(self, candidate_id: int) -> list[tuple[Any, Any, Any]]:
        ...

    @abstractmethod
    def list_applications_for_recruiter(self, user: Any) -> list[tuple[Any, Any, Any]]:
        ...

    @abstractmethod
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
    ) -> Any:
        ...

    @abstractmethod
    def update_application_status(
        self,
        application_id: int,
        actor_id: int,
        status: str,
        note: str = "",
    ) -> Any | None:
        ...

    @abstractmethod
    def revoke_application(
        self,
        application_id: int,
        actor_id: int,
        *,
        note: str = "Ứng viên rút hồ sơ & thu hồi quyền truy cập",
        revoked_at: datetime | None = None,
    ) -> Any | None:
        ...

    @abstractmethod
    def increment_access_epoch(self, application_id: int) -> int | None:
        ...

    @abstractmethod
    def list_application_history(self, application_id: int) -> list[Any]:
        ...


class INotificationRepository(ABC):
    """Port for HR-to-candidate notifications (recruitment.notifications)."""

    @abstractmethod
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
    ) -> Any:
        ...

    @abstractmethod
    def list_notifications_for_user(
        self,
        user_id: int,
        *,
        limit: int = 50,
    ) -> list[tuple[Any, Any | None, Any | None, Any | None]]:
        ...

    @abstractmethod
    def list_notifications_for_application(
        self,
        application_id: int,
        *,
        limit: int = 50,
    ) -> list[tuple[Any, Any | None, Any | None, Any | None]]:
        ...

    @abstractmethod
    def count_unread_notifications(self, user_id: int) -> int:
        ...

    @abstractmethod
    def count_unread_notifications_by_application(self, user_id: int) -> dict[int, int]:
        ...

    @abstractmethod
    def mark_notification_read(self, notification_id: int, user_id: int) -> Any | None:
        ...

    @abstractmethod
    def mark_all_notifications_read(self, user_id: int) -> int:
        ...

    @abstractmethod
    def get_latest_review_notes_by_application(
        self,
        application_ids: list[int],
    ) -> dict[int, tuple[str, Any]]:
        ...


class IRAGProvenanceRepository(ABC):
    """Port for rag.evidence_chunks, rag.analysis_reports, rag.criterion_results, rag.citations."""

    @abstractmethod
    def register_evidence_chunks(
        self,
        application_id: int,
        doc_kind: str,
        chunks: list[ChunkRegistrationSpec | dict[str, Any]],
        *,
        cv_version_id: int | None = None,
        jd_version_id: int | None = None,
    ) -> list[Any]:
        ...

    @abstractmethod
    def list_evidence_chunks(
        self,
        application_id: int,
        *,
        doc_kind: str | None = None,
    ) -> list[Any]:
        ...

    @abstractmethod
    def find_cached_report(
        self,
        application_id: int,
        jd_text: str,
        question: str,
        *,
        jd_revision_id: int | None = None,
        access_epoch: int | None = None,
    ) -> Any | None:
        ...

    @abstractmethod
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
    ) -> Any:
        ...

    @abstractmethod
    def list_reports(
        self,
        application_id: int,
        *,
        jd_text: str | None = None,
    ) -> list[Any]:
        ...

    @abstractmethod
    def get_report(self, report_id: int) -> Any | None:
        ...

    @abstractmethod
    def delete_report(self, report_id: int) -> bool:
        ...

    @abstractmethod
    def purge_application_rag_data(self, application_id: int) -> PurgeSummary:
        ...


class IOpsRepository(ABC):
    """Port for ops.processing_jobs, ops.outbox_events, ops.audit_events, and worker heartbeats."""

    @abstractmethod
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
    ) -> tuple[Any, Any | None]:
        ...

    @abstractmethod
    def get_processing_job(self, job_id: int) -> Any | None:
        ...

    @abstractmethod
    def get_latest_job_for_cv(self, cv_id: int, *, kind: str | None = None) -> Any | None:
        ...

    @abstractmethod
    def get_latest_job_for_application(
        self,
        application_id: int,
        *,
        kind: str | None = None,
    ) -> Any | None:
        ...

    @abstractmethod
    def list_processing_jobs(self, limit: int = 100) -> list[Any]:
        ...

    @abstractmethod
    def count_processing_jobs_by_status(self) -> JobStatusCounts:
        ...

    @abstractmethod
    def claim_processing_job(
        self,
        job_id: int | None = None,
        *,
        lease_seconds: int = 120,
    ) -> Any | None:
        ...

    @abstractmethod
    def renew_job_lease(
        self,
        job_id: int,
        lease_token: str,
        *,
        lease_seconds: int = 120,
    ) -> bool:
        ...

    @abstractmethod
    def complete_processing_job(
        self,
        job_id: int,
        lease_token: str,
        *,
        status: str = "succeeded",
        error_code: str = "",
    ) -> bool:
        ...

    @abstractmethod
    def fail_or_requeue_processing_job(
        self,
        job_id: int,
        lease_token: str,
        *,
        error_code: str,
        max_attempts: int = 5,
        retry_delay_seconds: float | None = None,
    ) -> Any | None:
        ...

    @abstractmethod
    def retry_failed_job(self, job_id: int) -> Any | None:
        ...

    @abstractmethod
    def claim_pending_outbox_events(self, limit: int = 50) -> list[Any]:
        ...

    @abstractmethod
    def mark_outbox_published(self, event_id: int) -> bool:
        ...

    @abstractmethod
    def mark_outbox_failed(self, event_id: int, *, retry_delay_seconds: float = 5.0) -> bool:
        ...

    @abstractmethod
    def count_pending_outbox_events(self) -> int:
        ...

    @abstractmethod
    def record_audit(
        self,
        actor_id: int | None,
        action: str,
        *,
        org_id: int | None = None,
        outcome: str = "allowed",
        resource_ref: str | None = None,
        request_id: str | None = None,
    ) -> Any:
        ...

    @abstractmethod
    def list_audit_events(self, limit: int = 100, *, org_id: int | None = None) -> list[Any]:
        ...

    @abstractmethod
    def record_worker_heartbeat(self, worker_id: str, status: str = "running") -> Any:
        ...

    @abstractmethod
    def list_worker_heartbeats(self) -> list[Any]:
        ...


class IRepositoryUnitOfWork(
    IUserRepository,
    IJobRepository,
    ICVRepository,
    IApplicationRepository,
    INotificationRepository,
    IRAGProvenanceRepository,
    IOpsRepository,
    ABC,
):
    """Combined Unit-of-Work & Repository facade for transactional Backend API services."""

    @abstractmethod
    def flush(self) -> None:
        ...

    @abstractmethod
    def commit(self) -> None:
        ...

    @abstractmethod
    def rollback(self) -> None:
        ...

    @abstractmethod
    def expire_all(self) -> None:
        ...

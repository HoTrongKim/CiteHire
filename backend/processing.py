"""Background processing jobs and analysis report ORM models (G3 DB v2.1: ops.processing_jobs & rag.analysis_reports)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, synonym


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def tables(Base):
    class ProcessingJob(Base):
        __tablename__ = "processing_tasks"
        __table_args__ = (
            Index("ix_processing_tasks_state_created", "state", "created_at"),
        )

        id: Mapped[int] = mapped_column(primary_key=True)
        cv_id: Mapped[int] = mapped_column(ForeignKey("cvs.id"), index=True)
        cv_version_id: Mapped[int | None] = mapped_column(
            ForeignKey("cv_versions.id"), nullable=True, default=None, index=True
        )
        application_id: Mapped[int | None] = mapped_column(
            ForeignKey("applications.id"), nullable=True, default=None, index=True
        )
        kind: Mapped[str] = mapped_column(String(30))
        state: Mapped[str] = mapped_column(String(30), default="queued", index=True)
        status = synonym("state")
        access_epoch: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
        attempts: Mapped[int] = mapped_column(Integer, default=0)
        idempotency_key: Mapped[str | None] = mapped_column(
            String(160), unique=True, nullable=True, default=None
        )
        lease_until: Mapped[datetime | None] = mapped_column(
            DateTime(timezone=True), nullable=True, default=None
        )
        lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
        next_run: Mapped[float] = mapped_column(Float, default=0.0)
        error: Mapped[str] = mapped_column(Text, default="")
        last_error_code = synonym("error")
        created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
        finished_at: Mapped[datetime | None] = mapped_column(
            DateTime(timezone=True), nullable=True, default=None
        )

    class AnalysisReport(Base):
        __tablename__ = "reports"
        __table_args__ = (
            Index("ix_reports_app_created", "application_id", "created_at"),
        )

        id: Mapped[int] = mapped_column(primary_key=True)
        application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
        requested_by: Mapped[int | None] = mapped_column(
            ForeignKey("users.id"), nullable=True, default=None
        )
        access_epoch: Mapped[int] = mapped_column(Integer, default=1)
        report_type: Mapped[str] = mapped_column(String(20), default="match")
        status: Mapped[str] = mapped_column(String(30), default="validated")
        model_version: Mapped[str] = mapped_column(String(120), default="")
        prompt_version: Mapped[str] = mapped_column(String(120), default="")
        embedding_version: Mapped[str] = mapped_column(String(120), default="")
        summary: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
        question_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
        jd: Mapped[str] = mapped_column(Text, default="")
        question: Mapped[str] = mapped_column(Text, default="")
        result: Mapped[dict] = mapped_column(JSON, default=dict)
        created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    return ProcessingJob, AnalysisReport

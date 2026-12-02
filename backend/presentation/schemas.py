"""Pydantic DTO contracts for public REST API and C18 Restricted Internal Backend API (C02, C18)."""
from __future__ import annotations

from pydantic import BaseModel, EmailStr, Field


# -----------------------------------------------------------------------------
# Public API DTOs
# -----------------------------------------------------------------------------


class RegisterInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=1024)
    role: str = "candidate"


class LoginInput(BaseModel):
    email: EmailStr
    password: str


class CriterionInput(BaseModel):
    kind: str = "skill"
    requirement: str = Field(..., min_length=1, max_length=500)
    required: bool = True


class JobInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field(..., min_length=1, max_length=12000)
    criteria: list[CriterionInput] | None = None
    status: str | None = Field(default=None, max_length=20)


class NormalizeCriteriaInput(BaseModel):
    description: str = Field(..., min_length=1, max_length=12000)


class ApplyInput(BaseModel):
    job_id: int
    cv_id: int


class StatusInput(BaseModel):
    status: str
    note: str = Field(default="", max_length=1000)


class NotifyCandidateInput(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    message: str = Field(..., min_length=1, max_length=2000)
    kind: str = Field(default="hr_message", max_length=40)


class QuestionInput(BaseModel):
    question: str = Field(default="Đối chiếu các tiêu chí công việc với CV.", max_length=1000)


class ProfileInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    phone: str | None = Field(default=None, max_length=40)
    profile_summary: str | None = Field(default=None, max_length=2000)


class GoogleCallbackInput(BaseModel):
    code: str = Field(..., min_length=1, max_length=2048)
    state: str = Field(..., min_length=1, max_length=2048)


class OrganizationCreateInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)


class AIModelUpdateInput(BaseModel):
    model: str = Field(..., min_length=1, max_length=255)


# -----------------------------------------------------------------------------
# C18 Restricted Internal Backend API DTOs (Outbox Relay & Async Worker)
# -----------------------------------------------------------------------------


class OutboxClaimInput(BaseModel):
    limit: int = Field(default=50, ge=1, le=500)


class OutboxFailInput(BaseModel):
    retry_delay_seconds: float = Field(default=5.0, ge=0.1, le=3600.0)


class JobClaimInput(BaseModel):
    job_id: int | None = None
    lease_seconds: int = Field(default=120, ge=5, le=3600)


class JobLeaseInput(BaseModel):
    lease_token: str = Field(..., min_length=1, max_length=128)
    lease_seconds: int = Field(default=120, ge=5, le=3600)


class JobCompleteInput(BaseModel):
    lease_token: str = Field(..., min_length=1, max_length=128)
    status: str = Field(default="succeeded", max_length=30)
    extraction_status: str | None = Field(default=None, max_length=30)


class JobFailInput(BaseModel):
    lease_token: str = Field(..., min_length=1, max_length=128)
    error_code: str = Field(..., min_length=1, max_length=255)
    max_attempts: int = Field(default=5, ge=1, le=100)
    retry_delay_seconds: float | None = Field(default=None, ge=0.0, le=3600.0)
    extraction_status: str | None = Field(default=None, max_length=30)


class ChunkRegisterItem(BaseModel):
    chunk_id: str | None = Field(default=None, max_length=64)
    ordinal: int = Field(..., ge=1)
    page_no: int | None = Field(default=None, ge=1)
    paragraph_no: int | None = Field(default=None, ge=1)
    content_hash: str = Field(default="", max_length=128)


class RegisterChunksInput(BaseModel):
    application_id: int
    doc_kind: str = Field(default="CV", max_length=10)
    cv_version_id: int | None = None
    jd_version_id: int | None = None
    access_epoch: int = Field(..., ge=1)
    chunks: list[ChunkRegisterItem] = Field(default_factory=list)


class WorkerHeartbeatInput(BaseModel):
    worker_id: str = Field(..., min_length=1, max_length=120)
    status: str = Field(default="running", max_length=30)

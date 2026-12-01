"""Core domain entities and value objects shared across Application and Infrastructure layers.

INVARIANT (C-02): Pure Python stdlib only — zero third-party or infrastructure SDK imports.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ActorContext:
    user_id: int
    role: str
    active: bool
    org_id: int | None = None


@dataclass(frozen=True)
class AccessScope:
    tenant_id: int | None
    application_id: int
    cv_id: int
    jd_revision_id: int
    access_epoch: int
    cv_version_id: int | None = None


@dataclass(frozen=True)
class ExtractedPart:
    position: int
    unit: str  # "page" or "paragraph"
    text: str


@dataclass(frozen=True)
class EvidenceChunk:
    chunk_id: str
    cv_id: int
    tenant_id: int | None
    application_id: int | None
    access_epoch: int
    location: str
    offset: int
    text: str
    score: float = 0.0
    cv_version_id: int | None = None
    doc_kind: str = "CV"
    ordinal: int = 0
    page_no: int | None = None
    paragraph_no: int | None = None
    embedding_version: str = ""


@dataclass(frozen=True)
class CriterionSpec:
    ordinal: int
    kind: str  # "skill" | "experience" | "education" | "general"
    requirement: str
    required: bool = True


@dataclass(frozen=True)
class Finding:
    criterion: str
    status: str  # "match" | "unclear" | "insufficient evidence"
    source: str | None
    quote: str
    location: str
    explanation: str = ""


@dataclass(frozen=True)
class AnalysisRequest:
    cv_id: int
    jd: str
    question: str
    criteria: list[str] = field(default_factory=list)
    tenant_id: int | None = None
    application_id: int | None = None
    cv_version_id: int | None = None
    jd_revision_id: int | None = None
    access_epoch: int | None = 1
    deadline_epoch: float | None = None


@dataclass(frozen=True)
class AnalysisResult:
    findings: list[dict[str, Any]]
    message: str = ""
    model_version: str = ""
    prompt_version: str = ""
    embedding_version: str = ""
    cached: bool = False
    injection_flagged: bool = False

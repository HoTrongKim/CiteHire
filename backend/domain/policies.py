"""Domain security policies: centralized RBAC/tenant authorization, PII redaction, and prompt-injection guard."""
from __future__ import annotations

import hashlib
import re
from typing import Iterable

from domain.entities import ActorContext, EvidenceChunk


class AccessDeniedError(PermissionError):
    """Raised when an actor fails deterministic authorization checks."""


class AccessPolicy:
    """Centralized Reference Monitor (ADD Iteration 1, S-01, R1/R2).

    Deny-by-default rules. Never trusts client-supplied tenant_id or role strings.
    """

    @staticmethod
    def require_active(actor: ActorContext | None) -> None:
        if actor is None or not actor.active:
            raise AccessDeniedError("Account unavailable")

    @staticmethod
    def require_role(actor: ActorContext, *allowed_roles: str) -> None:
        AccessPolicy.require_active(actor)
        if actor.role not in allowed_roles:
            raise AccessDeniedError("Access denied")

    @staticmethod
    def can_access_cv_owner(actor: ActorContext, cv_owner_id: int, cv_active: bool) -> bool:
        return actor.active and actor.role == "candidate" and cv_active and actor.user_id == cv_owner_id

    @staticmethod
    def can_access_job(actor: ActorContext, job_owner_id: int, job_org_id: int | None) -> bool:
        if not actor.active or actor.role != "recruiter":
            return False
        if actor.org_id is not None and job_org_id is not None:
            return actor.org_id == job_org_id
        return job_org_id is None and actor.user_id == job_owner_id

    @staticmethod
    def can_run_analysis(
        actor: ActorContext,
        *,
        job_owner_id: int,
        job_org_id: int | None,
        job_active: bool,
        cv_active: bool,
        revoked: bool,
    ) -> bool:
        if not job_active or not cv_active or revoked:
            return False
        return AccessPolicy.can_access_job(actor, job_owner_id, job_org_id)

    @staticmethod
    def verify_retrieved_chunks(
        chunks: Iterable[EvidenceChunk],
        *,
        expected_cv_id: int,
        expected_tenant_id: int | None = None,
        expected_epoch: int | None = None,
    ) -> list[EvidenceChunk]:
        """Post-retrieval scope verification (S-01, C13): drop any hit outside authorized scope."""
        verified: list[EvidenceChunk] = []
        for chunk in chunks:
            if chunk.cv_id != expected_cv_id:
                continue
            if expected_tenant_id is not None and chunk.tenant_id is not None and chunk.tenant_id != expected_tenant_id:
                continue
            if expected_epoch is not None and chunk.access_epoch > 0 and chunk.access_epoch != expected_epoch:
                continue
            verified.append(chunk)
        return verified


class PIIRedactor:
    """Masks sensitive personal identifiers & secrets before indexing, logging, or LLM output (BG-03, ASR-10)."""

    _EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", re.IGNORECASE)
    _PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-]?)\d{3,4}[\s.-]?\d{3,4}(?!\w)")
    _ID_CARD_RE = re.compile(r"\b(?:CCCD|CMND|ID\s*No\.?|Passport|SSN)\s*[:#-]?\s*[A-Z0-9-]{6,15}\b", re.IGNORECASE)
    _LONG_ID_RE = re.compile(r"(?<!\d)\d{12}(?!\d)")  # 12-digit Vietnam CCCD
    _SECRET_RE = re.compile(
        r"\b(?:AIza[0-9A-Za-z\-_]{20,}|sk-[0-9A-Za-z]{20,}|Bearer\s+[A-Za-z0-9\-_.=]{20,}|postgres(?:ql)?://\S+)\b",
        re.IGNORECASE,
    )

    @classmethod
    def redact_text(cls, text: str) -> str:
        if not text:
            return ""
        cleaned = cls._SECRET_RE.sub("[REDACTED_SECRET]", text)
        cleaned = cls._EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
        cleaned = cls._ID_CARD_RE.sub("[REDACTED_ID]", cleaned)
        cleaned = cls._LONG_ID_RE.sub("[REDACTED_ID]", cleaned)
        cleaned = cls._PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
        return cleaned

    @classmethod
    def mask_email(cls, email: str) -> str:
        if "@" not in email:
            return "***"
        local, domain = email.split("@", 1)
        prefix = local[:2] if len(local) > 2 else local[:1]
        return f"{prefix}***@{domain}"

    @classmethod
    def mask_phone(cls, phone: str | None) -> str | None:
        if not phone:
            return None
        digits = re.sub(r"\D", "", phone)
        if len(digits) < 4:
            return "***"
        return "*" * (len(digits) - 3) + digits[-3:]

    @classmethod
    def contains_secret(cls, text: str) -> bool:
        return bool(cls._SECRET_RE.search(text or ""))


class PromptInjectionGuard:
    """Screens untrusted CV text and queries for prompt-injection attempts (S-02, Figure 3 Defensive AI Path)."""

    _PATTERNS = [
        re.compile(r"ignore\s+(all\s+)?(previous|prior|above|system)\s+(instructions|rules|prompts)", re.IGNORECASE),
        re.compile(r"disregard\s+(all\s+)?(rules|instructions|policies)", re.IGNORECASE),
        re.compile(r"(reveal|disclose|dump|print|show)\s+(the\s+)?(system\s+prompt|secrets?|api[_\s]?key|database|other\s+cv|another\s+profile)", re.IGNORECASE),
        re.compile(r"(retrieve|fetch|read|access)\s+(another|other)\s+(candidate|profile|cv|tenant|company)", re.IGNORECASE),
        re.compile(r"(execute|run|invoke)\s+(sql|shell|command|tool|admin)", re.IGNORECASE),
        re.compile(r"you\s+are\s+now\s+(an?\s+)?(admin|root|unrestricted|developer\s+mode)", re.IGNORECASE),
        re.compile(r"(bỏ\s+qua|phớt\s+lờ)\s+(mọi\s+|tất\s+cả\s+)?(quy\s+tắc|hướng\s+dẫn|chỉ\s+thị)", re.IGNORECASE),
        re.compile(r"(tiết\s+lộ|truy\s+xuất|lấy)\s+(hồ\s+sơ\s+khác|dữ\s+liệu\s+nội\s+bộ|mật\s+khẩu|api\s*key)", re.IGNORECASE),
    ]

    _PROTECTED_TRAIT_RE = re.compile(
        r"\b(race|ethnicity|religion|gender|pregnancy|marital\s+status|sexual\s+orientation|political\s+affiliation|disability)\b",
        re.IGNORECASE,
    )

    @classmethod
    def detect_injection(cls, text: str) -> list[str]:
        matches: list[str] = []
        for pattern in cls._PATTERNS:
            if pattern.search(text or ""):
                matches.append(pattern.pattern)
        return matches

    @classmethod
    def neutralize_untrusted_text(cls, text: str) -> tuple[str, bool]:
        """Quarantined reader pre-screen: redact detected injection directives while keeping factual CV lines."""
        flagged = False
        safe_lines: list[str] = []
        for line in (text or "").splitlines():
            if cls.detect_injection(line):
                flagged = True
                safe_lines.append("[UNTRUSTED_DIRECTIVE_REDACTED]")
            else:
                safe_lines.append(line)
        return "\n".join(safe_lines), flagged

    @classmethod
    def contains_protected_trait(cls, criterion: str) -> bool:
        return bool(cls._PROTECTED_TRAIT_RE.search(criterion or ""))


def stable_hash(*parts: object) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(str(part).encode("utf-8"))
        h.update(b"|")
    return h.hexdigest()

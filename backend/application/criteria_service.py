"""JD Criteria Normalization Service (FR-02, FR-06)."""
from __future__ import annotations

import re

from domain.entities import CriterionSpec
from domain.policies import PromptInjectionGuard

_EXPERIENCE_RE = re.compile(r"\b(\d+\+?\s*(years?|năm)|kinh nghiệm|experience|senior|junior|lead)\b", re.IGNORECASE)
_EDUCATION_RE = re.compile(r"\b(bachelor|master|phd|degree|university|đại học|cử nhân|thạc sĩ|bằng cấp|chứng chỉ|certificate)\b", re.IGNORECASE)
_OPTIONAL_RE = re.compile(r"\b(preferred|nice to have|plus|bonus|ưu tiên|lợi thế|không bắt buộc)\b", re.IGNORECASE)
_ALLOWED_KINDS = {"skill", "experience", "education", "general"}


def classify_criterion_kind(text: str) -> str:
    if _EDUCATION_RE.search(text):
        return "education"
    if _EXPERIENCE_RE.search(text):
        return "experience"
    return "skill"


def normalize_jd_criteria(
    description: str,
    explicit_criteria: list[dict] | None = None,
) -> list[CriterionSpec]:
    """Normalize JD lines or structured input into immutable, verifiable job-related criteria (FR-06).

    Rejects criteria referencing protected personal characteristics.
    """
    specs: list[CriterionSpec] = []
    seen: set[str] = set()

    if explicit_criteria:
        for raw in explicit_criteria:
            req = str(raw.get("requirement", "")).strip(" •-*\t\r\n")
            if not req or req.lower() in seen:
                continue
            if PromptInjectionGuard.contains_protected_trait(req):
                raise ValueError(f"Criterion references protected characteristic: {req}")
            kind = str(raw.get("kind", "")).strip().lower()
            if kind not in _ALLOWED_KINDS:
                kind = classify_criterion_kind(req)
            required = bool(raw.get("required", not bool(_OPTIONAL_RE.search(req))))
            seen.add(req.lower())
            specs.append(CriterionSpec(ordinal=len(specs) + 1, kind=kind, requirement=req, required=required))
    else:
        for line in (description or "")[:6000].splitlines():
            req = line.strip(" •-*\t\r\n")
            if not req or req.lower() in seen:
                continue
            if PromptInjectionGuard.contains_protected_trait(req):
                raise ValueError(f"Criterion references protected characteristic: {req}")
            seen.add(req.lower())
            specs.append(
                CriterionSpec(
                    ordinal=len(specs) + 1,
                    kind=classify_criterion_kind(req),
                    requirement=req,
                    required=not bool(_OPTIONAL_RE.search(req)),
                )
            )
    return specs

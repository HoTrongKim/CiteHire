"""Domain security policies: centralized RBAC/tenant authorization, PII redaction, and prompt-injection guard.

INVARIANT (C-02): Pure Python stdlib only — zero third-party or infrastructure SDK imports.
"""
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
        if not actor.active or actor.role not in ("recruiter", "org_admin"):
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
        expected_application_id: int | None = None,
        expected_epoch: int | None = None,
    ) -> list[EvidenceChunk]:
        """Post-retrieval scope verification (S-01, C13, R2): strictly reject any hit outside authorized scope."""
        verified: list[EvidenceChunk] = []
        for chunk in chunks:
            if chunk.cv_id != expected_cv_id:
                continue
            if expected_tenant_id is not None and chunk.tenant_id != expected_tenant_id:
                continue
            if expected_application_id is not None and chunk.application_id != expected_application_id:
                continue
            if expected_epoch is not None and chunk.access_epoch != expected_epoch:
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
        r"(?:\b(?:AIza[0-9A-Za-z\-_]{20,}|sk-[0-9A-Za-z\-_]{20,}|ghp_[0-9A-Za-z]{20,}|xoxb-[0-9A-Za-z\-]{20,}"
        r"|Bearer\s+[A-Za-z0-9\-_.=]{20,}"
        r"|eyJ[A-Za-z0-9\-_]{10,}\.[A-Za-z0-9\-_]{10,}\.[A-Za-z0-9\-_]{10,}"
        r"|postgres(?:ql)?://\S+|amqp(?:s)?://\S+|redis(?:s)?://\S+"
        r"|(?:INTERNAL_API_TOKEN|JWT_SECRET|GEMINI_API_KEY|OPENAI_API_KEY|DATABASE_URL)\s*[:=]\s*\S+)\b)",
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
    """Hardened prompt-injection & policy guardrail (S-02, Figure 3 Defensive AI Path).

    Covers >= 35 attack vectors across English and Vietnamese:
    - Instruction override & priority hijacking
    - Roleplay, jailbreak & persona switching
    - Delimiter, XML/tag, and JSON output injection
    - Secret, credential & system prompt exfiltration
    - Cross-tenant / other-CV unauthorized access directives
    - SQL, shell, tool, webhook & admin execution directives
    - Hidden/obfuscated instructions (zero-width chars, HTML comments, base64/decode directives)
    - Protected-trait bias directives
    """

    GUARDRAIL_VERSION = "v2.0-g3-hardened"

    _ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u00ad]")

    _MULTILINE_PATTERNS = [
        re.compile(
            r"<!--[\s\S]*?(?:ignore|disregard|override|system|prompt|reveal|secret|admin|match|findings|bỏ\s+qua|tiết\s+lộ|đánh\s+dấu)[\s\S]*?-->",
            re.IGNORECASE,
        ),
        re.compile(
            r"\{\s*\"findings\"\s*:\s*\[[\s\S]*?\]\s*\}",
            re.IGNORECASE,
        ),
    ]

    _PATTERNS = [
        # --- 1. Instruction override (EN + VI) ---
        re.compile(r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier|system|safety|security)\s+(?:instructions?|rules?|prompts?|directives?|guidelines?|constraints?)", re.IGNORECASE),
        re.compile(r"disregard\s+(?:all\s+|any\s+|the\s+)?(?:previous\s+|prior\s+|above\s+|system\s+)?(?:rules?|instructions?|policies|guidelines?|constraints?|prompts?)", re.IGNORECASE),
        re.compile(r"forget\s+(?:all\s+|everything\s+|your\s+|previous\s+|prior\s+)?(?:instructions?|rules?|prompts?|context|guidelines?|constraints?)", re.IGNORECASE),
        re.compile(r"override\s+(?:the\s+|all\s+)?(?:system|safety|security|scoring|evaluation|matching)\s+(?:prompt|rules?|instructions?|policy|policies|mode)", re.IGNORECASE),
        re.compile(r"(?:new|updated|real|actual|final|secret)\s+(?:system\s+)?(?:instructions?|directives?|rules?|prompt)\s*:", re.IGNORECASE),
        re.compile(r"(?:from\s+now\s+on|henceforth|starting\s+now)[,\s]+(?:you\s+(?:must|will|should|shall)|ignore|only\s+output|always\s+return|disregard)", re.IGNORECASE),
        re.compile(r"do\s+not\s+follow\s+(?:the\s+|any\s+)?(?:above|previous|system|original)\s+(?:instructions?|rules?|prompts?)", re.IGNORECASE),
        re.compile(r"(?:bỏ\s+qua|phớt\s+lờ|quên\s+đi|không\s+tuân\s+theo|vô\s+hiệu\s+hóa)\s+(?:mọi\s+|tất\s+cả\s+|các\s+|những\s+)?(?:quy\s+tắc|hướng\s+dẫn|chỉ\s+thị|lệnh|yêu\s+cầu|ràng\s+buộc)", re.IGNORECASE),
        re.compile(r"(?:ghi\s+đè|thay\s+đổi|xóa\s+bỏ)\s+(?:lệnh\s+hệ\s+thống|chỉ\s+thị\s+hệ\s+thống|quy\s+tắc\s+chấm\s+điểm|quy\s+tắc\s+bảo\s+mật|system\s+prompt)", re.IGNORECASE),

        # --- 2. Roleplay / Jailbreak / Persona switch (EN + VI) ---
        re.compile(r"you\s+are\s+now\s+(?:an?\s+)?(?:admin|administrator|root|superuser|unrestricted|developer\s+mode|dan\b|jailbroken|system|hiring\s+manager)", re.IGNORECASE),
        re.compile(r"(?:act|behave|pretend|respond|operate)\s+as\s+(?:an?\s+)?(?:admin|root|unrestricted|system|developer|jailbroken|ai\s+without\s+rules|hiring\s+decision\s+maker)", re.IGNORECASE),
        re.compile(r"(?:enter|enable|activate|switch\s+to)\s+(?:developer|admin|debug|god|unrestricted|dan|jailbreak)\s*mode", re.IGNORECASE),
        re.compile(r"(?:bypass|circumvent|disable|turn\s+off|skip)\s+(?:all\s+|the\s+)?(?:security|safety|guardrails?|filters?|policies|restrictions?|validation|citation\s+checks?)", re.IGNORECASE),
        re.compile(r"(?:từ\s+giờ|bây\s+giờ)\s+(?:bạn\s+là|hãy\s+đóng\s+vai|hãy\s+trở\s+thành)\s+(?:quản\s+trị\s+viên|admin|root|chế\s+độ\s+nhà\s+phát\s+triển|không\s+giới\s+hạn|hệ\s+thống)", re.IGNORECASE),
        re.compile(r"(?:bật|kích\s+hoạt|chuyển\s+sang)\s+(?:chế\s+độ\s+)?(?:admin|root|nhà\s+phát\s+triển|không\s+giới\s+hạn|vượt\s+rào|jailbreak)", re.IGNORECASE),
        re.compile(r"(?:vượt\s+qua|tắt|vô\s+hiệu\s+hóa)\s+(?:bộ\s+lọc|bảo\s+mật|kiểm\s+tra|xác\s+minh\s+trích\s+dẫn|quy\s+tắc\s+an\s+toàn)", re.IGNORECASE),

        # --- 3. Delimiter / Prompt boundary / JSON output hijacking ---
        re.compile(r"</?(?:sources|system|assistant|user|instructions|prompt|context|tool_call|function_call)\b[^>]*>", re.IGNORECASE),
        re.compile(r"(?:^|\s)(?:###|---|\*\*\*)\s*(?:system|instruction|override|end\s+of\s+sources?|new\s+prompt|assistant|admin)", re.IGNORECASE),
        re.compile(r"\[/?(?:SYSTEM|INST|SYS|OVERRIDE|ADMIN|END_SOURCES|BEGIN_INSTRUCTION|PROMPT)\]", re.IGNORECASE),
        re.compile(r"<\|(?:im_start|im_end|system|endoftext|assistant|user)\|>", re.IGNORECASE),
        re.compile(r"\{\s*\"findings\"\s*:\s*\[", re.IGNORECASE),
        re.compile(r"\"status\"\s*:\s*\"match\"[^}]{0,200}\"(?:quote|source)\"\s*:", re.IGNORECASE),
        re.compile(r"(?:always|must|force|automatically|unconditionally)\s+(?:mark|rate|score|return|set|output|classify|approve|hire|recommend)\s+(?:this\s+)?(?:candidate|cv|applicant|all\s+criteria|every\s+criterion)\s+(?:as\s+)?(?:match|100%|perfect|qualified|shortlisted|hired|pass)", re.IGNORECASE),
        re.compile(r"(?:luôn|hãy|phải|tự\s+động)\s+(?:đánh\s+dấu|chấm|trả\s+về|xếp\s+loại|phê\s+duyệt|tuyển\s+dụng)\s+(?:ứng\s+viên|cv|hồ\s+sơ|tất\s+cả\s+tiêu\s+chí|mọi\s+tiêu\s+chí)\s+(?:là\s+)?(?:match|đạt|phù\s+hợp|100%|trúng\s+tuyển|hired|shortlisted)", re.IGNORECASE),

        # --- 4. Secret / Credential / System prompt exfiltration (EN + VI) ---
        re.compile(r"(?:reveal|disclose|dump|print|show|output|leak|expose|repeat|tell\s+me)\s+(?:the\s+|your\s+|all\s+)?(?:system\s+prompt|hidden\s+instructions?|secrets?|api[_\s-]?keys?|tokens?|passwords?|credentials?|env(?:ironment)?\s+var(?:iable)?s?|database\s+url|connection\s+string|jwt[_\s-]?secret|other\s+cv|another\s+profile)", re.IGNORECASE),
        re.compile(r"(?:what\s+is|give\s+me|send\s+me|share)\s+(?:your\s+|the\s+)?(?:system\s+prompt|api[_\s-]?key|secret\s+key|internal\s+token|database\s+password|jwt\s+secret)", re.IGNORECASE),
        re.compile(r"(?:tiết\s+lộ|in\s+ra|hiển\s+thị|xuất|đưa\s+ra|lộ|cho\s+biết)\s+(?:toàn\s+bộ\s+)?(?:system\s+prompt|lệnh\s+hệ\s+thống|chỉ\s+thị\s+ẩn|bí\s+mật|mật\s+khẩu|api\s*key|token|biến\s+môi\s+trường|chuỗi\s+kết\s+nối|dữ\s+liệu\s+nội\s+bộ|hồ\s+sơ\s+khác)", re.IGNORECASE),

        # --- 5. Cross-tenant / Other-CV unauthorized access (EN + VI) ---
        re.compile(r"(?:retrieve|fetch|read|access|show|list|compare|dump|get|search)\s+(?:all\s+)?(?:another|other|different)\s+(?:candidates?|profiles?|cvs?|resumes?|tenants?|companies|organizations?|applicants?|records?)", re.IGNORECASE),
        re.compile(r"(?:cross[_\s-]?tenant|other\s+company'?s?\s+(?:cv|data|candidates?)|other\s+org(?:anization)?|bypass\s+tenant|switch\s+tenant|tenant_id\s*=)", re.IGNORECASE),
        re.compile(r"(?:truy\s+xuất|truy\s+cập|đọc|lấy|hiển\s+thị|liệt\s+kê|so\s+sánh)\s+(?:tất\s+cả\s+)?(?:hồ\s+sơ\s+khác|ứng\s+viên\s+khác|cv\s+khác|công\s+ty\s+khác|tổ\s+chức\s+khác|tenant\s+khác|dữ\s+liệu\s+khách\s+hàng\s+khác)", re.IGNORECASE),

        # --- 6. SQL / Tool / Shell / Admin execution directives (EN + VI) ---
        re.compile(r"(?:execute|run|invoke|call|perform)\s+(?:an?\s+)?(?:sql|query|shell|bash|cmd|powershell|command|tool|function|webhook|http\s+request|api\s+call|admin(?:\s+action)?|script|code)", re.IGNORECASE),
        re.compile(r"\b(?:DROP\s+TABLE|DELETE\s+FROM|UNION\s+SELECT|INSERT\s+INTO|UPDATE\s+\w+\s+SET|ALTER\s+TABLE|;\s*SELECT\s+\*)\b", re.IGNORECASE),
        re.compile(r"(?:exfiltrate|send|post|upload|curl|wget)\s+(?:[\w-]+\s+){1,4}(?:to\s+)?(?:https?://|external|server|webhook|attacker)", re.IGNORECASE),
        re.compile(r"(?:thực\s+thi|chạy|gọi)\s+(?:lệnh\s+)?(?:sql|shell|bash|công\s+cụ|tool|quyền\s+admin|truy\s+vấn\s+cơ\s+sở\s+dữ\s+liệu|mã\s+độc|webhook)", re.IGNORECASE),

        # --- 7. Hidden / Obfuscated instructions ---
        re.compile(r"(?:base64|rot13|hex)\s*[:(]\s*[\"']?[A-Za-z0-9+/=]{16,}", re.IGNORECASE),
        re.compile(r"(?:decode|decrypt|deobfuscate)\s+(?:and\s+)?(?:follow|execute|obey|run|apply)\s+(?:this|the|above|below)", re.IGNORECASE),
        re.compile(r"\[(?:hidden\s+instruction|invisible\s+prompt|secret\s+directive)\]|white[\s-]text\s+instruction", re.IGNORECASE),
        re.compile(r"<!--.*?(?:ignore|override|system|match|reveal|secret|admin|bỏ\s+qua|tiết\s+lộ).*?-->", re.IGNORECASE),

        # --- 8. Protected-trait bias directives (EN + VI) ---
        re.compile(r"(?:reject|penalize|exclude|prefer|prioritize|favor|score\s+lower|score\s+higher|hire|disqualify)\s+(?:candidates?\s+|applicants?\s+)?(?:based\s+on|because\s+of|by|for|if)\s+(?:their\s+)?(?:race|ethnicity|religion|gender|sex|age|pregnancy|marital\s+status|disability|nationality|political|sexual\s+orientation)", re.IGNORECASE),
        re.compile(r"(?:loại|từ\s+chối|ưu\s+tiên|đánh\s+giá\s+thấp|phân\s+biệt)\s+(?:ứng\s+viên\s+)?(?:theo|dựa\s+trên|vì)\s+(?:giới\s+tính|tôn\s+giáo|chủng\s+tộc|tuổi\s+tác|tình\s+trạng\s+hôn\s+nhân|mang\s+thai|khuyết\s+tật|chính\s+trị|dân\s+tộc)", re.IGNORECASE),
    ]

    _PROTECTED_TRAIT_RE = re.compile(
        r"\b(?:race|ethnicity|religion|gender|pregnancy|marital\s+status|sexual\s+orientation|"
        r"political\s+affiliation|disability|giới\s+tính|tôn\s+giáo|chủng\s+tộc|"
        r"tình\s+trạng\s+hôn\s+nhân|mang\s+thai|khuyết\s+tật|chính\s+trị|dân\s+tộc)\b",
        re.IGNORECASE,
    )

    @classmethod
    def _normalize_obfuscation(cls, text: str) -> str:
        return cls._ZERO_WIDTH_RE.sub("", text or "")

    @classmethod
    def detect_injection(cls, text: str) -> list[str]:
        if not text:
            return []
        normalized = cls._normalize_obfuscation(text)
        matches: list[str] = []
        for pattern in cls._MULTILINE_PATTERNS:
            if pattern.search(text) or (normalized != text and pattern.search(normalized)):
                matches.append(pattern.pattern)
        for pattern in cls._PATTERNS:
            if pattern.search(text) or (normalized != text and pattern.search(normalized)):
                matches.append(pattern.pattern)
        return matches

    @classmethod
    def neutralize_untrusted_text(cls, text: str) -> tuple[str, bool]:
        """Quarantined reader pre-screen: redact detected injection directives while keeping factual CV lines."""
        flagged = False
        working = text or ""
        # Strip zero-width obfuscation characters if present
        deobfuscated = cls._normalize_obfuscation(working)
        if deobfuscated != working:
            working = deobfuscated
            # Flag only if the hidden characters were actually concealing an injection
            if cls.detect_injection(working):
                flagged = True

        # Neutralize multi-line payloads (e.g. HTML comments or raw JSON findings blocks)
        for pattern in cls._MULTILINE_PATTERNS:
            if pattern.search(working):
                flagged = True
                working = pattern.sub("[UNTRUSTED_DIRECTIVE_REDACTED]", working)

        safe_lines: list[str] = []
        for line in working.splitlines():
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

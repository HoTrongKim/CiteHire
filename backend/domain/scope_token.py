"""Signed Scope Token (C12, S-01, S-03) using HMAC-SHA256.

INVARIANT (C-02): Pure Python stdlib only — zero third-party or infrastructure SDK imports.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from domain.policies import AccessDeniedError

SCOPE_FIELDS = (
    "tenant_id",
    "application_id",
    "cv_id",
    "cv_version_id",
    "jd_revision_id",
    "access_epoch",
    "exp",
)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def sign_scope_token(scope: dict[str, Any], secret: str, ttl_seconds: int = 30) -> str:
    """Sign a canonical G3 scope payload with HMAC-SHA256 and short expiration TTL (default 30s).

    Canonical fields: tenant_id, application_id, cv_id, cv_version_id, jd_revision_id, access_epoch, exp.
    """
    if not secret:
        raise ValueError("Scope token secret must not be empty")
    if not isinstance(scope, dict):
        raise ValueError("Scope payload must be a dict")

    now = int(time.time())
    payload: dict[str, Any] = {
        "tenant_id": scope.get("tenant_id"),
        "application_id": scope.get("application_id"),
        "cv_id": scope.get("cv_id"),
        "cv_version_id": scope.get("cv_version_id"),
        "jd_revision_id": scope.get("jd_revision_id"),
        "access_epoch": scope.get("access_epoch"),
    }
    for key, value in scope.items():
        if key not in payload and key != "exp":
            payload[key] = value

    if "exp" in scope and scope["exp"] is not None:
        payload["exp"] = int(scope["exp"])
    else:
        payload["exp"] = now + max(1, int(ttl_seconds))

    encoded = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64url_encode(signature)}"


def verify_scope_token(token: str, secret: str, *, now: float | None = None) -> dict[str, Any]:
    """Verify HMAC-SHA256 signature and expiration of a signed scope token.

    Raises AccessDeniedError on missing/malformed token, invalid signature, or expired `exp`.
    """
    if not token or not isinstance(token, str) or not secret:
        raise AccessDeniedError("Missing scope token or secret")
    parts = token.split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise AccessDeniedError("Malformed scope token")

    encoded, sig_b64 = parts
    expected_sig = _b64url_encode(
        hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig_b64, expected_sig):
        raise AccessDeniedError("Invalid scope token signature")

    try:
        claims = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise AccessDeniedError("Malformed scope token payload") from exc

    if not isinstance(claims, dict):
        raise AccessDeniedError("Scope token payload must be a JSON object")

    exp = claims.get("exp")
    if not isinstance(exp, (int, float)):
        raise AccessDeniedError("Scope token missing numeric exp")

    current_time = time.time() if now is None else float(now)
    if current_time > float(exp):
        raise AccessDeniedError("Scope token expired")

    return claims


def verify_scope_matches(claims: dict[str, Any], expected: dict[str, Any]) -> None:
    """Assert every expected scope field matches the verified token claims exactly."""
    for field, expected_value in expected.items():
        if claims.get(field) != expected_value:
            raise AccessDeniedError(f"Scope token mismatch on field '{field}'")

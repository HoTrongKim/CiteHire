"""Google OAuth 2.0 / OIDC Adapter implementing IGoogleOAuthClient (C-02)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from domain.ports import GoogleUserInfo, IGoogleOAuthClient

DEFAULT_REDIRECT_URI = "http://localhost:5173/login/callback"
VALID_OAUTH_ROLES = ("candidate", "recruiter")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def create_oauth_state(secret: str, role: str = "candidate", ttl_seconds: int = 600) -> str:
    """Create an HMAC-SHA256 signed OAuth state token encoding intended role and expiry."""
    if not secret or not isinstance(secret, str):
        raise ValueError("OAuth state secret must not be empty")
    if role not in VALID_OAUTH_ROLES:
        raise ValueError("Invalid OAuth role")

    now = int(time.time())
    payload = {
        "role": role,
        "nonce": secrets.token_urlsafe(16),
        "iat": now,
        "exp": now + max(1, int(ttl_seconds)),
    }
    encoded = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64url_encode(signature)}"


def verify_oauth_state(secret: str, state: str, *, now: float | None = None) -> dict[str, Any]:
    """Verify HMAC-SHA256 signature, expiration, and role of an OAuth state token."""
    if not secret or not isinstance(secret, str):
        raise ValueError("OAuth state secret must not be empty")
    if not state or not isinstance(state, str):
        raise ValueError("Missing OAuth state")

    parts = state.split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError("Malformed OAuth state")

    encoded, sig_b64 = parts
    expected_sig = _b64url_encode(
        hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig_b64, expected_sig):
        raise ValueError("Invalid OAuth state signature")

    try:
        claims = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Malformed OAuth state payload") from exc

    if not isinstance(claims, dict):
        raise ValueError("OAuth state payload must be a JSON object")

    exp = claims.get("exp")
    if not isinstance(exp, (int, float)):
        raise ValueError("OAuth state missing expiration")

    current_time = time.time() if now is None else float(now)
    if current_time > float(exp):
        raise ValueError("OAuth state expired")

    role = claims.get("role")
    if role not in VALID_OAUTH_ROLES:
        raise ValueError("Invalid OAuth state role")

    return claims


class GoogleOAuthAdapter(IGoogleOAuthClient):
    """Concrete Google OAuth 2.0 / OIDC client via httpx."""

    AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

    def __init__(
        self,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        redirect_uri: str | None = None,
        timeout: float = 8.0,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._timeout = float(timeout)

    @property
    def client_id(self) -> str | None:
        raw = self._client_id if self._client_id is not None else os.getenv("GOOGLE_CLIENT_ID", "")
        clean = raw.strip()
        return clean or None

    @property
    def client_secret(self) -> str | None:
        raw = self._client_secret if self._client_secret is not None else os.getenv("GOOGLE_CLIENT_SECRET", "")
        clean = raw.strip()
        return clean or None

    @property
    def redirect_uri(self) -> str:
        raw = self._redirect_uri if self._redirect_uri is not None else os.getenv("GOOGLE_REDIRECT_URI", "")
        clean = raw.strip()
        return clean or DEFAULT_REDIRECT_URI

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def build_authorize_url(self, state: str, redirect_uri: str | None = None) -> str:
        if not self.is_configured():
            raise RuntimeError("Google OAuth is not configured")
        clean_state = (state or "").strip()
        if not clean_state:
            raise ValueError("OAuth state must not be empty")
        effective_redirect = (redirect_uri or self.redirect_uri).strip()
        params = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": effective_redirect,
                "response_type": "code",
                "scope": "openid email profile",
                "state": clean_state,
                "prompt": "select_account",
            }
        )
        return f"{self.AUTHORIZE_URL}?{params}"

    def exchange_code_for_userinfo(self, code: str, redirect_uri: str | None = None) -> GoogleUserInfo:
        if not self.is_configured():
            raise RuntimeError("Google OAuth is not configured")
        clean_code = (code or "").strip()
        if not clean_code:
            raise ValueError("Authorization code must not be empty")
        effective_redirect = (redirect_uri or self.redirect_uri).strip()

        try:
            with httpx.Client(timeout=self._timeout) as client:
                token_resp = client.post(
                    self.TOKEN_URL,
                    data={
                        "code": clean_code,
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                        "redirect_uri": effective_redirect,
                        "grant_type": "authorization_code",
                    },
                )
                token_resp.raise_for_status()
                token_data = token_resp.json()
                if not isinstance(token_data, dict):
                    raise ValueError("Google token response must be a JSON object")
                access_token = str(token_data.get("access_token") or "").strip()
                if not access_token:
                    raise ValueError("Google token response missing access_token")

                userinfo_resp = client.get(
                    self.USERINFO_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                userinfo_resp.raise_for_status()
                info = userinfo_resp.json()
        except httpx.TimeoutException as exc:
            raise RuntimeError("Google OAuth request timed out") from exc
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"Google OAuth upstream returned HTTP {exc.response.status_code}"
            ) from exc
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Google OAuth request failed: {exc}") from exc

        if not isinstance(info, dict):
            raise ValueError("Google userinfo payload must be a JSON object")
        sub = str(info.get("sub") or "").strip()
        email = str(info.get("email") or "").strip().lower()
        email_verified = bool(info.get("email_verified", False))
        raw_name = str(info.get("name") or "").strip()
        name = raw_name or (email.split("@", 1)[0] if "@" in email else "Google User")
        avatar_url = str(info.get("picture") or "").strip() or None
        if not sub or not email:
            raise ValueError("Google userinfo missing required sub or email")

        return GoogleUserInfo(
            sub=sub,
            email=email,
            email_verified=email_verified,
            name=name,
            avatar_url=avatar_url,
        )

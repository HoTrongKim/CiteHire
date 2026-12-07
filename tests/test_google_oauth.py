"""Tests for Google OAuth 2.0 / OIDC login, linking, HMAC state, and password guard."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

_TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + str(Path(_TMP.name) / "google_oauth_tests.db"))
os.environ.setdefault("JWT_SECRET", "google-oauth-test-only-jwt-secret-32-chars")
os.environ.setdefault("FILE_ROOT", _TMP.name)
os.environ.setdefault("REPLICA_HOSTS", "")
os.environ.setdefault("INTERNAL_API_TOKEN", "")

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import database
import main
from domain.ports import GoogleUserInfo
from infrastructure.google_oauth import GoogleOAuthAdapter, create_oauth_state, verify_oauth_state


def _make_expired_state(secret: str, role: str = "candidate") -> str:
    payload = {
        "role": role,
        "nonce": "expired-nonce",
        "iat": 1000,
        "exp": 1001,
    }
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    sig = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{encoded}.{sig_b64}"


class GoogleOAuthTest(unittest.TestCase):
    def setUp(self) -> None:
        main._reset_rate_limiter()
        self.client = TestClient(main.app)

    def test_google_config_enabled_and_disabled(self) -> None:
        with patch.object(main, "google_oauth", GoogleOAuthAdapter(client_id="", client_secret="")):
            resp = self.client.get("/auth/google/config")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json(), {"enabled": False, "client_id": None})

        with patch.object(
            main,
            "google_oauth",
            GoogleOAuthAdapter(client_id="cid-123.apps.googleusercontent.com", client_secret="secret-xyz"),
        ):
            resp = self.client.get("/auth/google/config")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(
                resp.json(),
                {"enabled": True, "client_id": "cid-123.apps.googleusercontent.com"},
            )

    def test_google_url_roles_and_invalid_role_rejected(self) -> None:
        adapter = GoogleOAuthAdapter(
            client_id="cid-url.apps.googleusercontent.com",
            client_secret="secret-url",
            redirect_uri="http://localhost:5173/login/callback",
        )
        with patch.object(main, "google_oauth", adapter):
            for role in ("candidate", "recruiter"):
                resp = self.client.get(f"/auth/google/url?role={role}")
                self.assertEqual(resp.status_code, 200)
                body = resp.json()
                self.assertTrue(
                    body["auth_url"].startswith("https://accounts.google.com/o/oauth2/v2/auth?")
                )
                self.assertIn("client_id=cid-url.apps.googleusercontent.com", body["auth_url"])
                claims = verify_oauth_state(main.SECRET, body["state"])
                self.assertEqual(claims["role"], role)

            bad = self.client.get("/auth/google/url?role=admin")
            self.assertEqual(bad.status_code, 400)

        with patch.object(main, "google_oauth", GoogleOAuthAdapter(client_id="", client_secret="")):
            disabled = self.client.get("/auth/google/url?role=candidate")
            self.assertEqual(disabled.status_code, 503)

    def test_oauth_state_hmac_roundtrip_and_tampered_or_expired_rejected(self) -> None:
        state = create_oauth_state(main.SECRET, role="recruiter", ttl_seconds=600)
        claims = verify_oauth_state(main.SECRET, state)
        self.assertEqual(claims["role"], "recruiter")

        # Tampered signature
        encoded, sig = state.split(".", 1)
        flipped_char = "A" if sig[0] != "A" else "B"
        tampered_state = f"{encoded}.{flipped_char}{sig[1:]}"
        with self.assertRaises(ValueError):
            verify_oauth_state(main.SECRET, tampered_state)

        # Expired state at future timestamp
        with self.assertRaises(ValueError):
            verify_oauth_state(main.SECRET, state, now=claims["exp"] + 10)

        adapter = GoogleOAuthAdapter(client_id="cid", client_secret="csec")
        with patch.object(main, "google_oauth", adapter):
            resp_tampered = self.client.post(
                "/auth/google/callback",
                json={"code": "fake-code", "state": tampered_state},
            )
            self.assertEqual(resp_tampered.status_code, 400)

            expired_state = _make_expired_state(main.SECRET, role="candidate")
            resp_expired = self.client.post(
                "/auth/google/callback",
                json={"code": "fake-code", "state": expired_state},
            )
            self.assertEqual(resp_expired.status_code, 400)

    def test_callback_creates_candidate_and_blocks_password_login(self) -> None:
        uid = uuid4().hex[:8]
        email = f"gcand-{uid}@example.com"
        sub = f"google-sub-cand-{uid}"
        avatar = f"https://lh3.googleusercontent.com/a/{uid}"

        adapter = GoogleOAuthAdapter(client_id="cid", client_secret="csec")
        state = create_oauth_state(main.SECRET, role="candidate")
        userinfo = GoogleUserInfo(
            sub=sub,
            email=email,
            email_verified=True,
            name="Google Candidate",
            avatar_url=avatar,
        )

        with patch.object(main, "google_oauth", adapter), patch.object(
            adapter, "exchange_code_for_userinfo", return_value=userinfo
        ):
            resp = self.client.post("/auth/google/callback", json={"code": "auth-code", "state": state})
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["role"], "candidate")
            self.assertEqual(body["auth_provider"], "google")
            self.assertEqual(body["avatar_url"], avatar)
            self.assertTrue(body["token"])

        me_resp = self.client.get("/me", headers={"Authorization": f"Bearer {body['token']}"})
        self.assertEqual(me_resp.status_code, 200)
        self.assertEqual(me_resp.json()["auth_provider"], "google")
        self.assertEqual(me_resp.json()["avatar_url"], avatar)

        # Password login on Google-only (!google-oauth) account must fail with 401
        pw_resp = self.client.post(
            "/auth/login",
            json={"email": email, "password": "!google-oauth"},
        )
        self.assertEqual(pw_resp.status_code, 401)
        pw_resp2 = self.client.post(
            "/auth/login",
            json={"email": email, "password": "any-password"},
        )
        self.assertEqual(pw_resp2.status_code, 401)

    def test_callback_creates_recruiter_with_org_and_membership(self) -> None:
        uid = uuid4().hex[:8]
        email = f"ghr-{uid}@example.com"
        sub = f"google-sub-hr-{uid}"
        recruiter_name = f"HR Studio {uid}"

        adapter = GoogleOAuthAdapter(client_id="cid", client_secret="csec")
        state = create_oauth_state(main.SECRET, role="recruiter")
        userinfo = GoogleUserInfo(
            sub=sub,
            email=email,
            email_verified=True,
            name=recruiter_name,
            avatar_url=None,
        )

        with patch.object(main, "google_oauth", adapter), patch.object(
            adapter, "exchange_code_for_userinfo", return_value=userinfo
        ):
            resp = self.client.post("/auth/google/callback", json={"code": "hr-code", "state": state})
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["role"], "recruiter")
            self.assertEqual(body["auth_provider"], "google")
            self.assertIsNotNone(body["org_id"])

        with Session(database.engine) as db:
            org = db.get(database.Organization, body["org_id"])
            self.assertIsNotNone(org)
            self.assertEqual(org.name, recruiter_name)
            membership = db.scalar(
                select(database.Membership).where(
                    database.Membership.org_id == org.id,
                    database.Membership.user_id == body["id"],
                )
            )
            self.assertIsNotNone(membership)
            self.assertEqual(membership.role, "recruiter")
            self.assertEqual(membership.status, "active")

    def test_callback_links_existing_local_email_when_verified(self) -> None:
        uid = uuid4().hex[:8]
        email = f"local-link-{uid}@example.com"
        reg = self.client.post(
            "/auth/register",
            json={"email": email, "password": "local-password-123", "name": "Local User", "role": "candidate"},
        )
        self.assertEqual(reg.status_code, 200)
        login_local = self.client.post(
            "/auth/login",
            json={"email": email, "password": "local-password-123"},
        )
        self.assertEqual(login_local.status_code, 200)
        local_id = login_local.json()["id"]

        sub = f"google-link-sub-{uid}"
        avatar = f"https://lh3.googleusercontent.com/a/linked-{uid}"
        adapter = GoogleOAuthAdapter(client_id="cid", client_secret="csec")
        state = create_oauth_state(main.SECRET, role="candidate")
        userinfo = GoogleUserInfo(
            sub=sub,
            email=email,
            email_verified=True,
            name="Local User",
            avatar_url=avatar,
        )

        with patch.object(main, "google_oauth", adapter), patch.object(
            adapter, "exchange_code_for_userinfo", return_value=userinfo
        ):
            resp = self.client.post("/auth/google/callback", json={"code": "link-code", "state": state})
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["id"], local_id)
            self.assertEqual(body["avatar_url"], avatar)

        with Session(database.engine) as db:
            user = db.get(database.User, local_id)
            self.assertIsNotNone(user)
            self.assertEqual(user.google_sub, sub)

        # Local password login still works after linking
        login_resp = self.client.post(
            "/auth/login",
            json={"email": email, "password": "local-password-123"},
        )
        self.assertEqual(login_resp.status_code, 200)

    def test_callback_rejects_unverified_email_and_disabled_user(self) -> None:
        uid = uuid4().hex[:8]
        adapter = GoogleOAuthAdapter(client_id="cid", client_secret="csec")
        state = create_oauth_state(main.SECRET, role="candidate")

        unverified = GoogleUserInfo(
            sub=f"unverified-{uid}",
            email=f"unverified-{uid}@example.com",
            email_verified=False,
            name="Unverified",
        )
        with patch.object(main, "google_oauth", adapter), patch.object(
            adapter, "exchange_code_for_userinfo", return_value=unverified
        ):
            resp = self.client.post("/auth/google/callback", json={"code": "c1", "state": state})
            self.assertEqual(resp.status_code, 401)

        # Disabled user matched by existing email
        disabled_email = f"disabled-{uid}@example.com"
        reg = self.client.post(
            "/auth/register",
            json={"email": disabled_email, "password": "pw-disabled-123", "name": "Disabled", "role": "candidate"},
        )
        self.assertEqual(reg.status_code, 200)
        login_dis = self.client.post(
            "/auth/login",
            json={"email": disabled_email, "password": "pw-disabled-123"},
        )
        self.assertEqual(login_dis.status_code, 200)
        uid_db = login_dis.json()["id"]
        with Session(database.engine) as db:
            user = db.get(database.User, uid_db)
            user.active = False
            user.status = "disabled"
            db.commit()

        disabled_info = GoogleUserInfo(
            sub=f"disabled-sub-{uid}",
            email=disabled_email,
            email_verified=True,
            name="Disabled",
        )
        with patch.object(main, "google_oauth", adapter), patch.object(
            adapter, "exchange_code_for_userinfo", return_value=disabled_info
        ):
            resp_disabled = self.client.post("/auth/google/callback", json={"code": "c2", "state": state})
            self.assertEqual(resp_disabled.status_code, 401)


if __name__ == "__main__":
    unittest.main()

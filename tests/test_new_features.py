"""Tests for xKiro LLM config fallback, runtime AI model switching, CV multi-versioning, org creation, and admin services."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

_TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + str(Path(_TMP.name) / "new_features_tests.db"))
os.environ.setdefault("JWT_SECRET", "new-features-test-only-jwt-secret-32-chars")
os.environ.setdefault("FILE_ROOT", _TMP.name)
os.environ.setdefault("REPLICA_HOSTS", "")
os.environ.setdefault("INTERNAL_API_TOKEN", "")

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from docx import Document
from fastapi.testclient import TestClient
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

import database
import main
import rag
from infrastructure.llm_adapters import OpenAILLMAdapter
from infrastructure.repositories import SQLAlchemyRepositoryAdapter


def _make_docx_bytes(text: str) -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _register_and_auth(client: TestClient, email: str, name: str, role: str) -> dict[str, str]:
    reg = client.post(
        "/auth/register",
        json={"email": email, "password": "test-password-123", "name": name, "role": role},
    )
    assert reg.status_code == 200, reg.text
    login = client.post("/auth/login", json={"email": email, "password": "test-password-123"})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['token']}"}


def _create_admin_headers(uid: str) -> dict[str, str]:
    email = f"admin-{uid}@example.com"
    with Session(database.engine) as db:
        repo = SQLAlchemyRepositoryAdapter(db)
        repo.create_user(
            email=email,
            name=f"Admin {uid}",
            password_hash=main.passwords.hash("admin-password-123"),
            role="admin",
        )
        db.commit()
    client = TestClient(main.app)
    login = client.post("/auth/login", json={"email": email, "password": "admin-password-123"})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['token']}"}


class NewFeaturesTest(unittest.TestCase):
    def setUp(self) -> None:
        main._reset_rate_limiter()
        self.client = TestClient(main.app)
        self.rag_client = TestClient(rag.app)

    def test_xkiro_env_fallback_on_openai_llm_adapter(self) -> None:
        env = {
            "OPENAI_API_KEY": "",
            "OPENAI_BASE_URL": "",
            "OPENAI_MODEL": "",
            "XKIRO_API_KEY": "",
            "LLM_BASE_URL": "https://api.xkiro.com/v1",
            "LLM_API_KEY": "xkiro-fallback-test-key",
            "LLM_MODEL": "cohere/command-a",
            "LLM_AVAILABLE_MODELS": "cohere/command-a,cohere/command-a-plus,cohere/command-a-vision",
            "VISION_LLM_MODEL": "cohere/command-a-vision",
        }
        with patch.dict(os.environ, env, clear=False):
            adapter = OpenAILLMAdapter()
            self.assertTrue(adapter.is_configured())
            self.assertEqual(adapter.model, "cohere/command-a")
            self.assertEqual(adapter.model_version, "openai:cohere/command-a")
            self.assertEqual(
                adapter.available_models,
                ["cohere/command-a", "cohere/command-a-plus", "cohere/command-a-vision"],
            )
            self.assertEqual(adapter.vision_model, "cohere/command-a-vision")
            health = adapter.health()
            self.assertEqual(health["model"], "cohere/command-a")
            self.assertEqual(health["vision_model"], "cohere/command-a-vision")

            with patch(
                "infrastructure.llm_adapters.resilient_json_request",
                return_value={"choices": [{"message": {"content": '{"findings": []}'}}]},
            ) as mock_req:
                res = adapter.generate_json("sys", {"k": "v"})
                self.assertEqual(res, {"findings": []})
                self.assertEqual(mock_req.call_args.args[1], "https://api.xkiro.com/v1/chat/completions")
                self.assertEqual(
                    mock_req.call_args.kwargs["headers"]["Authorization"],
                    "Bearer xkiro-fallback-test-key",
                )
                self.assertEqual(mock_req.call_args.kwargs["json"]["model"], "cohere/command-a")

            # Also verify xKiro default model when LLM_MODEL is omitted
            with patch.dict(os.environ, {"LLM_MODEL": ""}, clear=False):
                default_adapter = OpenAILLMAdapter()
                self.assertEqual(default_adapter.model, "cohere/command-a")

    def test_runtime_ai_model_switch_internal_and_admin_endpoints(self) -> None:
        uid = uuid4().hex[:8]
        admin_hdrs = _create_admin_headers(uid)
        cand_hdrs = _register_and_auth(self.client, f"cand-m-{uid}@example.com", "Cand M", "candidate")

        # Non-admin forbidden
        forbid = self.client.put("/admin/ai-model", headers=cand_hdrs, json={"model": "cohere/command-a-plus"})
        self.assertEqual(forbid.status_code, 403)

        test_adapter = OpenAILLMAdapter(
            api_key="test-key",
            model="cohere/command-a",
            base_url="https://api.xkiro.com/v1",
            available_models=["cohere/command-a", "cohere/command-a-plus", "cohere/command-a-vision"],
            vision_model="cohere/command-a-vision",
        )
        with patch.object(rag, "_llm_adapter", test_adapter):
            # Direct /internal/ai-model pass & 422 reject
            ok_internal = self.rag_client.put("/internal/ai-model", json={"model": "cohere/command-a-plus"})
            self.assertEqual(ok_internal.status_code, 200)
            self.assertEqual(ok_internal.json()["model"], "cohere/command-a-plus")
            self.assertEqual(ok_internal.json()["model_version"], "openai:cohere/command-a-plus")

            bad_internal = self.rag_client.put("/internal/ai-model", json={"model": "not-in-allowlist"})
            self.assertEqual(bad_internal.status_code, 422)

            # Proxy via PUT /admin/ai-model
            def _rag_put_bridge(url, **kwargs):
                path = "/" + url.split("://", 1)[1].split("/", 1)[1]
                return self.rag_client.put(path, headers=kwargs.get("headers"), json=kwargs.get("json"))

            with patch.object(main.httpx, "put", side_effect=_rag_put_bridge):
                ok_admin = self.client.put(
                    "/admin/ai-model",
                    headers=admin_hdrs,
                    json={"model": "cohere/command-a-vision"},
                )
                self.assertEqual(ok_admin.status_code, 200)
                self.assertEqual(ok_admin.json()["model"], "cohere/command-a-vision")
                self.assertEqual(test_adapter.model, "cohere/command-a-vision")

                bad_admin = self.client.put(
                    "/admin/ai-model",
                    headers=admin_hdrs,
                    json={"model": "disallowed-model"},
                )
                self.assertEqual(bad_admin.status_code, 422)

    def test_cv_multiversion_preserves_pinned_application_version_and_acl(self) -> None:
        uid = uuid4().hex[:8]
        hr_hdrs = _register_and_auth(self.client, f"hr-cv-{uid}@example.com", "HR CV", "recruiter")
        cand_a_hdrs = _register_and_auth(self.client, f"canda-{uid}@example.com", "Cand A", "candidate")
        cand_b_hdrs = _register_and_auth(self.client, f"candb-{uid}@example.com", "Cand B", "candidate")
        admin_hdrs = _create_admin_headers(f"cv-{uid}")

        job_resp = self.client.post("/jobs", headers=hr_hdrs, json={"title": "Backend", "description": "Python\nSQL"})
        self.assertEqual(job_resp.status_code, 200)
        job_id = job_resp.json()["id"]

        v1_bytes = _make_docx_bytes("Candidate CV version 1 with Python experience.")
        cv_resp = self.client.post(
            "/cvs",
            headers=cand_a_hdrs,
            files={"file": ("resume_v1.docx", v1_bytes)},
        )
        self.assertEqual(cv_resp.status_code, 202)
        cv_id = cv_resp.json()["id"]
        v1_id = cv_resp.json()["cv_version_id"]

        app_resp = self.client.post("/applications", headers=cand_a_hdrs, json={"job_id": job_id, "cv_id": cv_id})
        self.assertEqual(app_resp.status_code, 200)
        app_id = app_resp.json()["id"]
        self.assertEqual(app_resp.json()["cv_version_id"], v1_id)

        # Upload v2
        v2_bytes = _make_docx_bytes("Candidate CV version 2 with Python and Kubernetes.")
        ver_resp = self.client.post(
            f"/cvs/{cv_id}/versions",
            headers=cand_a_hdrs,
            files={"file": ("resume_v2.docx", v2_bytes)},
        )
        self.assertEqual(ver_resp.status_code, 202)
        ver_body = ver_resp.json()
        self.assertEqual(ver_body["id"], cv_id)
        self.assertEqual(ver_body["version_no"], 2)
        v2_id = ver_body["cv_version_id"]
        self.assertNotEqual(v2_id, v1_id)

        # Earlier application MUST keep pinned cv_version_id == v1_id
        with Session(database.engine) as db:
            app_row = db.get(database.Application, app_id)
            self.assertIsNotNone(app_row)
            self.assertEqual(app_row.cv_version_id, v1_id)

        # Owner & Admin allowed to list versions
        owner_versions = self.client.get(f"/cvs/{cv_id}/versions", headers=cand_a_hdrs)
        self.assertEqual(owner_versions.status_code, 200)
        v_list = owner_versions.json()
        self.assertEqual([v["version_no"] for v in v_list], [2, 1])
        self.assertEqual([v["id"] for v in v_list], [v2_id, v1_id])

        admin_versions = self.client.get(f"/cvs/{cv_id}/versions", headers=admin_hdrs)
        self.assertEqual(admin_versions.status_code, 200)
        self.assertEqual(len(admin_versions.json()), 2)

        # Other candidate & recruiter denied 404
        self.assertEqual(self.client.get(f"/cvs/{cv_id}/versions", headers=cand_b_hdrs).status_code, 404)
        self.assertEqual(self.client.get(f"/cvs/{cv_id}/versions", headers=hr_hdrs).status_code, 404)

    def test_admin_create_organization_permissions(self) -> None:
        uid = uuid4().hex[:8]
        admin_hdrs = _create_admin_headers(f"org-{uid}")
        cand_hdrs = _register_and_auth(self.client, f"cand-org-{uid}@example.com", "Cand Org", "candidate")
        hr_hdrs = _register_and_auth(self.client, f"hr-org-{uid}@example.com", "HR Org", "recruiter")

        self.assertEqual(
            self.client.post("/admin/organizations", headers=cand_hdrs, json={"name": "Nope"}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/admin/organizations", headers=hr_hdrs, json={"name": "Nope2"}).status_code,
            403,
        )

        org_name = f"Acme AI {uid}"
        ok = self.client.post("/admin/organizations", headers=admin_hdrs, json={"name": org_name})
        self.assertEqual(ok.status_code, 200)
        body = ok.json()
        self.assertEqual(body["name"], org_name)
        self.assertEqual(body["status"], "active")
        self.assertIsInstance(body["id"], int)

        with Session(database.engine) as db:
            row = db.scalar(select(database.Organization).where(database.Organization.id == body["id"]))
            self.assertIsNotNone(row)
            self.assertEqual(row.name, org_name)

    def test_admin_services_rag_metadata_and_queue_fallback_without_hang(self) -> None:
        uid = uuid4().hex[:8]
        admin_hdrs = _create_admin_headers(f"svc-{uid}")

        test_adapter = OpenAILLMAdapter(
            api_key="test-key",
            model="cohere/command-a",
            base_url="https://api.xkiro.com/v1",
            available_models=["cohere/command-a", "cohere/command-a-plus"],
            vision_model="cohere/command-a-vision",
        )

        def _rag_get_bridge(url, **kwargs):
            path = "/" + url.split("://", 1)[1].split("/", 1)[1]
            return self.rag_client.get(path)

        with patch.object(rag, "_llm_adapter", test_adapter), patch.object(
            main.httpx, "get", side_effect=_rag_get_bridge
        ):
            with patch.dict(os.environ, {"RABBITMQ_URL": ""}, clear=False):
                resp_outbox = self.client.get("/admin/services", headers=admin_hdrs)
                self.assertEqual(resp_outbox.status_code, 200)
                data_outbox = resp_outbox.json()
                self.assertEqual(data_outbox["rag"]["llm_model"], "cohere/command-a")
                self.assertEqual(
                    data_outbox["rag"]["available_models"],
                    ["cohere/command-a", "cohere/command-a-plus"],
                )
                self.assertEqual(data_outbox["rag"]["vision_model"], "cohere/command-a-vision")
                self.assertEqual(data_outbox["queue"]["provider"], "outbox_polling")
                self.assertEqual(data_outbox["queue"]["status"], "available")

            # Unreachable RabbitMQ URL must fall back quickly without hanging
            with patch.dict(
                os.environ,
                {"RABBITMQ_URL": "amqp://guest:guest@127.0.0.1:59999/"},
                clear=False,
            ):
                t0 = time.monotonic()
                resp_rmq = self.client.get("/admin/services", headers=admin_hdrs)
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 5.0)
                self.assertEqual(resp_rmq.status_code, 200)
                data_rmq = resp_rmq.json()
                self.assertEqual(data_rmq["queue"]["provider"], "rabbitmq")
                self.assertEqual(data_rmq["queue"]["status"], "unavailable")
                self.assertEqual(data_rmq["queue"]["dlq_depth"], 0)

    def test_static_web_dir_spa_and_api_prefix_routing(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            root = Path(tmpdir)
            spa_dir = root / "static_web"
            assets_dir = spa_dir / "assets"
            assets_dir.mkdir(parents=True)
            (spa_dir / "index.html").write_text("<html><body>TalentBridge SPA</body></html>", encoding="utf-8")
            (assets_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
            (spa_dir / "robots.txt").write_text("User-agent: *\nDisallow:\n", encoding="utf-8")

            script = (
                "import sys\n"
                "from fastapi.testclient import TestClient\n"
                "import main\n"
                "client = TestClient(main.app)\n"
                "r_root = client.get('/')\n"
                "assert r_root.status_code == 200 and 'TalentBridge SPA' in r_root.text, r_root.text\n"
                "r_cb = client.get('/login/callback?code=abc&state=xyz')\n"
                "assert r_cb.status_code == 200 and 'TalentBridge SPA' in r_cb.text, r_cb.text\n"
                "r_asset = client.get('/assets/app.js')\n"
                "assert r_asset.status_code == 200 and \"console.log('ok')\" in r_asset.text, r_asset.text\n"
                "r_robots = client.get('/robots.txt')\n"
                "assert r_robots.status_code == 200 and 'User-agent:' in r_robots.text, r_robots.text\n"
                "r_api_health = client.get('/api/health')\n"
                "assert r_api_health.status_code == 200 and r_api_health.json() == {'status': 'ok'}, r_api_health.text\n"
                "r_health = client.get('/health')\n"
                "assert r_health.status_code == 200 and r_health.json() == {'status': 'ok'}, r_health.text\n"
                "r_gcfg = client.get('/api/auth/google/config')\n"
                "assert r_gcfg.status_code == 200 and 'enabled' in r_gcfg.json(), r_gcfg.text\n"
                "assert client.get('/internal/nonexistent').status_code == 404\n"
                "assert client.get('/api/api/anything').status_code == 404\n"
                "main.engine.dispose()\n"
            )
            env = os.environ.copy()
            env["DATABASE_URL"] = "sqlite:///" + str(root / "spa_test.db")
            env["JWT_SECRET"] = "spa-test-only-jwt-secret-minimum-32-chars"
            env["FILE_ROOT"] = str(root / "files")
            env["STATIC_WEB_DIR"] = str(spa_dir)
            env["PYTHONPATH"] = str(REPO_ROOT / "backend")
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"SPA static hosting check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )


if __name__ == "__main__":
    unittest.main()

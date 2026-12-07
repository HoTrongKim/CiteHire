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
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import database
import main
import rag
import worker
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

    def test_withdraw_then_reapply_with_new_cv_delivers_to_recruiter(self) -> None:
        uid = uuid4().hex[:8]
        hr_hdrs = _register_and_auth(self.client, f"hr-reapply-{uid}@example.com", "HR Reapply", "recruiter")
        cand_hdrs = _register_and_auth(self.client, f"cand-reapply-{uid}@example.com", "Cand Reapply", "candidate")

        job_id = self.client.post(
            "/jobs",
            headers=hr_hdrs,
            json={"title": f"Python Role {uid}", "description": "Python\nFastAPI"},
        ).json()["id"]

        cv1_resp = self.client.post(
            "/cvs",
            headers=cand_hdrs,
            files={"file": ("cv1.docx", _make_docx_bytes("CV1: Junior Python developer."))},
        )
        self.assertEqual(cv1_resp.status_code, 202)
        cv1_id = cv1_resp.json()["id"]
        cv1_extract_job = cv1_resp.json()["job_id"]

        ap1 = self.client.post("/applications", headers=cand_hdrs, json={"job_id": job_id, "cv_id": cv1_id})
        self.assertEqual(ap1.status_code, 200, ap1.text)
        app1_id = ap1.json()["id"]
        app1_index_job = ap1.json()["job_id"]

        # Duplicate apply while active is rejected with 409
        dup1 = self.client.post("/applications", headers=cand_hdrs, json={"job_id": job_id, "cv_id": cv1_id})
        self.assertEqual(dup1.status_code, 409)

        # Withdraw first application
        with patch.object(main.httpx, "post", return_value=httpx.Response(200, request=httpx.Request("POST", "http://rag"))):
            wd = self.client.post(f"/applications/{app1_id}/withdraw", headers=cand_hdrs)
            self.assertEqual(wd.status_code, 200, wd.text)

        self.assertEqual(self.client.get(f"/applications/{app1_id}/candidate", headers=hr_hdrs).status_code, 404)
        hr_apps_after_wd = self.client.get("/applications", headers=hr_hdrs).json()
        self.assertFalse(any(a["id"] == app1_id for a in hr_apps_after_wd))

        # Upload a brand new CV2 and re-apply to the exact same job
        cv2_resp = self.client.post(
            "/cvs",
            headers=cand_hdrs,
            files={"file": ("cv2.docx", _make_docx_bytes("CV2: Senior Python and FastAPI engineer with 5 years experience."))},
        )
        self.assertEqual(cv2_resp.status_code, 202)
        cv2_id = cv2_resp.json()["id"]
        cv2_extract_job = cv2_resp.json()["job_id"]

        ap2 = self.client.post("/applications", headers=cand_hdrs, json={"job_id": job_id, "cv_id": cv2_id})
        self.assertEqual(ap2.status_code, 200, ap2.text)
        app2_id = ap2.json()["id"]
        app2_index_job = ap2.json()["job_id"]
        self.assertNotEqual(app2_id, app1_id)

        # Duplicate apply while app2 is active is rejected with 409
        dup2 = self.client.post("/applications", headers=cand_hdrs, json={"job_id": job_id, "cv_id": cv2_id})
        self.assertEqual(dup2.status_code, 409)

        # Recruiter sees app2 (CV2) and never sees app1
        hr_apps = self.client.get("/applications", headers=hr_hdrs).json()
        matching_job_apps = [a for a in hr_apps if a["job_id"] == job_id]
        self.assertEqual([a["id"] for a in matching_job_apps], [app2_id])
        self.assertEqual(matching_job_apps[0]["cv"], "cv2.docx")

        self.assertEqual(self.client.get(f"/applications/{app2_id}/candidate", headers=hr_hdrs).status_code, 200)
        self.assertEqual(self.client.get(f"/applications/{app2_id}/file", headers=hr_hdrs).status_code, 200)
        self.assertEqual(
            self.client.patch(
                f"/applications/{app2_id}",
                headers=hr_hdrs,
                json={"status": "in_review", "note": "Reviewed CV2"},
            ).status_code,
            200,
        )

        # Process extract + index jobs through worker via C18 Internal Backend API
        class _NoTimeoutAPIClient:
            def get(self, url, **kwargs):
                kwargs.pop("timeout", None)
                return self.test_client.get(url, **kwargs)

            def post(self, url, **kwargs):
                kwargs.pop("timeout", None)
                return self.test_client.post(url, **kwargs)

            def __init__(self, test_client: TestClient) -> None:
                self.test_client = test_client

        class _StubRAGClient:
            def put(self, url, **kwargs):
                return httpx.Response(200, request=httpx.Request("PUT", url), json={"indexed": True, "chunks": 1})

            def delete(self, url, **kwargs):
                return httpx.Response(200, request=httpx.Request("DELETE", url), json={"deleted": True})

            def post(self, url, **kwargs):
                return httpx.Response(200, request=httpx.Request("POST", url), json={"invalidated": 1})

        api_bridge = _NoTimeoutAPIClient(self.client)
        stub_rag = _StubRAGClient()
        self.assertTrue(worker.process_one(job_id=cv1_extract_job, api_client=api_bridge, rag_client=stub_rag))
        self.assertTrue(worker.process_one(job_id=app1_index_job, api_client=api_bridge, rag_client=stub_rag))
        self.assertTrue(worker.process_one(job_id=cv2_extract_job, api_client=api_bridge, rag_client=stub_rag))
        self.assertTrue(worker.process_one(job_id=app2_index_job, api_client=api_bridge, rag_client=stub_rag))

        # app1 remains permanently revoked; app2 can run AI report analysis
        self.assertEqual(self.client.get(f"/applications/{app1_id}/candidate", headers=hr_hdrs).status_code, 404)
        success_rag = httpx.Response(200, request=httpx.Request("POST", "http://rag/analysis"), json={"findings": []})
        with patch.object(main.httpx, "post", return_value=success_rag):
            rep = self.client.post(f"/applications/{app2_id}/reports", headers=hr_hdrs, json={})
            self.assertEqual(rep.status_code, 200, rep.text)

    def test_delete_cv_then_reapply_with_new_cv_and_version_cycle(self) -> None:
        uid = uuid4().hex[:8]
        hr_hdrs = _register_and_auth(self.client, f"hr-del-{uid}@example.com", "HR Del", "recruiter")
        cand_hdrs = _register_and_auth(self.client, f"cand-del-{uid}@example.com", "Cand Del", "candidate")

        job_id = self.client.post(
            "/jobs",
            headers=hr_hdrs,
            json={"title": f"Backend Role {uid}", "description": "Python\nPostgreSQL"},
        ).json()["id"]

        cv1_id = self.client.post(
            "/cvs",
            headers=cand_hdrs,
            files={"file": ("cv1.docx", _make_docx_bytes("CV1 to be deleted."))},
        ).json()["id"]
        app1_id = self.client.post("/applications", headers=cand_hdrs, json={"job_id": job_id, "cv_id": cv1_id}).json()["id"]

        # Delete CV1 -> auto-revokes app1
        with patch.object(main.httpx, "post", return_value=httpx.Response(200, request=httpx.Request("POST", "http://rag"))):
            del_resp = self.client.delete(f"/cvs/{cv1_id}", headers=cand_hdrs)
            self.assertEqual(del_resp.status_code, 200, del_resp.text)

        self.assertEqual(self.client.get(f"/applications/{app1_id}/candidate", headers=hr_hdrs).status_code, 404)
        self.assertEqual([a for a in self.client.get("/applications", headers=hr_hdrs).json() if a["job_id"] == job_id], [])
        hist1 = self.client.get(f"/applications/{app1_id}/history", headers=cand_hdrs).json()
        self.assertIn("withdrawn", [h["status"] for h in hist1])

        # Upload CV2 and re-apply to same job
        cv2_v1 = self.client.post(
            "/cvs",
            headers=cand_hdrs,
            files={"file": ("cv2_v1.docx", _make_docx_bytes("CV2 v1 content."))},
        ).json()
        cv2_id = cv2_v1["id"]

        ap2 = self.client.post("/applications", headers=cand_hdrs, json={"job_id": job_id, "cv_id": cv2_id})
        self.assertEqual(ap2.status_code, 200, ap2.text)
        app2_id = ap2.json()["id"]
        self.assertNotEqual(app2_id, app1_id)

        hr_apps_2 = [a for a in self.client.get("/applications", headers=hr_hdrs).json() if a["job_id"] == job_id]
        self.assertEqual([a["id"] for a in hr_apps_2], [app2_id])
        self.assertEqual(hr_apps_2[0]["cv"], "cv2_v1.docx")

        # 3rd cycle: withdraw app2, upload v2 for CV2, and re-apply with updated version
        with patch.object(main.httpx, "post", return_value=httpx.Response(200, request=httpx.Request("POST", "http://rag"))):
            self.assertEqual(self.client.post(f"/applications/{app2_id}/withdraw", headers=cand_hdrs).status_code, 200)

        ver2 = self.client.post(
            f"/cvs/{cv2_id}/versions",
            headers=cand_hdrs,
            files={"file": ("cv2_v2.docx", _make_docx_bytes("CV2 v2 updated content."))},
        )
        self.assertEqual(ver2.status_code, 202)
        v2_id = ver2.json()["cv_version_id"]

        ap3 = self.client.post("/applications", headers=cand_hdrs, json={"job_id": job_id, "cv_id": cv2_id})
        self.assertEqual(ap3.status_code, 200, ap3.text)
        app3_id = ap3.json()["id"]
        self.assertNotEqual(app3_id, app2_id)
        self.assertEqual(ap3.json()["cv_version_id"], v2_id)

        hr_apps_3 = [a for a in self.client.get("/applications", headers=hr_hdrs).json() if a["job_id"] == job_id]
        self.assertEqual([a["id"] for a in hr_apps_3], [app3_id])
        self.assertEqual(hr_apps_3[0]["cv_version_id"], v2_id)

    def test_legacy_sqlite_applications_unique_constraint_migration(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            db_path = Path(tmpdir) / "legacy_apps.db"
            legacy_engine = create_engine(f"sqlite:///{db_path}")
            try:
                with legacy_engine.begin() as conn:
                    conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(255))"))
                    conn.execute(text("CREATE TABLE organizations (id INTEGER PRIMARY KEY, name VARCHAR(255))"))
                    conn.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, title VARCHAR(255))"))
                    conn.execute(text("CREATE TABLE cvs (id INTEGER PRIMARY KEY, filename VARCHAR(255))"))
                    conn.execute(text("CREATE TABLE cv_versions (id INTEGER PRIMARY KEY, cv_id INTEGER REFERENCES cvs(id))"))
                    conn.execute(
                        text(
                            "CREATE TABLE applications ("
                            "id INTEGER PRIMARY KEY, "
                            "org_id INTEGER REFERENCES organizations(id), "
                            "job_id INTEGER NOT NULL REFERENCES jobs(id), "
                            "cv_id INTEGER NOT NULL REFERENCES cvs(id), "
                            "cv_version_id INTEGER REFERENCES cv_versions(id), "
                            "candidate_id INTEGER NOT NULL REFERENCES users(id), "
                            "status VARCHAR(30) NOT NULL DEFAULT 'submitted', "
                            "jd_revision_id INTEGER, "
                            "access_epoch INTEGER NOT NULL DEFAULT 1, "
                            "revoked_at TIMESTAMP, "
                            "created_at TIMESTAMP, "
                            "updated_at TIMESTAMP, "
                            "UNIQUE (job_id, candidate_id))"
                        )
                    )
                    conn.execute(
                        text(
                            "CREATE TABLE application_reviews ("
                            "id INTEGER PRIMARY KEY, "
                            "application_id INTEGER NOT NULL REFERENCES applications(id), "
                            "actor_id INTEGER NOT NULL REFERENCES users(id), "
                            "status VARCHAR(30) NOT NULL, "
                            "note TEXT DEFAULT '')"
                        )
                    )
                    conn.execute(
                        text(
                            "CREATE TABLE processing_tasks ("
                            "id INTEGER PRIMARY KEY, "
                            "cv_id INTEGER NOT NULL REFERENCES cvs(id), "
                            "application_id INTEGER REFERENCES applications(id), "
                            "kind VARCHAR(30) NOT NULL)"
                        )
                    )
                    conn.execute(text("INSERT INTO users (id, email) VALUES (1, 'cand@example.com')"))
                    conn.execute(text("INSERT INTO organizations (id, name) VALUES (1, 'Acme')"))
                    conn.execute(text("INSERT INTO jobs (id, title) VALUES (1, 'Eng')"))
                    conn.execute(text("INSERT INTO cvs (id, filename) VALUES (1, 'cv1.pdf'), (2, 'cv2.pdf')"))
                    conn.execute(text("INSERT INTO cv_versions (id, cv_id) VALUES (1, 1), (2, 2)"))
                    conn.execute(
                        text(
                            "INSERT INTO applications (id, org_id, job_id, cv_id, cv_version_id, candidate_id, status, access_epoch, revoked_at) "
                            "VALUES (1, 1, 1, 1, 1, 1, 'withdrawn', 2, '2026-12-01 00:00:00')"
                        )
                    )
                    conn.execute(
                        text("INSERT INTO application_reviews (id, application_id, actor_id, status, note) VALUES (1, 1, 1, 'withdrawn', 'old')")
                    )
                    conn.execute(
                        text("INSERT INTO processing_tasks (id, cv_id, application_id, kind) VALUES (1, 1, 1, 'purge_scope')")
                    )

                database._migrate_applications_unique_constraint(legacy_engine)

                with legacy_engine.begin() as conn:
                    # Existing row and child rows must remain intact, and child FK DDL must still point to `applications`
                    self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM applications")).scalar(), 1)
                    self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM application_reviews")).scalar(), 1)
                    self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM processing_tasks")).scalar(), 1)

                    rev_sql = conn.execute(
                        text("SELECT sql FROM sqlite_master WHERE type='table' AND name='application_reviews'")
                    ).scalar()
                    task_sql = conn.execute(
                        text("SELECT sql FROM sqlite_master WHERE type='table' AND name='processing_tasks'")
                    ).scalar()
                    self.assertIn("REFERENCES applications", rev_sql)
                    self.assertNotIn("_applications_migrated", rev_sql)
                    self.assertIn("REFERENCES applications", task_sql)
                    self.assertNotIn("_applications_migrated", task_sql)

                    # Re-applying after withdrawal now succeeds with a new row
                    conn.execute(
                        text(
                            "INSERT INTO applications (id, org_id, job_id, cv_id, cv_version_id, candidate_id, status, access_epoch, revoked_at) "
                            "VALUES (2, 1, 1, 2, 2, 1, 'submitted', 1, NULL)"
                        )
                    )

                # Second active application for the same (job_id, candidate_id) must be blocked by partial unique index
                with self.assertRaises(IntegrityError):
                    with legacy_engine.begin() as conn:
                        conn.execute(
                            text(
                                "INSERT INTO applications (id, org_id, job_id, cv_id, cv_version_id, candidate_id, status, access_epoch, revoked_at) "
                                "VALUES (3, 1, 1, 2, 2, 1, 'submitted', 1, NULL)"
                            )
                        )
            finally:
                legacy_engine.dispose()

    def test_hr_status_update_and_direct_notify_delivered_to_candidate_with_acl(self) -> None:
        uid = uuid4().hex[:8]
        hr_a_hdrs = _register_and_auth(self.client, f"hr-notif-a-{uid}@example.com", "HR Notif A", "recruiter")
        hr_b_hdrs = _register_and_auth(self.client, f"hr-notif-b-{uid}@example.com", "HR Notif B", "recruiter")
        cand_a_hdrs = _register_and_auth(self.client, f"cand-notif-a-{uid}@example.com", "Cand Notif A", "candidate")
        cand_b_hdrs = _register_and_auth(self.client, f"cand-notif-b-{uid}@example.com", "Cand Notif B", "candidate")

        job_id = self.client.post(
            "/jobs",
            headers=hr_a_hdrs,
            json={"title": f"Senior Python {uid}", "description": "Python\nFastAPI"},
        ).json()["id"]
        cv_id = self.client.post(
            "/cvs",
            headers=cand_a_hdrs,
            files={"file": ("notif_cv.docx", _make_docx_bytes("Experienced Python FastAPI developer."))},
        ).json()["id"]
        app_id = self.client.post("/applications", headers=cand_a_hdrs, json={"job_id": job_id, "cv_id": cv_id}).json()["id"]

        # 1. PATCH /applications/{id} auto-creates a status_update notification for the candidate
        patch_resp = self.client.patch(
            f"/applications/{app_id}",
            headers=hr_a_hdrs,
            json={"status": "shortlisted", "note": "Hồ sơ rất phù hợp, mời bạn sang vòng phỏng vấn."},
        )
        self.assertEqual(patch_resp.status_code, 200, patch_resp.text)

        cand_notifs_1 = self.client.get("/notifications", headers=cand_a_hdrs).json()
        self.assertEqual(cand_notifs_1["unread_count"], 1)
        self.assertEqual(len(cand_notifs_1["items"]), 1)
        self.assertEqual(cand_notifs_1["items"][0]["kind"], "status_update")
        self.assertEqual(cand_notifs_1["items"][0]["status"], "shortlisted")
        self.assertIn("vòng phỏng vấn", cand_notifs_1["items"][0]["message"])

        cand_apps = [a for a in self.client.get("/applications", headers=cand_a_hdrs).json() if a["id"] == app_id]
        self.assertEqual(len(cand_apps), 1)
        self.assertEqual(cand_apps[0]["unread_notifications"], 1)
        self.assertIn("vòng phỏng vấn", cand_apps[0]["latest_note"])

        # 2. Direct HR notification (interview_invite)
        direct_resp = self.client.post(
            f"/applications/{app_id}/notify",
            headers=hr_a_hdrs,
            json={
                "kind": "interview_invite",
                "title": "Mời phỏng vấn vòng 1 - Thứ 5 14:00",
                "message": "Mời bạn tham gia phỏng vấn kỹ thuật cùng Tech Lead.",
            },
        )
        self.assertEqual(direct_resp.status_code, 200, direct_resp.text)
        n2_id = direct_resp.json()["id"]

        # Both HR and Candidate see both notifications for this application
        app_notifs_hr = self.client.get(f"/applications/{app_id}/notifications", headers=hr_a_hdrs).json()
        app_notifs_cand = self.client.get(f"/applications/{app_id}/notifications", headers=cand_a_hdrs).json()
        self.assertEqual(len(app_notifs_hr), 2)
        self.assertEqual(len(app_notifs_cand), 2)
        self.assertEqual(self.client.get("/notifications", headers=cand_a_hdrs).json()["unread_count"], 2)

        # 3. ACL & IDOR checks
        self.assertEqual(
            self.client.post(
                f"/applications/{app_id}/notify",
                headers=hr_b_hdrs,
                json={"kind": "hr_message", "title": "Cross-org", "message": "Denied"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(f"/applications/{app_id}/notifications", headers=hr_b_hdrs).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                f"/applications/{app_id}/notify",
                headers=cand_a_hdrs,
                json={"kind": "hr_message", "title": "Self", "message": "Forbidden"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(f"/applications/{app_id}/notifications", headers=cand_b_hdrs).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(f"/notifications/{n2_id}/read", headers=cand_b_hdrs).status_code,
            404,
        )

        # 4. Candidate marks 1 read, then marks all read
        read_one = self.client.post(f"/notifications/{n2_id}/read", headers=cand_a_hdrs)
        self.assertEqual(read_one.status_code, 200, read_one.text)
        self.assertEqual(read_one.json()["unread_count"], 1)

        read_all = self.client.post("/notifications/read-all", headers=cand_a_hdrs)
        self.assertEqual(read_all.status_code, 200, read_all.text)
        self.assertEqual(read_all.json()["unread_count"], 0)
        self.assertEqual(self.client.get("/notifications", headers=cand_a_hdrs).json()["unread_count"], 0)

        # 5. After withdrawal, HR can no longer notify the withdrawn application
        with patch.object(main.httpx, "post", return_value=httpx.Response(200, request=httpx.Request("POST", "http://rag"))):
            self.assertEqual(self.client.post(f"/applications/{app_id}/withdraw", headers=cand_a_hdrs).status_code, 200)
        self.assertEqual(
            self.client.post(
                f"/applications/{app_id}/notify",
                headers=hr_a_hdrs,
                json={"kind": "hr_message", "title": "After withdraw", "message": "Should 404"},
            ).status_code,
            404,
        )

    def test_close_and_reopen_job_with_acl(self) -> None:
        uid = uuid4().hex[:8]
        hr_a_hdrs = _register_and_auth(self.client, f"hr-reopen-a-{uid}@example.com", "HR Reopen A", "recruiter")
        hr_b_hdrs = _register_and_auth(self.client, f"hr-reopen-b-{uid}@example.com", "HR Reopen B", "recruiter")
        cand_hdrs = _register_and_auth(self.client, f"cand-reopen-{uid}@example.com", "Cand Reopen", "candidate")

        job_id = self.client.post(
            "/jobs",
            headers=hr_a_hdrs,
            json={"title": f"Reopen Role {uid}", "description": "Python\nFastAPI"},
        ).json()["id"]

        # Close job -> disappears from public open jobs
        self.assertEqual(self.client.delete(f"/jobs/{job_id}", headers=hr_a_hdrs).status_code, 200)
        self.assertFalse(any(j["id"] == job_id for j in self.client.get("/jobs").json()))

        # Cross-org HR and candidate cannot reopen
        self.assertEqual(self.client.post(f"/jobs/{job_id}/reopen", headers=hr_b_hdrs).status_code, 404)
        self.assertEqual(self.client.post(f"/jobs/{job_id}/reopen", headers=cand_hdrs).status_code, 403)

        # Owner HR reopens via POST /jobs/{id}/reopen -> visible again without creating duplicate version
        reopen_resp = self.client.post(f"/jobs/{job_id}/reopen", headers=hr_a_hdrs)
        self.assertEqual(reopen_resp.status_code, 200, reopen_resp.text)
        self.assertEqual(reopen_resp.json()["status"], "open")
        self.assertTrue(any(j["id"] == job_id for j in self.client.get("/jobs").json()))

        # Close again, then reopen & update via PUT /jobs/{id}
        self.assertEqual(self.client.delete(f"/jobs/{job_id}", headers=hr_a_hdrs).status_code, 200)
        put_resp = self.client.put(
            f"/jobs/{job_id}",
            headers=hr_a_hdrs,
            json={"title": f"Reopen Role {uid} v2", "description": "Python\nFastAPI\nDocker", "status": "open"},
        )
        self.assertEqual(put_resp.status_code, 200, put_resp.text)
        self.assertEqual(put_resp.json()["status"], "open")
        self.assertEqual(put_resp.json()["version_no"], 2)


if __name__ == "__main__":
    unittest.main()

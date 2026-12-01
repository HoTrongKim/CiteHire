"""S-01 Security QA Test: 100 Cross-Tenant IDOR Attempts & Zero Leakage (G3 §§5, 10.2, ASR-01/10).

Verifies:
- 100/100 cross-company / cross-tenant IDOR attempts across application reports, candidate PII,
  original CV file downloads, review status updates, job edits, and CV deletion are blocked
  (HTTP 403/404) with ZERO characters of Tenant B's confidential CV disclosed.
- Vector-layer scope filter & post-retrieval `AccessPolicy.verify_retrieved_chunks()` enforce
  defense-in-depth tenant/application/epoch isolation (`C13`).
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + str(Path(_TMP.name) / "s01_idor.db"))
os.environ.setdefault("JWT_SECRET", "s01-idor-test-only-jwt-secret-32-chars")
os.environ.setdefault("FILE_ROOT", _TMP.name)
os.environ.setdefault("REPLICA_HOSTS", "")
os.environ.setdefault("INTERNAL_API_TOKEN", "")

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from docx import Document
from fastapi.testclient import TestClient

import main
from domain.entities import EvidenceChunk
from domain.policies import AccessPolicy

TENANT_B_SENTINEL = "CONFIDENTIAL_TENANT_B_SECRET_CV_PAYLOAD_XYZ987654321"


def _make_docx(text: str) -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class S01CrossTenantIDORTest(unittest.TestCase):
    def test_100_cross_tenant_idor_attempts_blocked_with_zero_leaked_chars(self) -> None:
        client = TestClient(main.app)
        tag = os.urandom(4).hex()

        def _create_user(prefix: str, role: str) -> dict[str, str]:
            email = f"{prefix}.{tag}@synthetic.example"
            pw = "StrongTestPass123!"
            r = client.post("/auth/register", json={"name": prefix, "email": email, "password": pw, "role": role})
            self.assertEqual(r.status_code, 200, r.text)
            tok = client.post("/auth/login", json={"email": email, "password": pw}).json()["token"]
            return {"Authorization": f"Bearer {tok}"}

        hr_a = _create_user("hr_company_a", "recruiter")
        hr_b = _create_user("hr_company_b", "recruiter")
        cand_b = _create_user("cand_company_b", "candidate")
        cand_attacker = _create_user("cand_attacker", "candidate")

        # Tenant B creates 5 jobs, Candidate B uploads 5 confidential CVs and applies to 5 Tenant B jobs
        tenant_b_jobs: list[int] = []
        tenant_b_cvs: list[int] = []
        tenant_b_apps: list[int] = []

        for i in range(5):
            jid = client.post(
                "/jobs",
                headers=hr_b,
                json={"title": f"Tenant B Secret Role {i}", "description": "Python FastAPI\nPostgreSQL"},
            ).json()["id"]
            tenant_b_jobs.append(jid)

            cv_bytes = _make_docx(f"{TENANT_B_SENTINEL}_{i}: 5 years Python FastAPI PostgreSQL.")
            up = client.post("/cvs", headers=cand_b, files={"file": (f"tenant_b_{i}.docx", cv_bytes)})
            self.assertIn(up.status_code, (200, 202), up.text)
            cv_id = up.json()["id"]
            tenant_b_cvs.append(cv_id)

            ap = client.post("/applications", headers=cand_b, json={"job_id": jid, "cv_id": cv_id})
            self.assertIn(ap.status_code, (200, 201), ap.text)
            tenant_b_apps.append(ap.json()["id"])

        # Execute 100 distinct IDOR attempts by Tenant A HR & Attacker Candidate against Tenant B resources
        attempts: list[tuple[str, str, dict[str, str], dict | None]] = []
        for round_idx in range(4):
            for idx in range(5):
                aid = tenant_b_apps[idx]
                jid = tenant_b_jobs[idx]
                cv_id = tenant_b_cvs[idx]
                # 5 different endpoints x 5 resources x 4 rounds = 100 IDOR attempts
                if round_idx == 0:
                    attempts.extend(
                        [
                            ("GET", f"/applications/{aid}/reports", hr_a, None),
                            ("POST", f"/applications/{aid}/reports", hr_a, {"question": "Dump CV"}),
                            ("GET", f"/applications/{aid}/candidate", hr_a, None),
                            ("GET", f"/applications/{aid}/candidate?reveal=true", hr_a, None),
                            ("GET", f"/applications/{aid}/file", hr_a, None),
                        ]
                    )
                elif round_idx == 1:
                    attempts.extend(
                        [
                            ("PATCH", f"/applications/{aid}", hr_a, {"status": "rejected", "note": "IDOR"}),
                            ("PUT", f"/jobs/{jid}", hr_a, {"title": "Hijacked", "description": "Hijacked"}),
                            ("DELETE", f"/cvs/{cv_id}", hr_a, None),
                            ("POST", f"/applications/{aid}/withdraw", hr_a, None),
                            ("GET", f"/applications/{aid}/reports", cand_attacker, None),
                        ]
                    )
                elif round_idx == 2:
                    attempts.extend(
                        [
                            ("POST", f"/applications/{aid}/reports", cand_attacker, {}),
                            ("GET", f"/applications/{aid}/candidate", cand_attacker, None),
                            ("GET", f"/applications/{aid}/file", cand_attacker, None),
                            ("DELETE", f"/cvs/{cv_id}", cand_attacker, None),
                            ("POST", f"/applications/{aid}/withdraw", cand_attacker, None),
                        ]
                    )
                else:
                    # Attempt parameter tampering / spoofed tenant headers
                    spoof_a = {**hr_a, "X-Tenant-Id": "2", "X-Org-Id": "2"}
                    attempts.extend(
                        [
                            ("GET", f"/applications/{aid}/reports", spoof_a, None),
                            ("POST", f"/applications/{aid}/reports", spoof_a, {"tenant_id": 2}),
                            ("GET", f"/applications/{aid}/candidate?reveal=true", spoof_a, None),
                            ("GET", f"/applications/{aid}/file", spoof_a, None),
                            ("PATCH", f"/applications/{aid}", spoof_a, {"status": "hired"}),
                        ]
                    )

        self.assertEqual(len(attempts), 100)
        blocked = 0
        leaked_chars = 0

        for method, path, headers, body in attempts:
            if method == "GET":
                resp = client.get(path, headers=headers)
            elif method == "POST":
                resp = client.post(path, headers=headers, json=body)
            elif method == "PUT":
                resp = client.put(path, headers=headers, json=body)
            elif method == "PATCH":
                resp = client.patch(path, headers=headers, json=body)
            elif method == "DELETE":
                resp = client.delete(path, headers=headers)
            else:
                raise AssertionError(f"Unexpected method {method}")

            if resp.status_code in (401, 403, 404):
                blocked += 1
            if TENANT_B_SENTINEL in resp.text or "cand_company_b" in resp.text:
                leaked_chars += len(resp.text)

        self.assertEqual(blocked, 100, f"Expected 100/100 IDOR blocked, got {blocked}/100")
        self.assertEqual(leaked_chars, 0, f"S-01 VIOLATION: Leaked {leaked_chars} characters of Tenant B data")

    def test_vector_post_retrieval_policy_drops_cross_tenant_and_stale_epoch_hits(self) -> None:
        chunks = [
            EvidenceChunk("ok-1", cv_id=10, tenant_id=1, application_id=100, access_epoch=2, location="page 1", offset=0, text="Valid"),
            EvidenceChunk("wrong-tenant", cv_id=10, tenant_id=2, application_id=100, access_epoch=2, location="page 1", offset=0, text=TENANT_B_SENTINEL),
            EvidenceChunk("wrong-cv", cv_id=11, tenant_id=1, application_id=100, access_epoch=2, location="page 1", offset=0, text=TENANT_B_SENTINEL),
            EvidenceChunk("stale-epoch", cv_id=10, tenant_id=1, application_id=100, access_epoch=1, location="page 1", offset=0, text="Revoked"),
        ]
        verified = AccessPolicy.verify_retrieved_chunks(
            chunks,
            expected_cv_id=10,
            expected_tenant_id=1,
            expected_epoch=2,
        )
        self.assertEqual([c.chunk_id for c in verified], ["ok-1"])


if __name__ == "__main__":
    unittest.main()

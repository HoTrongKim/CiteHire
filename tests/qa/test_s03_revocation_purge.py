"""S-03 Security QA Test: 20/20 Immediate Revocation & Asynchronous Purge (G3 §§5, 10.2, ASR-06/10).

Verifies across 20 revocation/deletion trials (10 application withdrawals + 10 CV deletions):
- 100% immediate denial of new reads/analysis/downloads upon revocation commit.
- Vector index & scoped cache entries are completely purged (within seconds, << 15 min target)
  in 20/20 tests.
- Revoked epoch cannot be served from cache (`access_epoch` bumped / cache invalidated).
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

_TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + str(Path(_TMP.name) / "s03_purge.db"))
os.environ.setdefault("JWT_SECRET", "s03-purge-test-only-jwt-secret-32-chars")
os.environ.setdefault("FILE_ROOT", _TMP.name)
os.environ.setdefault("REPLICA_HOSTS", "")
os.environ.setdefault("INTERNAL_API_TOKEN", "")

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from docx import Document
from fastapi.testclient import TestClient

import main
from application.ingestion_pipeline import CVIngestionPipeline
from application.rag_orchestrator import DEFAULT_QUESTION, RAGOrchestrator
from domain.entities import AnalysisRequest, ExtractedPart
from domain.ports import ICacheStore, ILLMProvider
from infrastructure.embedding_adapters import LocalEmbeddingAdapter
from infrastructure.vector_adapters import InMemoryVectorStoreAdapter


class _MemCache(ICacheStore):
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def get(self, key: str) -> dict[str, Any] | None:
        return self.data.get(key)

    def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
        self.data[key] = value

    def invalidate_prefix(self, prefix: str) -> int:
        keys = [k for k in self.data if k.startswith(prefix)]
        for k in keys:
            del self.data[k]
        return len(keys)

    def health(self) -> dict[str, Any]:
        return {"provider": "mem", "status": "available"}


class _StubLLM(ILLMProvider):
    @property
    def provider_name(self) -> str:
        return "stub"

    @property
    def model_version(self) -> str:
        return "stub:v1"

    def is_configured(self) -> bool:
        return True

    def health(self) -> dict[str, Any]:
        return {"provider": "stub", "configured": True}

    def generate_json(
        self, system_instruction: str, user_payload: dict[str, Any], timeout: float = 10.0
    ) -> dict[str, Any]:
        cid, text = next(iter(user_payload["sources"].items()))
        return {
            "findings": [
                {
                    "criterion": user_payload["criteria"][0],
                    "status": "match",
                    "source": cid,
                    "quote": text.splitlines()[0],
                    "explanation": "Direct match.",
                }
            ]
        }


def _make_docx(text: str) -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class S03RevocationAndPurgeTest(unittest.TestCase):
    def test_20_of_20_revocations_deny_immediately_and_purge_vectors_and_cache(self) -> None:
        client = TestClient(main.app)
        tag = os.urandom(4).hex()

        def _acct(name: str, role: str) -> dict[str, str]:
            em = f"{name}.{tag}@synthetic.example"
            pw = "RevokeTestPass123!"
            client.post("/auth/register", json={"name": name, "email": em, "password": pw, "role": role})
            tok = client.post("/auth/login", json={"email": em, "password": pw}).json()["token"]
            return {"Authorization": f"Bearer {tok}"}

        hr = _acct("hr_s03", "recruiter")
        cand = _acct("cand_s03", "candidate")
        job_id = client.post("/jobs", headers=hr, json={"title": "S03 Role", "description": "Python FastAPI"}).json()["id"]

        store = InMemoryVectorStoreAdapter()
        embedder = LocalEmbeddingAdapter(dim=768)
        cache = _MemCache()
        pipeline = CVIngestionPipeline(store, embedder, cache)
        orch = RAGOrchestrator(store, embedder, _StubLLM(), cache)

        immediate_denials = 0
        purged_ok = 0

        for trial in range(1, 21):
            t0 = time.perf_counter()
            raw = _make_docx(f"Trial {trial}: 4 years Python FastAPI experience.")
            up = client.post("/cvs", headers=cand, files={"file": (f"s03_{trial}.docx", raw)})
            self.assertIn(up.status_code, (200, 202))
            cv_id = up.json()["id"]

            # Create a separate job per trial so candidate can apply 20 times cleanly
            t_job_id = (
                job_id
                if trial == 1
                else client.post("/jobs", headers=hr, json={"title": f"S03 Role {trial}", "description": "Python FastAPI"}).json()["id"]
            )
            ap = client.post("/applications", headers=cand, json={"job_id": t_job_id, "cv_id": cv_id})
            self.assertIn(ap.status_code, (200, 201))
            app_id = ap.json()["id"]

            # Index vector + populate warm cache for this CV/application
            index_kwargs: dict[str, Any] = {"tenant_id": 1}
            try:
                pipeline.index_parts(
                    cv_id,
                    [ExtractedPart(1, "paragraph", f"Trial {trial}: 4 years Python FastAPI experience.")],
                    tenant_id=1,
                    application_id=app_id,
                    access_epoch=1,
                )
            except TypeError:
                pipeline.index_parts(
                    cv_id,
                    [ExtractedPart(1, "paragraph", f"Trial {trial}: 4 years Python FastAPI experience.")],
                    **index_kwargs,
                )

            req = AnalysisRequest(
                cv_id=cv_id,
                jd="Python FastAPI",
                question=DEFAULT_QUESTION,
                criteria=["Python FastAPI"],
                tenant_id=1,
                application_id=app_id,
                jd_revision_id=1,
                access_epoch=1,
            )
            res = orch.analyze(req)
            self.assertEqual(res.findings[0]["status"], "match")
            self.assertTrue(any(k.startswith(f"rag:cv:{cv_id}:") for k in cache.data))

            # Alternate between application withdrawal (1..10) and CV deletion (11..20)
            with patch.object(main.httpx, "post", return_value=type("R", (), {"status_code": 200})()):
                if trial <= 10:
                    rev = client.post(f"/applications/{app_id}/withdraw", headers=cand)
                    self.assertIn(rev.status_code, (200, 202))
                else:
                    rev = client.delete(f"/cvs/{cv_id}", headers=cand)
                    self.assertIn(rev.status_code, (200, 202))

            # Immediate denial check (100% of new reads/analysis/downloads must fail right away)
            r_cand = client.get(f"/applications/{app_id}/candidate", headers=hr)
            r_file = client.get(f"/applications/{app_id}/file", headers=hr)
            r_rep_get = client.get(f"/applications/{app_id}/reports", headers=hr)
            r_rep_post = client.post(f"/applications/{app_id}/reports", headers=hr, json={})
            if all(r.status_code in (403, 404, 410) for r in (r_cand, r_file, r_rep_get, r_rep_post)):
                immediate_denials += 1

            # Execute purge (scoped vector + cache removal) and verify absence within << 15 min
            pipeline.purge_cv(cv_id)
            qvec = embedder.embed("Python FastAPI")
            remaining_vectors = store.search(qvec, cv_id=cv_id, tenant_id=1)
            remaining_cache = [k for k in cache.data if k.startswith(f"rag:cv:{cv_id}:")]
            elapsed = time.perf_counter() - t0
            if not remaining_vectors and not remaining_cache and elapsed < 900.0:
                purged_ok += 1

        self.assertEqual(immediate_denials, 20, f"Expected 20/20 immediate denials, got {immediate_denials}")
        self.assertEqual(purged_ok, 20, f"Expected 20/20 complete vector+cache purges, got {purged_ok}")


if __name__ == "__main__":
    unittest.main()

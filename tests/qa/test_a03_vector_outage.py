"""A-03 Availability QA Test: 20/20 Vector DB Outage Graceful Failures <= 5s & Core API Uptime (G3 §§5, 10.2, ASR-07).

Verifies:
- When Vector DB (Qdrant/Chroma) is disconnected or times out, 20/20 retrieval-dependent
  analysis calls fail gracefully within <= 5.0 seconds.
- LLM generation is NEVER invoked when vector retrieval fails (`RT-09` invariant).
- Vector-independent recruitment APIs (job posting, JD listing, CV viewing/downloading,
  manual review decisions) achieve >= 99% (100%) availability during Vector DB outage.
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
os.environ.setdefault("DATABASE_URL", "sqlite:///" + str(Path(_TMP.name) / "a03_vec.db"))
os.environ.setdefault("JWT_SECRET", "a03-vec-outage-test-only-jwt-secret-32")
os.environ.setdefault("FILE_ROOT", _TMP.name)
os.environ.setdefault("REPLICA_HOSTS", "")
os.environ.setdefault("INTERNAL_API_TOKEN", "")

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

import httpx
from docx import Document
from fastapi.testclient import TestClient

import main
from application.rag_orchestrator import DEFAULT_QUESTION, RAGOrchestrator
from domain.entities import AnalysisRequest
from domain.ports import ICacheStore, ILLMProvider
from infrastructure.embedding_adapters import LocalEmbeddingAdapter
from infrastructure.resilience import CircuitBreaker, DependencyUnavailableError
from infrastructure.vector_adapters import QdrantVectorStoreAdapter


class _NoCache(ICacheStore):
    def get(self, key: str) -> dict[str, Any] | None:
        return None

    def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
        return None

    def invalidate_prefix(self, prefix: str) -> int:
        return 0

    def health(self) -> dict[str, Any]:
        return {"provider": "noop", "status": "available"}


class _SpyLLM(ILLMProvider):
    def __init__(self) -> None:
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "spy-llm"

    @property
    def model_version(self) -> str:
        return "spy-llm:v1"

    def is_configured(self) -> bool:
        return True

    def health(self) -> dict[str, Any]:
        return {"provider": "spy", "configured": True}

    def generate_json(
        self, system_instruction: str, user_payload: dict[str, Any], timeout: float = 10.0
    ) -> dict[str, Any]:
        self.calls += 1
        return {"findings": []}


def _make_docx(text: str) -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class A03VectorDBOutageTest(unittest.TestCase):
    def test_20_of_20_vector_outage_failures_graceful_under_5s_and_never_call_llm(self) -> None:
        breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=30.0, name="vector")
        qdrant = QdrantVectorStoreAdapter(
            base_url="http://127.0.0.1:9",
            collection="cv_evidence_v1",
            breaker=breaker,
        )
        embedder = LocalEmbeddingAdapter(dim=768)
        spy_llm = _SpyLLM()
        orch = RAGOrchestrator(qdrant, embedder, spy_llm, _NoCache())

        with patch("infrastructure.resilience.httpx.request", side_effect=httpx.ConnectError("Qdrant down")):
            graceful = 0
            for i in range(20):
                t0 = time.perf_counter()
                with self.assertRaises(DependencyUnavailableError):
                    orch.analyze(
                        AnalysisRequest(
                            cv_id=1,
                            jd="Python FastAPI",
                            question=DEFAULT_QUESTION,
                            criteria=["Python FastAPI"],
                            tenant_id=1,
                            application_id=1,
                            jd_revision_id=1,
                            access_epoch=1,
                        )
                    )
                dt = time.perf_counter() - t0
                self.assertLessEqual(dt, 5.0, f"A-03 vector outage took > 5s on trial {i}: {dt:.3f}s")
                graceful += 1

        self.assertEqual(graceful, 20)
        self.assertEqual(spy_llm.calls, 0, "RT-09 VIOLATION: LLM must NEVER be invoked when Vector DB fails")
        self.assertIn("open", breaker.snapshot().values())

    def test_vector_independent_apis_achieve_at_least_99_percent_during_vector_outage(self) -> None:
        client = TestClient(main.app)
        tag = os.urandom(4).hex()

        def _acct(name: str, role: str) -> dict[str, str]:
            em = f"{name}.{tag}@synthetic.example"
            pw = "VecOutagePass123!"
            client.post("/auth/register", json={"name": name, "email": em, "password": pw, "role": role})
            tok = client.post("/auth/login", json={"email": em, "password": pw}).json()["token"]
            return {"Authorization": f"Bearer {tok}"}

        hr = _acct("hr_a03", "recruiter")
        cand = _acct("cand_a03", "candidate")

        job_id = client.post("/jobs", headers=hr, json={"title": "A03 Role", "description": "Python\nDocker"}).json()["id"]
        cv_id = client.post("/cvs", headers=cand, files={"file": ("a03.docx", _make_docx("Python Docker experience"))}).json()["id"]
        aid = client.post("/applications", headers=cand, json={"job_id": job_id, "cv_id": cv_id}).json()["id"]

        ok = 0
        total = 0
        with patch.object(main.httpx, "post", side_effect=httpx.ConnectError("Qdrant/RAG unavailable")):
            for i in range(20):
                # Vector-independent recruitment APIs (5 calls x 20 = 100 calls)
                for resp in (
                    client.get("/jobs"),
                    client.post("/jobs/normalize-criteria", headers=hr, json={"description": "Python\nDocker"}),
                    client.get("/cvs", headers=cand),
                    client.get(f"/applications/{aid}/file", headers=hr),
                    client.patch(f"/applications/{aid}", headers=hr, json={"status": "shortlisted", "note": f"OK {i}"}),
                ):
                    total += 1
                    if resp.status_code == 200:
                        ok += 1

        self.assertGreaterEqual(ok / total, 0.99, f"Vector-independent API success < 99%: {ok}/{total}")


if __name__ == "__main__":
    unittest.main()

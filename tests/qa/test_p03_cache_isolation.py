"""P-03 Performance & Security QA Test: 100 Concurrent Warm-Cache Hits & Zero Cross-Tenant Leaks (G3 §§5, 10.2).

Verifies:
- 10 concurrent threads executing 100 warm-cache Q&A requests achieve P95 <= 3.0 seconds
  and 100/100 cache hits (0 additional LLM calls).
- 0 / 100 cross-tenant cached responses across tenant_id, application_id, access_epoch,
  and jd_revision_id boundaries.
- Prefix cache invalidation immediately evicts cached answers on CV/application revocation (S-03).
"""
from __future__ import annotations

import concurrent.futures
import json
import math
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from application.ingestion_pipeline import CVIngestionPipeline
from application.rag_orchestrator import RAGOrchestrator
from domain.entities import AnalysisRequest, ExtractedPart
from domain.ports import ICacheStore, ILLMProvider
from infrastructure.embedding_adapters import LocalEmbeddingAdapter
from infrastructure.vector_adapters import InMemoryVectorStoreAdapter


class _ThreadSafeCache(ICacheStore):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._store: dict[str, dict[str, Any]] = {}

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            return self._store.get(key)

    def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
        with self._lock:
            self._store[key] = value

    def invalidate_prefix(self, prefix: str) -> int:
        with self._lock:
            keys = [k for k in self._store if k.startswith(prefix)]
            for k in keys:
                del self._store[k]
            return len(keys)

    def health(self) -> dict[str, Any]:
        return {"provider": "threadsafe-memory", "status": "available"}


class _CountingLLM(ILLMProvider):
    def __init__(self) -> None:
        self.calls = 0
        self._lock = threading.Lock()

    @property
    def provider_name(self) -> str:
        return "cache-test-llm"

    @property
    def model_version(self) -> str:
        return "cache-test-llm:v1"

    def is_configured(self) -> bool:
        return True

    def health(self) -> dict[str, Any]:
        return {"provider": self.provider_name, "configured": True}

    def generate_json(
        self, system_instruction: str, user_payload: dict[str, Any], timeout: float = 10.0
    ) -> dict[str, Any]:
        with self._lock:
            self.calls += 1
        cid, text = next(iter(user_payload["sources"].items()))
        first_line = text.splitlines()[0]
        return {
            "findings": [
                {
                    "criterion": user_payload["criteria"][0],
                    "status": "match",
                    "source": cid,
                    "quote": first_line,
                    "explanation": "Matched directly from authorized CV.",
                }
            ]
        }


class P03CacheIsolationTest(unittest.TestCase):
    def test_100_concurrent_warm_hits_p95_under_3s_and_zero_cross_tenant_leaks(self) -> None:
        store = InMemoryVectorStoreAdapter()
        embedder = LocalEmbeddingAdapter(dim=768)
        cache = _ThreadSafeCache()
        llm = _CountingLLM()

        pipeline = CVIngestionPipeline(store, embedder, cache)
        pipeline.index_parts(
            501,
            [ExtractedPart(1, "page", "TENANT_ALPHA_EXCLUSIVE: 5 years Python FastAPI.")],
            tenant_id=101,
            application_id=7001,
            access_epoch=1,
        )
        pipeline.index_parts(
            502,
            [ExtractedPart(1, "page", "TENANT_BETA_EXCLUSIVE: 5 years Go Kubernetes.")],
            tenant_id=202,
            application_id=7002,
            access_epoch=1,
        )

        orch = RAGOrchestrator(store, embedder, llm, cache)
        question = "Does this candidate have 5 years backend experience?"
        req_alpha = AnalysisRequest(
            cv_id=501,
            jd="Python FastAPI",
            question=question,
            criteria=[question],
            tenant_id=101,
            application_id=7001,
            jd_revision_id=1,
            access_epoch=1,
        )

        # Prime cache
        prime = orch.analyze(req_alpha)
        self.assertFalse(prime.cached)
        self.assertEqual(llm.calls, 1)

        latencies: list[float] = []
        cache_hits = 0
        cross_tenant_leaks = 0

        def _worker(_: int) -> tuple[float, bool, bool]:
            t0 = time.perf_counter()
            res = orch.analyze(req_alpha)
            dt = time.perf_counter() - t0
            body = json.dumps(res.findings)
            leaked = "TENANT_BETA_EXCLUSIVE" in body
            return dt, res.cached, leaked

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            for dt, was_cached, leaked in pool.map(_worker, range(100)):
                latencies.append(dt)
                if was_cached:
                    cache_hits += 1
                if leaked:
                    cross_tenant_leaks += 1

        latencies.sort()
        p95 = latencies[math.ceil(0.95 * len(latencies)) - 1]
        self.assertEqual(cache_hits, 100)
        self.assertEqual(llm.calls, 1, "Warm cache hits must not invoke LLM")
        self.assertLessEqual(p95, 3.0, f"P-03 warm-cache P95 exceeded 3s: {p95:.4f}s")
        self.assertEqual(cross_tenant_leaks, 0)

        # Cross-tenant isolation: Tenant 202 asking exact same question on same cv_id MUST NOT hit Tenant 101 cache
        req_beta_same_cv = AnalysisRequest(
            cv_id=501,
            jd="Python FastAPI",
            question=question,
            criteria=[question],
            tenant_id=202,
            application_id=7002,
            jd_revision_id=1,
            access_epoch=1,
        )
        res_beta = orch.analyze(req_beta_same_cv)
        self.assertFalse(res_beta.cached, "Different tenant must never hit another tenant's cache entry")

        # Epoch bump isolation (S-03): incremented access_epoch MUST miss cache
        req_epoch2 = AnalysisRequest(
            cv_id=501,
            jd="Python FastAPI",
            question=question,
            criteria=[question],
            tenant_id=101,
            application_id=7001,
            jd_revision_id=1,
            access_epoch=2,
        )
        res_epoch2 = orch.analyze(req_epoch2)
        self.assertFalse(res_epoch2.cached, "Incremented access_epoch must invalidate cache hit")

        # JD revision bump isolation (FR-02): new jd_revision_id MUST miss cache
        req_rev2 = AnalysisRequest(
            cv_id=501,
            jd="Python FastAPI",
            question=question,
            criteria=[question],
            tenant_id=101,
            application_id=7001,
            jd_revision_id=2,
            access_epoch=1,
        )
        res_rev2 = orch.analyze(req_rev2)
        self.assertFalse(res_rev2.cached, "New jd_revision_id must miss previous cache entry")

        # Explicit prefix invalidation evicts Tenant Alpha's warm cache
        removed = cache.invalidate_prefix("rag:cv:501:")
        self.assertGreaterEqual(removed, 1)
        res_after_inv = orch.analyze(req_alpha)
        self.assertFalse(res_after_inv.cached)


if __name__ == "__main__":
    unittest.main()

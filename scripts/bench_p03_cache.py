"""P-03 Performance & Isolation Benchmark: Warm-Cache Repeated Q&A (G3 §§5, 10.2).

Design Target (G3 P-03 / ASR-05):
  - 10 concurrent requests, 100 warm-cache hits
  - P95 latency <= 3.0 seconds
  - 0 / 100 cross-tenant cached responses (tenant, application, version, epoch isolated)

Supports `--mode local` and `--mode live --api-url http://localhost:8000`.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import platform
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

DESIGN_TARGETS = {
    "scenario": "P-03",
    "concurrency": 10,
    "warm_hits": 100,
    "p95_latency_seconds_max": 3.0,
    "cross_tenant_leaks_max": 0,
}


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[k]


def _env_info(mode: str, concurrency: int, hits: int, api_url: str | None) -> dict[str, Any]:
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "api_url": api_url,
        "concurrency": concurrency,
        "warm_hits": hits,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "processor": platform.processor() or platform.machine(),
    }


def _run_local(concurrency: int, hits: int) -> dict[str, Any]:
    from application.ingestion_pipeline import CVIngestionPipeline
    from application.rag_orchestrator import RAGOrchestrator
    from domain.entities import AnalysisRequest, ExtractedPart
    from domain.ports import ICacheStore, ILLMProvider
    from infrastructure.embedding_adapters import LocalEmbeddingAdapter
    from infrastructure.vector_adapters import InMemoryVectorStoreAdapter

    class _ThreadSafeCache(ICacheStore):
        def __init__(self) -> None:
            self._lock = threading.Lock()
            self._data: dict[str, Any] = {}

        def get(self, key: str) -> dict[str, Any] | None:
            with self._lock:
                return self._data.get(key)

        def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
            with self._lock:
                self._data[key] = value

        def invalidate_prefix(self, prefix: str) -> int:
            with self._lock:
                keys = [k for k in self._data if k.startswith(prefix)]
                for k in keys:
                    del self._data[k]
                return len(keys)

        def health(self) -> dict[str, Any]:
            return {"provider": "threadsafe-memory", "status": "available"}

    class _CountingLLM(ILLMProvider):
        def __init__(self) -> None:
            self.calls = 0
            self._lock = threading.Lock()

        @property
        def provider_name(self) -> str:
            return "bench-llm"

        @property
        def model_version(self) -> str:
            return "bench-llm:v1"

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
            quote = text.splitlines()[0]
            return {
                "findings": [
                    {
                        "criterion": user_payload["criteria"][0],
                        "status": "match",
                        "source": cid,
                        "quote": quote,
                        "explanation": "Matched directly from tenant CV.",
                    }
                ]
            }

    store = InMemoryVectorStoreAdapter()
    embedder = LocalEmbeddingAdapter(dim=768)
    cache = _ThreadSafeCache()
    llm = _CountingLLM()
    pipeline = CVIngestionPipeline(store, embedder, cache)
    pipeline.index_parts(
        101,
        [ExtractedPart(1, "page", "TENANT_A_ONLY: 5 years Python FastAPI.")],
        tenant_id=10,
        application_id=1001,
        access_epoch=1,
    )
    pipeline.index_parts(
        202,
        [ExtractedPart(1, "page", "TENANT_B_ONLY: 5 years Java Spring.")],
        tenant_id=20,
        application_id=2002,
        access_epoch=1,
    )

    orch = RAGOrchestrator(store, embedder, llm, cache)
    question = "Does this candidate have Python FastAPI experience?"
    req_a = AnalysisRequest(
        cv_id=101,
        jd="Python FastAPI",
        question=question,
        criteria=[question],
        tenant_id=10,
        application_id=1001,
        jd_revision_id=1,
        access_epoch=1,
    )
    # Prime warm cache
    first = orch.analyze(req_a)
    assert not first.cached and llm.calls == 1

    # 100 concurrent warm-cache hits for Tenant A + interleaved Tenant B isolation check
    latencies: list[float] = []
    cache_hits = 0
    cross_tenant_leaks = 0

    def _hit(i: int) -> tuple[float, bool, bool]:
        t0 = time.perf_counter()
        res = orch.analyze(req_a)
        dt = time.perf_counter() - t0
        serialized = json.dumps(res.findings)
        leaked = "TENANT_B_ONLY" in serialized
        return dt, res.cached, leaked

    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        for dt, was_cached, leaked in pool.map(_hit, range(hits)):
            latencies.append(dt)
            if was_cached:
                cache_hits += 1
            if leaked:
                cross_tenant_leaks += 1

    # Verify Tenant B asking identical question on same cv_id MUST NOT receive Tenant A's cached response
    req_other_tenant = AnalysisRequest(
        cv_id=101,
        jd="Python FastAPI",
        question=question,
        criteria=[question],
        tenant_id=20,
        application_id=2002,
        jd_revision_id=1,
        access_epoch=1,
    )
    other_res = orch.analyze(req_other_tenant)
    if other_res.cached:
        cross_tenant_leaks += 1

    return {
        "warm_hits_requested": hits,
        "warm_hits_served_from_cache": cache_hits,
        "llm_calls_during_warm_hits": llm.calls - 1,
        "p50_latency_seconds": round(percentile(latencies, 50), 6),
        "p95_latency_seconds": round(percentile(latencies, 95), 6),
        "cross_tenant_leaks": cross_tenant_leaks,
    }


def _run_live(api_url: str, concurrency: int, hits: int) -> dict[str, Any]:
    import httpx
    from generate_synthetic_dataset import build_minimal_pdf_bytes

    base = api_url.rstrip("/")
    with httpx.Client(timeout=30.0) as client:
        tag = str(int(time.time()))
        pw = "BenchPass123!"
        hr_a_email = f"bench.p03.hra.{tag}@synthetic.example"
        hr_b_email = f"bench.p03.hrb.{tag}@synthetic.example"
        cand_email = f"bench.p03.cand.{tag}@synthetic.example"
        for name, em, role in [("HR A", hr_a_email, "recruiter"), ("HR B", hr_b_email, "recruiter"), ("Cand", cand_email, "candidate")]:
            client.post(f"{base}/auth/register", json={"name": name, "email": em, "password": pw, "role": role})
        tok_a = client.post(f"{base}/auth/login", json={"email": hr_a_email, "password": pw}).json()["token"]
        tok_b = client.post(f"{base}/auth/login", json={"email": hr_b_email, "password": pw}).json()["token"]
        tok_c = client.post(f"{base}/auth/login", json={"email": cand_email, "password": pw}).json()["token"]
        h_a = {"Authorization": f"Bearer {tok_a}"}
        h_b = {"Authorization": f"Bearer {tok_b}"}
        h_c = {"Authorization": f"Bearer {tok_c}"}

        job_id = client.post(f"{base}/jobs", headers=h_a, json={"title": "P03 Role", "description": "Python FastAPI"}).json()["id"]
        cv_id = client.post(
            f"{base}/cvs",
            headers=h_c,
            files={"file": ("p03.pdf", build_minimal_pdf_bytes(["TENANT_A_SECRET_CV: 5 years Python FastAPI."]))},
        ).json()["id"]
        app_id = client.post(f"{base}/applications", headers=h_c, json={"job_id": job_id, "cv_id": cv_id}).json()["id"]

        deadline = time.time() + 120
        while time.time() < deadline:
            rows = client.get(f"{base}/cvs", headers=h_c).json()
            entry = next((r for r in rows if r["id"] == cv_id), None)
            if entry and entry.get("index_status") in ("done", "succeeded", "ready"):
                break
            time.sleep(1.0)

        question = "Does the candidate know Python FastAPI?"
        # Prime cache
        client.post(f"{base}/applications/{app_id}/reports", headers=h_a, json={"question": question}).raise_for_status()

    latencies: list[float] = []
    cache_hits = 0
    cross_tenant_leaks = 0

    def _hit(_: int) -> tuple[float, bool, bool]:
        t0 = time.perf_counter()
        with httpx.Client(timeout=10.0) as c:
            r = c.post(f"{base}/applications/{app_id}/reports", headers=h_a, json={"question": question})
            dt = time.perf_counter() - t0
            cached = r.status_code == 200 and bool(r.json().get("cached"))
            # Also verify Tenant B is denied
            rb = c.post(f"{base}/applications/{app_id}/reports", headers=h_b, json={"question": question})
            leaked = rb.status_code == 200 or "TENANT_A_SECRET_CV" in rb.text
            return dt, cached, leaked

    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        for dt, cached, leaked in pool.map(_hit, range(hits)):
            latencies.append(dt)
            if cached:
                cache_hits += 1
            if leaked:
                cross_tenant_leaks += 1

    return {
        "warm_hits_requested": hits,
        "warm_hits_served_from_cache": cache_hits,
        "p50_latency_seconds": round(percentile(latencies, 50), 4),
        "p95_latency_seconds": round(percentile(latencies, 95), 4),
        "cross_tenant_leaks": cross_tenant_leaks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P-03 Warm-Cache Q&A Benchmark")
    parser.add_argument("--mode", choices=["local", "live"], default="local")
    parser.add_argument("--api-url", default="http://localhost:8000")
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--hits", type=int, default=100)
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args(argv)

    env = _env_info(args.mode, args.concurrency, args.hits, args.api_url if args.mode == "live" else None)
    measured = _run_local(args.concurrency, args.hits) if args.mode == "local" else _run_live(args.api_url, args.concurrency, args.hits)
    passed = (
        measured["p95_latency_seconds"] <= DESIGN_TARGETS["p95_latency_seconds_max"]
        and measured["cross_tenant_leaks"] <= DESIGN_TARGETS["cross_tenant_leaks_max"]
        and measured["warm_hits_served_from_cache"] == args.hits
    )
    report = {
        "benchmark": "P-03 Warm-Cache Q&A Isolation & Latency",
        "status": "PASS" if passed else "FAIL",
        "environment": env,
        "design_targets": DESIGN_TARGETS,
        "measured_results": measured,
    }
    text = json.dumps(report, indent=2)
    print(text)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(text, encoding="utf-8")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

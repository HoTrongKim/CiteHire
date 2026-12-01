"""P-01 Performance Benchmark: Indexed CV-JD Matching Latency & Error Rate (G3 §§5, 10.2).

Design Target (G3 P-01 / ASR-05):
  - Concurrency: 5 concurrent matching requests
  - Trials: >= 100 trials on indexed CVs
  - End-to-end P95 latency <= 15.0 seconds
  - Error rate <= 1.0%

Supports:
  - `--mode local`: In-process FastAPI/RAGOrchestrator + LocalEmbeddingAdapter + mock LLM
    (fast CI & architectural smoke verification).
  - `--mode live --api-url http://localhost:8000`: End-to-end HTTP benchmark against
    the live Docker Compose deployment.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

DESIGN_TARGETS = {
    "scenario": "P-01",
    "concurrency": 5,
    "min_trials": 100,
    "p95_latency_seconds_max": 15.0,
    "error_rate_max": 0.01,
}


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[k]


def _env_info(mode: str, concurrency: int, trials: int, api_url: str | None) -> dict[str, Any]:
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "api_url": api_url,
        "concurrency": concurrency,
        "trials": trials,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "cpu_count": platform.os.cpu_count() if hasattr(platform, "os") else None,
        "processor": platform.processor() or platform.machine(),
    }


def _run_local(concurrency: int, trials: int) -> dict[str, Any]:
    from application.ingestion_pipeline import CVIngestionPipeline
    from application.rag_orchestrator import DEFAULT_QUESTION, RAGOrchestrator
    from domain.entities import AnalysisRequest, ExtractedPart
    from domain.ports import ICacheStore, ILLMProvider
    from generate_synthetic_dataset import get_synthetic_cvs_and_pairs
    from infrastructure.embedding_adapters import LocalEmbeddingAdapter
    from infrastructure.vector_adapters import InMemoryVectorStoreAdapter

    class _NoCache(ICacheStore):
        """Bypass cache to measure uncached P-01 matching path across all trials."""

        def get(self, key: str) -> dict[str, Any] | None:
            return None

        def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
            return None

        def invalidate_prefix(self, prefix: str) -> int:
            return 0

        def health(self) -> dict[str, Any]:
            return {"provider": "disabled", "status": "available"}

    class _DeterministicLLM(ILLMProvider):
        @property
        def provider_name(self) -> str:
            return "local-bench-llm"

        @property
        def model_version(self) -> str:
            return "local-bench-llm:v1"

        def is_configured(self) -> bool:
            return True

        def health(self) -> dict[str, Any]:
            return {"provider": self.provider_name, "configured": True}

        def generate_json(
            self, system_instruction: str, user_payload: dict[str, Any], timeout: float = 10.0
        ) -> dict[str, Any]:
            sources: dict[str, str] = user_payload["sources"]
            first_cid, first_text = next(iter(sources.items()))
            quote = next((line.strip() for line in first_text.splitlines() if line.strip()), first_text[:40])
            findings = []
            for idx, crit in enumerate(user_payload["criteria"]):
                if idx == 0:
                    findings.append(
                        {
                            "criterion": crit,
                            "status": "match",
                            "source": first_cid,
                            "quote": quote,
                            "explanation": "Matched in indexed CV evidence.",
                        }
                    )
                else:
                    findings.append(
                        {
                            "criterion": crit,
                            "status": "insufficient evidence",
                            "source": None,
                            "quote": "",
                            "explanation": "No direct evidence.",
                        }
                    )
            return {"findings": findings}

    cvs, pairs = get_synthetic_cvs_and_pairs()
    store = InMemoryVectorStoreAdapter()
    embedder = LocalEmbeddingAdapter(dim=768)
    cache = _NoCache()
    pipeline = CVIngestionPipeline(store, embedder, cache)

    # Index first 10 synthetic CVs
    sample_pairs = pairs[:10]
    cv_map = {c["cv_id"]: c for c in cvs}
    for pair in sample_pairs:
        cv = cv_map[pair["cv_id"]]
        parts = [ExtractedPart(i, "page", p) for i, p in enumerate(cv["pages"], 1)]
        pipeline.index_parts(
            cv["cv_id"],
            parts,
            tenant_id=1,
            application_id=pair["cv_id"],
            access_epoch=1,
        )

    orch = RAGOrchestrator(store, embedder, _DeterministicLLM(), cache)

    def _one_trial(trial_idx: int) -> tuple[float, bool]:
        pair = sample_pairs[trial_idx % len(sample_pairs)]
        t0 = time.perf_counter()
        try:
            res = orch.analyze(
                AnalysisRequest(
                    cv_id=pair["cv_id"],
                    jd=pair["jd_description"],
                    question=DEFAULT_QUESTION,
                    criteria=pair["criteria"],
                    tenant_id=1,
                    application_id=pair["cv_id"],
                    jd_revision_id=1,
                    access_epoch=1,
                )
            )
            ok = len(res.findings) == len(pair["criteria"])
        except Exception:
            ok = False
        return time.perf_counter() - t0, ok

    latencies: list[float] = []
    errors = 0
    wall_start = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(_one_trial, i) for i in range(trials)]
        for fut in concurrent.futures.as_completed(futures):
            dt, ok = fut.result()
            latencies.append(dt)
            if not ok:
                errors += 1
    wall_sec = time.perf_counter() - wall_start

    return {
        "trials_completed": len(latencies),
        "errors": errors,
        "error_rate": round(errors / len(latencies), 4) if latencies else 1.0,
        "p50_latency_seconds": round(percentile(latencies, 50), 4),
        "p95_latency_seconds": round(percentile(latencies, 95), 4),
        "max_latency_seconds": round(max(latencies), 4) if latencies else 0.0,
        "throughput_rps": round(len(latencies) / wall_sec, 2) if wall_sec > 0 else 0.0,
        "total_wall_seconds": round(wall_sec, 3),
    }


def _run_live(api_url: str, concurrency: int, trials: int) -> dict[str, Any]:
    import httpx
    from generate_synthetic_dataset import build_minimal_pdf_bytes, get_synthetic_cvs_and_pairs

    base = api_url.rstrip("/")
    cvs, pairs = get_synthetic_cvs_and_pairs()
    cv = cvs[0]
    pair = pairs[0]

    with httpx.Client(timeout=30.0) as setup_client:
        tag = str(int(time.time()))
        pw = "BenchPass123!"
        hr_email = f"bench.p01.hr.{tag}@synthetic.example"
        cand_email = f"bench.p01.cand.{tag}@synthetic.example"
        setup_client.post(f"{base}/auth/register", json={"name": "Bench HR", "email": hr_email, "password": pw, "role": "recruiter"})
        setup_client.post(f"{base}/auth/register", json={"name": "Bench Cand", "email": cand_email, "password": pw, "role": "candidate"})
        hr_tok = setup_client.post(f"{base}/auth/login", json={"email": hr_email, "password": pw}).json()["token"]
        cand_tok = setup_client.post(f"{base}/auth/login", json={"email": cand_email, "password": pw}).json()["token"]
        hr_h = {"Authorization": f"Bearer {hr_tok}"}
        cand_h = {"Authorization": f"Bearer {cand_tok}"}

        job_id = setup_client.post(
            f"{base}/jobs",
            headers=hr_h,
            json={"title": pair["jd_title"], "description": pair["jd_description"]},
        ).json()["id"]
        cv_id = setup_client.post(
            f"{base}/cvs",
            headers=cand_h,
            files={"file": (cv["filename"], build_minimal_pdf_bytes(cv["pages"]))},
        ).json()["id"]
        app_id = setup_client.post(
            f"{base}/applications", headers=cand_h, json={"job_id": job_id, "cv_id": cv_id}
        ).json()["id"]

        deadline = time.time() + 120
        while time.time() < deadline:
            rows = setup_client.get(f"{base}/cvs", headers=cand_h).json()
            entry = next((r for r in rows if r["id"] == cv_id), None)
            if entry and entry.get("index_status") in ("done", "succeeded", "ready"):
                break
            time.sleep(1.0)

    def _one_live(i: int) -> tuple[float, bool]:
        t0 = time.perf_counter()
        try:
            with httpx.Client(timeout=25.0) as c:
                r = c.post(
                    f"{base}/applications/{app_id}/reports",
                    headers=hr_h,
                    json={"question": f"Trial {i}: verify Python and FastAPI experience."},
                )
                return time.perf_counter() - t0, r.status_code == 200
        except Exception:
            return time.perf_counter() - t0, False

    latencies: list[float] = []
    errors = 0
    wall_start = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        for fut in concurrent.futures.as_completed([pool.submit(_one_live, i) for i in range(trials)]):
            dt, ok = fut.result()
            latencies.append(dt)
            if not ok:
                errors += 1
    wall_sec = time.perf_counter() - wall_start

    return {
        "trials_completed": len(latencies),
        "errors": errors,
        "error_rate": round(errors / len(latencies), 4) if latencies else 1.0,
        "p50_latency_seconds": round(percentile(latencies, 50), 4),
        "p95_latency_seconds": round(percentile(latencies, 95), 4),
        "max_latency_seconds": round(max(latencies), 4) if latencies else 0.0,
        "throughput_rps": round(len(latencies) / wall_sec, 2) if wall_sec > 0 else 0.0,
        "total_wall_seconds": round(wall_sec, 3),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P-01 Indexed CV-JD Matching Benchmark")
    parser.add_argument("--mode", choices=["local", "live"], default="local")
    parser.add_argument("--api-url", default="http://localhost:8000")
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--trials", type=int, default=100)
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args(argv)

    env = _env_info(args.mode, args.concurrency, args.trials, args.api_url if args.mode == "live" else None)
    measured = (
        _run_local(args.concurrency, args.trials)
        if args.mode == "local"
        else _run_live(args.api_url, args.concurrency, args.trials)
    )
    passed = (
        measured["p95_latency_seconds"] <= DESIGN_TARGETS["p95_latency_seconds_max"]
        and measured["error_rate"] <= DESIGN_TARGETS["error_rate_max"]
    )
    report = {
        "benchmark": "P-01 Indexed CV-JD Matching",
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

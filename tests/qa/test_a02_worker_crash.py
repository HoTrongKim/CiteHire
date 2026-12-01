"""A-02 Availability QA Test: Worker Crash Recovery & Zero Duplicate Vector Indexes (G3 §§5, 10.2, ASR-08).

Verifies across 20 pending/in-progress ingestion jobs:
- Simulated worker crash mid-batch leaves unacked/interrupted jobs durable and recoverable.
- After worker restoration, >= 19/20 (target 20/20) jobs complete cleanly well within <= 5 min.
- Deterministic `uuid5` point IDs guarantee ZERO duplicate vector records across crash + redelivery.
"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from application.ingestion_pipeline import CVIngestionPipeline
from domain.entities import ExtractedPart
from generate_synthetic_dataset import get_synthetic_cvs_and_pairs
from infrastructure.embedding_adapters import LocalEmbeddingAdapter
from infrastructure.vector_adapters import InMemoryVectorStoreAdapter


class _CrashSimulatorError(RuntimeError):
    """Simulated sudden worker SIGKILL / process crash before ACK."""


class _DurableJobQueue:
    """In-memory durable at-least-once job queue with lease fencing & redelivery (modeling C08/C18)."""

    def __init__(self) -> None:
        self.jobs: dict[int, dict[str, Any]] = {}

    def enqueue(self, job_id: int, cv_id: int, parts: list[ExtractedPart], tenant_id: int = 1) -> None:
        self.jobs[job_id] = {
            "id": job_id,
            "cv_id": cv_id,
            "parts": parts,
            "tenant_id": tenant_id,
            "status": "queued",
            "attempts": 0,
            "lease_token": None,
            "lease_until": 0.0,
        }

    def claim(self, worker_id: str, lease_seconds: float = 0.05) -> dict[str, Any] | None:
        now = time.monotonic()
        for job in self.jobs.values():
            expired = job["status"] == "running" and job["lease_until"] <= now
            if job["status"] == "queued" or expired:
                job["status"] = "running"
                job["attempts"] += 1
                job["lease_token"] = f"{worker_id}-attempt-{job['attempts']}"
                job["lease_until"] = now + lease_seconds
                return job
        return None

    def complete(self, job_id: int, lease_token: str) -> bool:
        job = self.jobs[job_id]
        if job["lease_token"] != lease_token:
            return False  # Stale lease rejected (RT-10 fencing!)
        job["status"] = "succeeded"
        return True


class A02WorkerCrashRecoveryTest(unittest.TestCase):
    def test_20_jobs_recover_after_worker_crash_with_zero_duplicate_vectors(self) -> None:
        cvs, _ = get_synthetic_cvs_and_pairs()
        batch_20 = cvs[:20]

        store = InMemoryVectorStoreAdapter()
        embedder = LocalEmbeddingAdapter(dim=768)
        pipeline = CVIngestionPipeline(store, embedder, cache=None)
        queue = _DurableJobQueue()

        expected_points_per_cv: dict[int, int] = {}
        for idx, cv in enumerate(batch_20, 1):
            parts = [ExtractedPart(i, "page", p) for i, p in enumerate(cv["pages"], 1)]
            queue.enqueue(job_id=idx, cv_id=cv["cv_id"], parts=parts, tenant_id=1)
            expected_points_per_cv[cv["cv_id"]] = len(parts)

        # Phase 1: Worker-1 starts processing; crashes midway (after upserting vectors on job #10 BEFORE ACK!)
        crashed_job_id: int | None = None
        stale_token: str | None = None
        processed_before_crash = 0
        try:
            while True:
                job = queue.claim("worker-1", lease_seconds=0.05)
                if job is None:
                    break
                pipeline.index_parts(job["cv_id"], job["parts"], tenant_id=job["tenant_id"])
                processed_before_crash += 1
                if processed_before_crash == 10:
                    # Crash AFTER vector upsert but BEFORE durable completion ACK!
                    crashed_job_id = job["id"]
                    stale_token = job["lease_token"]
                    raise _CrashSimulatorError("Worker-1 killed mid-job before ACK")
                self.assertTrue(queue.complete(job["id"], job["lease_token"]))
        except _CrashSimulatorError:
            pass

        self.assertIsNotNone(crashed_job_id)
        self.assertEqual(queue.jobs[crashed_job_id]["status"], "running")

        # Phase 2: Lease expires -> Supervisor restarts Worker-2 (<= 60s target) and drains remaining + redelivered job
        time.sleep(0.08)
        t_restore = time.perf_counter()
        while True:
            job = queue.claim("worker-2", lease_seconds=5.0)
            if job is None:
                break
            pipeline.index_parts(job["cv_id"], job["parts"], tenant_id=job["tenant_id"])
            self.assertTrue(queue.complete(job["id"], job["lease_token"]))
        recovery_elapsed = time.perf_counter() - t_restore

        # Stale lease from crashed Worker-1 must be rejected (fencing invariant)
        assert crashed_job_id is not None and stale_token is not None
        self.assertFalse(queue.complete(crashed_job_id, stale_token))

        # Verify >= 19/20 (20/20) succeeded within <= 5 min (300 s)
        succeeded = sum(1 for j in queue.jobs.values() if j["status"] == "succeeded")
        self.assertGreaterEqual(succeeded, 19)
        self.assertEqual(succeeded, 20)
        self.assertLessEqual(recovery_elapsed, 300.0)
        # Crashed job was redelivered (attempts == 2)
        self.assertEqual(queue.jobs[crashed_job_id]["attempts"], 2)

        # Verify ZERO duplicate vector index records across all 20 CVs (including re-indexed job #10!)
        qvec = embedder.embed("Synthetic Candidate")
        for cv in batch_20:
            hits = store.search(qvec, cv_id=cv["cv_id"], limit=50, tenant_id=1)
            unique_ids = {h.chunk_id for h in hits}
            self.assertEqual(
                len(hits),
                expected_points_per_cv[cv["cv_id"]],
                f"Duplicate or missing vector points for CV {cv['cv_id']}: got {len(hits)}",
            )
            self.assertEqual(len(unique_ids), len(hits))


if __name__ == "__main__":
    unittest.main()

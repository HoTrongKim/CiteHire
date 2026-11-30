"""Asynchronous CV Ingestion & Purge Worker (Container R08, FR-04/05/10/12, P-02, A-02)."""
from __future__ import annotations

import os
import socket
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import select, text as sql
from sqlalchemy.orm import Session

from database import CV, Task, WorkerHeartbeat, engine
from infrastructure.extractors import DocumentExtractorRegistry

RAG = os.getenv("RAG_URL", "http://rag:8000")
WORKER_ID = os.getenv("WORKER_ID", f"worker-{socket.gethostname()}-{os.getpid()}")
extractor_registry = DocumentExtractorRegistry()


def _internal_headers() -> dict[str, str]:
    token = os.getenv("INTERNAL_API_TOKEN", "").strip()
    return {"X-Internal-Token": token} if token else {}


def record_heartbeat(status: str = "running") -> None:
    try:
        with Session(engine) as db, db.begin():
            db.merge(
                WorkerHeartbeat(
                    worker_id=WORKER_ID,
                    status=status,
                    last_seen=datetime.now(timezone.utc),
                )
            )
    except Exception:
        pass


def process_one() -> bool:
    with Session(engine) as db, db.begin():
        task = db.scalar(
            select(Task)
            .where(Task.state == "queued", Task.next_run <= time.time())
            .order_by(Task.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if task is None:
            return False
        if db.bind.dialect.name == "postgresql":
            db.execute(sql("SELECT pg_advisory_xact_lock(:id)"), {"id": task.cv_id})
        cv = db.get(CV, task.cv_id)
        if cv is None:
            task.state, task.error = "done", ""
            return True
        url = f"{RAG}/index/{cv.id}"
        headers = _internal_headers()
        try:
            if not cv.active or task.kind == "purge":
                Path(cv.path).unlink(missing_ok=True)
                httpx.delete(url, headers=headers, timeout=10).raise_for_status()
            else:
                path = Path(cv.path)
                extracted = extractor_registry.extract(path)
                parts = [p.text for p in extracted]
                unit = extracted[0].unit if extracted else ("page" if path.suffix.lower() == ".pdf" else "paragraph")
                combined = "\n".join(parts)
                if not combined.strip() or len(combined) > 250_000:
                    raise ValueError("Unsupported document text")
                httpx.put(
                    url,
                    headers=headers,
                    json={"parts": parts, "unit": unit},
                    timeout=300,
                ).raise_for_status()
            task.state, task.error = "done", ""
        except Exception as exc:
            task.attempts += 1
            task.error = type(exc).__name__  # Sanitized error class only (no PII or secrets)
            task.next_run = time.time() + min(60, 2 ** min(task.attempts, 6))
            if task.kind != "purge" and task.attempts >= 5:
                task.state = "failed"
        return True


if __name__ == "__main__":
    last_beat = 0.0
    while True:
        now = time.monotonic()
        if now - last_beat >= 10:
            record_heartbeat("running")
            last_beat = now
        if not process_one():
            time.sleep(1)

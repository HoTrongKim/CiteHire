"""Asynchronous CV Ingestion & Purge Worker (Container R08, FR-04/05/10/12, P-02, A-02, C18).

SECURITY INVARIANT (C18):
- ZERO direct SQL / PostgreSQL credentials or imports (`database`, `processing`, `sqlalchemy`, `psycopg`).
- Communicates job state, CV file downloads, chunk registration, scope checks, purges, and
  heartbeats EXCLUSIVELY via the Restricted Internal Backend API (`API_URL`) with `X-Internal-Token`.
- Calls AI/RAG Service (`RAG_URL`) with `X-Internal-Token` and signed `X-Scope-Token` (C12).
- Consumes durable RabbitMQ notifications (`cv.jobs`) with manual `basic_ack` ONLY after durable
  completion, plus periodic expired-lease fallback polling (`A-02`).
"""
from __future__ import annotations

import logging
import os
import socket
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

from application.ingestion_pipeline import MAX_TEXT_LENGTH, build_chunk_descriptors
from infrastructure.extractors import DocumentExtractorRegistry
from infrastructure.ocr_extractor import build_extractor_registry
from infrastructure.queue_adapter import ACK, DLQ, REQUEUE, IJobQueue, QueueError, build_job_queue

logger = logging.getLogger(__name__)

_DEFAULT_API_URL = "http://api:8000"
_DEFAULT_RAG_URL = "http://rag:8000"

API_URL = os.getenv("API_URL", _DEFAULT_API_URL)
RAG = os.getenv("RAG_URL", _DEFAULT_RAG_URL)
WORKER_ID = os.getenv("WORKER_ID", f"worker-{socket.gethostname()}-{os.getpid()}")
DEFAULT_LEASE_SECONDS = int(os.getenv("WORKER_LEASE_SECONDS", "120"))

_PERMANENT_PARSE_ERROR_NAMES = frozenset(
    {
        "PermanentJobError",
        "ValueError",
        "PdfReadError",
        "PdfStreamError",
        "EmptyFileError",
        "PackageNotFoundError",
        "BadZipFile",
        "UnicodeDecodeError",
    }
)


class StaleLeaseError(RuntimeError):
    """Raised when the Backend rejects a lease renewal/completion with HTTP 409 (fencing token mismatch)."""


class PermanentJobError(ValueError):
    """Raised for non-retryable document extraction or payload validation errors."""


def _api_url() -> str:
    if API_URL != _DEFAULT_API_URL:
        return API_URL.rstrip("/")
    return os.getenv("API_URL", API_URL).rstrip("/")


def _rag_url() -> str:
    if RAG != _DEFAULT_RAG_URL:
        return RAG.rstrip("/")
    return os.getenv("RAG_URL", RAG).rstrip("/")


def _internal_headers(scope_token: str | None = None) -> dict[str, str]:
    headers: dict[str, str] = {}
    token = os.getenv("INTERNAL_API_TOKEN", "").strip()
    if token:
        headers["X-Internal-Token"] = token
    if scope_token:
        headers["X-Scope-Token"] = scope_token
    return headers


def _resolve_url(client: httpx.Client, path: str, fallback_base: str) -> str:
    base = str(getattr(client, "base_url", "") or "").strip()
    if base:
        return path
    return fallback_base.rstrip("/") + path


def _touch_health_file() -> None:
    default_path = "/tmp/worker.alive" if os.name != "nt" else str(Path(tempfile.gettempdir()) / "worker.alive")
    target = Path(os.getenv("WORKER_HEALTH_FILE", default_path))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def _infer_suffix(job: dict[str, Any], content_type: str | None = None) -> str:
    raw_suffix = str(job.get("suffix") or "").strip().lower()
    if raw_suffix:
        return raw_suffix if raw_suffix.startswith(".") else f".{raw_suffix}"
    filename = str(job.get("filename") or "").strip()
    if filename and Path(filename).suffix:
        return Path(filename).suffix.lower()
    ctype = (content_type or "").lower()
    if "wordprocessingml" in ctype or "docx" in ctype:
        return ".docx"
    if "image/png" in ctype:
        return ".png"
    if "image/jpeg" in ctype or "image/jpg" in ctype:
        return ".jpg"
    if "image/tiff" in ctype:
        return ".tiff"
    return ".pdf"


def _is_permanent_parse_error(exc: Exception) -> bool:
    return (
        isinstance(exc, (PermanentJobError, ValueError, zipfile.BadZipFile, UnicodeDecodeError))
        or type(exc).__name__ in _PERMANENT_PARSE_ERROR_NAMES
    )


def record_heartbeat(
    status: str = "running",
    *,
    api_client: httpx.Client | None = None,
) -> bool:
    """Report worker liveness to Backend Internal API (C18) and update local container health file (A-02)."""
    _touch_health_file()
    owns_client = api_client is None
    client = api_client or httpx.Client(base_url=_api_url(), timeout=5.0)
    try:
        resp = client.post(
            _resolve_url(client, "/internal/workers/heartbeat", _api_url()),
            headers=_internal_headers(),
            json={"worker_id": WORKER_ID, "status": status},
            timeout=5.0,
        )
        resp.raise_for_status()
        return True
    except Exception as exc:
        logger.debug("Worker heartbeat failed (%s)", type(exc).__name__)
        return False
    finally:
        if owns_client:
            client.close()


def renew_lease(
    job_id: int,
    lease_token: str,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    api_client: httpx.Client,
) -> bool:
    resp = api_client.post(
        _resolve_url(api_client, f"/internal/jobs/{job_id}/lease", _api_url()),
        headers=_internal_headers(),
        json={"lease_token": lease_token, "lease_seconds": lease_seconds},
        timeout=10.0,
    )
    if resp.status_code == 409:
        raise StaleLeaseError("Job lease expired or superseded")
    resp.raise_for_status()
    return bool(resp.json().get("renewed", True))


def _complete_job(
    api_client: httpx.Client,
    job_id: int,
    lease_token: str,
    *,
    status: str = "succeeded",
    extraction_status: str | None = None,
) -> bool:
    payload: dict[str, Any] = {"lease_token": lease_token, "status": status}
    if extraction_status is not None:
        payload["extraction_status"] = extraction_status
    resp = api_client.post(
        _resolve_url(api_client, f"/internal/jobs/{job_id}/complete", _api_url()),
        headers=_internal_headers(),
        json=payload,
        timeout=15.0,
    )
    if resp.status_code == 409:
        raise StaleLeaseError("Job lease expired before completion")
    resp.raise_for_status()
    return bool(resp.json().get("completed", True))


def _fail_job(
    api_client: httpx.Client,
    job_id: int,
    lease_token: str,
    *,
    error_code: str,
    max_attempts: int = 5,
    retry_delay_seconds: float | None = None,
    extraction_status: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "lease_token": lease_token,
        "error_code": error_code[:120],
        "max_attempts": max_attempts,
    }
    if retry_delay_seconds is not None:
        payload["retry_delay_seconds"] = retry_delay_seconds
    if extraction_status is not None:
        payload["extraction_status"] = extraction_status
    resp = api_client.post(
        _resolve_url(api_client, f"/internal/jobs/{job_id}/fail", _api_url()),
        headers=_internal_headers(),
        json=payload,
        timeout=15.0,
    )
    if resp.status_code == 409:
        raise StaleLeaseError("Job lease expired before failure update")
    resp.raise_for_status()
    return resp.json()


def _download_and_extract(
    api_client: httpx.Client,
    cv_version_id: int,
    job: dict[str, Any],
    registry: DocumentExtractorRegistry,
) -> tuple[list[Any], str]:
    resp = api_client.get(
        _resolve_url(api_client, f"/internal/cv-versions/{cv_version_id}/file", _api_url()),
        headers=_internal_headers(),
        timeout=60.0,
    )
    resp.raise_for_status()
    suffix = _infer_suffix(job, resp.headers.get("content-type"))

    with tempfile.TemporaryDirectory(prefix="citehire_cv_") as tmpdir:
        tmp_path = Path(tmpdir) / f"cv_version_{cv_version_id}{suffix}"
        tmp_path.write_bytes(resp.content)
        extracted = registry.extract(tmp_path)

    combined = "\n".join(p.text for p in extracted)
    if not combined.strip() or len(combined) > MAX_TEXT_LENGTH:
        raise PermanentJobError("Unsupported document text")
    unit = extracted[0].unit if extracted else ("page" if suffix == ".pdf" else "paragraph")
    return extracted, unit


def _fetch_live_scope(api_client: httpx.Client, application_id: int) -> dict[str, Any] | None:
    resp = api_client.get(
        _resolve_url(api_client, f"/internal/applications/{application_id}/scope", _api_url()),
        headers=_internal_headers(),
        timeout=15.0,
    )
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()
    return data if isinstance(data, dict) else None


def _handle_extract_job(
    api_client: httpx.Client,
    job: dict[str, Any],
    registry: DocumentExtractorRegistry,
) -> None:
    job_id = int(job["id"])
    lease_token = str(job["lease_token"])
    cv_version_id = job.get("cv_version_id")
    if cv_version_id is None:
        raise PermanentJobError("Missing cv_version_id for extract job")

    _download_and_extract(api_client, int(cv_version_id), job, registry)
    _complete_job(
        api_client,
        job_id,
        lease_token,
        status="succeeded",
        extraction_status="ready",
    )


def _handle_index_job(
    api_client: httpx.Client,
    rag_client: httpx.Client,
    job: dict[str, Any],
    registry: DocumentExtractorRegistry,
    *,
    lease_seconds: int,
    started_at: float,
) -> None:
    job_id = int(job["id"])
    lease_token = str(job["lease_token"])
    cv_id = job.get("cv_id")
    cv_version_id = job.get("cv_version_id")
    application_id = job.get("application_id")
    job_epoch = job.get("access_epoch")
    tenant_id = job.get("tenant_id")
    scope_token: str | None = None

    if application_id is not None:
        scope = _fetch_live_scope(api_client, int(application_id))
        if scope is None or scope.get("revoked"):
            _complete_job(api_client, job_id, lease_token, status="cancelled")
            return
        if job_epoch is not None and scope.get("access_epoch") != job_epoch:
            _complete_job(api_client, job_id, lease_token, status="cancelled")
            return
        tenant_id = scope.get("tenant_id", tenant_id)
        cv_id = scope.get("cv_id", cv_id)
        cv_version_id = scope.get("cv_version_id", cv_version_id)
        live_epoch = int(scope.get("access_epoch") or job_epoch or 1)
        scope_token = scope.get("scope_token") or None
    else:
        live_epoch = int(job_epoch or 1)

    if cv_id is None or cv_version_id is None:
        raise PermanentJobError("Missing cv_id or cv_version_id for index job")

    extracted, unit = _download_and_extract(api_client, int(cv_version_id), job, registry)
    descriptors = build_chunk_descriptors(
        int(cv_id),
        extracted,
        tenant_id=tenant_id,
        application_id=int(application_id) if application_id is not None else None,
        cv_version_id=int(cv_version_id),
        access_epoch=live_epoch,
        doc_kind="CV",
    )
    if not descriptors:
        raise PermanentJobError("No indexable chunks extracted")

    if application_id is not None:
        reg_resp = api_client.post(
            _resolve_url(api_client, "/internal/chunks/register", _api_url()),
            headers=_internal_headers(),
            json={
                "application_id": int(application_id),
                "doc_kind": "CV",
                "cv_version_id": int(cv_version_id),
                "access_epoch": live_epoch,
                "chunks": [
                    {
                        "chunk_id": desc["chunk_id"],
                        "ordinal": desc["ordinal"],
                        "page_no": desc["page_no"],
                        "paragraph_no": desc["paragraph_no"],
                        "content_hash": desc["content_hash"],
                    }
                    for desc in descriptors
                ],
            },
            timeout=30.0,
        )
        if reg_resp.status_code == 409:
            _complete_job(api_client, job_id, lease_token, status="cancelled")
            return
        reg_resp.raise_for_status()

    # Renew lease if processing has already consumed half the lease window
    if time.monotonic() - started_at > max(5.0, lease_seconds * 0.5):
        renew_lease(job_id, lease_token, lease_seconds=lease_seconds, api_client=api_client)

    rag_resp = rag_client.put(
        _resolve_url(rag_client, f"/index/{int(cv_id)}", _rag_url()),
        headers=_internal_headers(scope_token=scope_token),
        json={
            "parts": [p.text for p in extracted],
            "unit": unit,
            "tenant_id": tenant_id,
            "application_id": int(application_id) if application_id is not None else None,
            "cv_version_id": int(cv_version_id),
            "access_epoch": live_epoch,
            "doc_kind": "CV",
            "chunk_ids": [desc["chunk_id"] for desc in descriptors],
        },
        timeout=300.0,
    )
    rag_resp.raise_for_status()

    # Recheck live scope epoch before marking complete (S-03 anti-race guard)
    if application_id is not None:
        recheck = _fetch_live_scope(api_client, int(application_id))
        if recheck is None or recheck.get("revoked") or recheck.get("access_epoch") != live_epoch:
            try:
                params: dict[str, Any] = {}
                if tenant_id is not None:
                    params["tenant_id"] = tenant_id
                if cv_id is not None:
                    params["cv_id"] = int(cv_id)
                rag_client.delete(
                    _resolve_url(rag_client, f"/index/scope/{int(application_id)}", _rag_url()),
                    headers=_internal_headers(),
                    params=params,
                    timeout=15.0,
                )
                rag_client.post(
                    _resolve_url(rag_client, f"/cache/invalidate/application/{int(application_id)}", _rag_url()),
                    headers=_internal_headers(),
                    timeout=15.0,
                )
            except Exception:
                pass
            _complete_job(api_client, job_id, lease_token, status="cancelled")
            return

    _complete_job(
        api_client,
        job_id,
        lease_token,
        status="succeeded",
        extraction_status="ready",
    )


def _handle_purge_scope_job(
    api_client: httpx.Client,
    rag_client: httpx.Client,
    job: dict[str, Any],
) -> None:
    job_id = int(job["id"])
    lease_token = str(job["lease_token"])
    application_id = job.get("application_id")
    if application_id is None:
        raise PermanentJobError("Missing application_id for purge_scope job")

    params: dict[str, Any] = {}
    if job.get("tenant_id") is not None:
        params["tenant_id"] = job["tenant_id"]
    if job.get("cv_id") is not None:
        params["cv_id"] = int(job["cv_id"])

    headers = _internal_headers()
    rag_client.delete(
        _resolve_url(rag_client, f"/index/scope/{int(application_id)}", _rag_url()),
        headers=headers,
        params=params,
        timeout=30.0,
    ).raise_for_status()
    rag_client.post(
        _resolve_url(rag_client, f"/cache/invalidate/application/{int(application_id)}", _rag_url()),
        headers=headers,
        timeout=15.0,
    ).raise_for_status()
    api_client.post(
        _resolve_url(api_client, f"/internal/applications/{int(application_id)}/purge-data", _api_url()),
        headers=headers,
        timeout=30.0,
    ).raise_for_status()
    _complete_job(api_client, job_id, lease_token, status="succeeded")


def _handle_purge_file_job(
    api_client: httpx.Client,
    rag_client: httpx.Client,
    job: dict[str, Any],
) -> None:
    job_id = int(job["id"])
    lease_token = str(job["lease_token"])
    cv_id = job.get("cv_id")
    cv_version_id = job.get("cv_version_id")
    headers = _internal_headers()

    if cv_id is not None:
        rag_client.delete(
            _resolve_url(rag_client, f"/index/{int(cv_id)}", _rag_url()),
            headers=headers,
            timeout=30.0,
        ).raise_for_status()
        rag_client.post(
            _resolve_url(rag_client, f"/cache/invalidate/{int(cv_id)}", _rag_url()),
            headers=headers,
            timeout=15.0,
        ).raise_for_status()

    if cv_version_id is not None:
        api_client.post(
            _resolve_url(api_client, f"/internal/cv-versions/{int(cv_version_id)}/purge-file", _api_url()),
            headers=headers,
            timeout=30.0,
        ).raise_for_status()

    _complete_job(api_client, job_id, lease_token, status="succeeded")


def process_one(
    job_id: int | None = None,
    *,
    api_client: httpx.Client | None = None,
    rag_client: httpx.Client | None = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    extractor_registry: DocumentExtractorRegistry | None = None,
) -> bool:
    """Claim and process a single job strictly via the Internal Backend API (C18) and AI/RAG API.

    Returns True if a job was claimed and handled, False if no eligible job was available.
    """
    owns_api = api_client is None
    owns_rag = rag_client is None
    api = api_client or httpx.Client(base_url=_api_url(), timeout=30.0)
    rag = rag_client or httpx.Client(base_url=_rag_url(), timeout=300.0)

    try:
        claim_body: dict[str, Any] = {"lease_seconds": lease_seconds}
        if job_id is not None:
            claim_body["job_id"] = int(job_id)

        claim_resp = api.post(
            _resolve_url(api, "/internal/jobs/claim", _api_url()),
            headers=_internal_headers(),
            json=claim_body,
            timeout=15.0,
        )
        claim_resp.raise_for_status()
        payload = claim_resp.json()
        job = payload.get("job") if isinstance(payload, dict) else None
        if not job:
            return False

        jid = int(job["id"])
        lease_token = str(job["lease_token"])
        kind = str(job.get("kind") or "index").strip().lower()
        registry = extractor_registry or build_extractor_registry()
        started_at = time.monotonic()

        try:
            if kind == "extract":
                _handle_extract_job(api, job, registry)
            elif kind == "index":
                _handle_index_job(
                    api,
                    rag,
                    job,
                    registry,
                    lease_seconds=lease_seconds,
                    started_at=started_at,
                )
            elif kind == "purge_scope":
                _handle_purge_scope_job(api, rag, job)
            elif kind in ("purge_file", "purge"):
                _handle_purge_file_job(api, rag, job)
            else:
                raise PermanentJobError(f"Unsupported job kind: {kind}")
        except StaleLeaseError:
            logger.warning("Job %s aborted due to stale lease fencing token", jid)
        except Exception as exc:
            error_code = type(exc).__name__  # Sanitized error class only (never PII or secrets)
            is_permanent = _is_permanent_parse_error(exc) and kind in ("extract", "index")
            max_attempts = 1 if (is_permanent and kind == "extract") else 5
            extraction_status = "failed" if (is_permanent and kind == "extract") else None
            try:
                _fail_job(
                    api,
                    jid,
                    lease_token,
                    error_code=error_code,
                    max_attempts=max_attempts,
                    extraction_status=extraction_status,
                )
            except StaleLeaseError:
                logger.warning("Job %s lease expired before recording failure (%s)", jid, error_code)
            except Exception:
                # Re-raise so RabbitMQ consumer does NOT ACK when durable failure persistence failed
                raise
        return True
    finally:
        if owns_rag:
            rag.close()
        if owns_api:
            api.close()


def handle_queue_message(
    envelope: dict[str, Any],
    *,
    api_client: httpx.Client | None = None,
    rag_client: httpx.Client | None = None,
) -> str:
    """Process a RabbitMQ outbox envelope and return manual ACK decision (`ack`, `requeue`, `dlq`)."""
    if not isinstance(envelope, dict):
        return DLQ

    raw_job_id = envelope.get("job_id")
    if raw_job_id is None and isinstance(envelope.get("payload"), dict):
        raw_job_id = envelope["payload"].get("job_id")

    parsed_job_id: int | None = None
    if raw_job_id is not None:
        try:
            parsed_job_id = int(raw_job_id)
        except (TypeError, ValueError):
            return DLQ

    try:
        process_one(job_id=parsed_job_id, api_client=api_client, rag_client=rag_client)
        return ACK
    except Exception as exc:
        logger.warning("Queue message for job_id=%s failed transiently (%s); requeuing", parsed_job_id, type(exc).__name__)
        return REQUEUE


def run_worker(stop_event: threading.Event | None = None) -> None:
    """Main worker runtime: RabbitMQ consumer (when configured) + periodic heartbeat & expired-lease recovery."""
    heartbeat_interval = max(2.0, float(os.getenv("WORKER_HEARTBEAT_INTERVAL", "10.0")))
    fallback_poll_interval = max(1.0, float(os.getenv("WORKER_FALLBACK_POLL_SECONDS", "5.0")))
    _touch_health_file()

    state = {"last_beat": 0.0, "last_fallback": 0.0}

    with (
        httpx.Client(base_url=_api_url(), timeout=30.0) as api_client,
        httpx.Client(base_url=_rag_url(), timeout=300.0) as rag_client,
    ):
        def _maintenance_tick() -> None:
            _touch_health_file()
            now = time.monotonic()
            if now - state["last_beat"] >= heartbeat_interval:
                record_heartbeat("running", api_client=api_client)
                state["last_beat"] = now
            if now - state["last_fallback"] >= fallback_poll_interval:
                state["last_fallback"] = now
                try:
                    # Drain any expired-lease or backoff-ready jobs (A-02 recovery)
                    while process_one(job_id=None, api_client=api_client, rag_client=rag_client):
                        _touch_health_file()
                        if stop_event is not None and stop_event.is_set():
                            break
                except Exception as exc:
                    logger.warning("Fallback lease recovery poll failed (%s)", type(exc).__name__)

        _maintenance_tick()

        while stop_event is None or not stop_event.is_set():
            queue: IJobQueue | None = build_job_queue()
            if queue is not None:
                try:
                    queue.consume(
                        lambda env: handle_queue_message(env, api_client=api_client, rag_client=rag_client),
                        poll_interval=1.0,
                        on_idle=_maintenance_tick,
                        stop_event=stop_event,
                    )
                except QueueError as exc:
                    logger.warning("RabbitMQ consumer disconnected (%s); falling back to API poll", type(exc).__name__)
                    _maintenance_tick()
                    time.sleep(2.0)
                finally:
                    queue.close()
            else:
                _maintenance_tick()
                try:
                    if not process_one(job_id=None, api_client=api_client, rag_client=rag_client):
                        time.sleep(1.0)
                except Exception as exc:
                    logger.warning("Worker poll cycle failed (%s)", type(exc).__name__)
                    time.sleep(2.0)


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    run_worker()

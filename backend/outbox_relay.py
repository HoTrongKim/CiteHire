"""Transactional Outbox Relay Service (R07, C07, C08, C18).

SECURITY INVARIANT (C18):
- ZERO direct SQL / PostgreSQL credentials or imports (`database`, `processing`, `sqlalchemy`, `psycopg`).
- Communicates exclusively with Backend Internal API (`API_URL`) and RabbitMQ (`RABBITMQ_URL`).
- Publishes IDs-only event envelopes (ZERO CV text or PII content) with RabbitMQ publisher confirms.
"""
from __future__ import annotations

import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from infrastructure.queue_adapter import IJobQueue, QueueError, build_job_queue

logger = logging.getLogger(__name__)

# Strictly IDs/metadata only — NEVER forward CV text, quotes, or raw PII through RabbitMQ
ALLOWED_PAYLOAD_KEYS = frozenset(
    {
        "job_id",
        "cv_id",
        "cv_version_id",
        "application_id",
        "tenant_id",
        "org_id",
        "jd_revision_id",
        "jd_version_id",
        "access_epoch",
        "kind",
        "doc_kind",
        "idempotency_key",
    }
)


def _api_url() -> str:
    return os.getenv("API_URL", "http://api:8000").rstrip("/")


def _internal_headers() -> dict[str, str]:
    token = os.getenv("INTERNAL_API_TOKEN", "").strip()
    return {"X-Internal-Token": token} if token else {}


def _resolve_url(client: httpx.Client, path: str) -> str:
    base = str(getattr(client, "base_url", "") or "").strip()
    if base:
        return path
    return _api_url() + path


def _touch_health_file() -> None:
    default_path = "/tmp/relay.alive" if os.name != "nt" else str(Path(tempfile.gettempdir()) / "relay.alive")
    target = Path(os.getenv("RELAY_HEALTH_FILE", default_path))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def build_event_envelope(event: dict[str, Any]) -> dict[str, Any]:
    """Construct an IDs-only RabbitMQ envelope from a claimed outbox event (zero CV content)."""
    raw_payload = event.get("payload")
    safe_payload: dict[str, Any] = {}
    if isinstance(raw_payload, dict):
        for key in ALLOWED_PAYLOAD_KEYS:
            if key in raw_payload and raw_payload[key] is not None:
                safe_payload[key] = raw_payload[key]

    envelope: dict[str, Any] = {
        "event_id": event["id"],
        "job_id": event.get("job_id") or safe_payload.get("job_id"),
        "event_type": str(event.get("event_type") or "processing_job.enqueued"),
        "attempts": int(event.get("attempts") or 0),
        "payload": safe_payload,
    }
    return envelope


def relay_once(
    api_client: httpx.Client | None = None,
    queue: IJobQueue | None = None,
    *,
    limit: int = 50,
    retry_delay_seconds: float = 5.0,
) -> int:
    """Claim pending outbox events from Backend API, publish durably to RabbitMQ, and mark published/failed.

    Returns the number of events successfully published and marked published.
    """
    owns_client = api_client is None
    client = api_client or httpx.Client(base_url=_api_url(), timeout=10.0)
    owns_queue = False
    active_queue = queue
    if active_queue is None:
        active_queue = build_job_queue()
        owns_queue = active_queue is not None
    if active_queue is None:
        if owns_client:
            client.close()
        return 0

    published_count = 0
    headers = _internal_headers()
    try:
        resp = client.post(
            _resolve_url(client, "/internal/outbox/claim"),
            headers=headers,
            json={"limit": limit},
            timeout=10.0,
        )
        resp.raise_for_status()
        data = resp.json()
        events = data if isinstance(data, list) else (data.get("events", []) if isinstance(data, dict) else [])

        for event in events:
            event_id = event["id"]
            envelope = build_event_envelope(event)
            try:
                confirmed = active_queue.publish(envelope)
                if not confirmed:
                    raise QueueError("Publisher confirm returned False")
            except Exception as exc:
                logger.warning("Outbox relay publish failed for event %s (%s)", event_id, type(exc).__name__)
                try:
                    client.post(
                        _resolve_url(client, f"/internal/outbox/{event_id}/failed"),
                        headers=headers,
                        json={"retry_delay_seconds": float(retry_delay_seconds)},
                        timeout=10.0,
                    ).raise_for_status()
                except Exception as mark_exc:
                    logger.warning(
                        "Failed to mark outbox event %s failed (%s)", event_id, type(mark_exc).__name__
                    )
                continue

            client.post(
                _resolve_url(client, f"/internal/outbox/{event_id}/published"),
                headers=headers,
                timeout=10.0,
            ).raise_for_status()
            published_count += 1
        return published_count
    finally:
        if owns_queue:
            active_queue.close()
        if owns_client:
            client.close()


def run_relay_loop() -> None:
    poll_interval = max(0.2, float(os.getenv("OUTBOX_POLL_INTERVAL", "1.0")))
    batch_size = max(1, int(os.getenv("OUTBOX_BATCH_SIZE", "50")))
    _touch_health_file()

    queue: IJobQueue | None = None
    with httpx.Client(base_url=_api_url(), timeout=10.0) as client:
        while True:
            _touch_health_file()
            try:
                if queue is None:
                    queue = build_job_queue()
                if queue is None:
                    time.sleep(poll_interval)
                    continue
                count = relay_once(api_client=client, queue=queue, limit=batch_size)
                if count == 0:
                    time.sleep(poll_interval)
            except Exception as exc:
                logger.warning("Outbox relay cycle error (%s); retrying shortly", type(exc).__name__)
                if queue is not None:
                    queue.close()
                    queue = None
                time.sleep(min(5.0, poll_interval * 2))


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    run_relay_loop()

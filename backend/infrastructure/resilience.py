"""Circuit breaker & resilient HTTP helper (A-01, A-03: Closed -> Open -> Half-Open -> Closed)."""
from __future__ import annotations

import time
from threading import Lock
from typing import Any
from urllib.parse import urlsplit

import httpx


class DependencyUnavailableError(RuntimeError):
    """Sanitized dependency failure error (never leaks raw secrets or stack details)."""


class CircuitBreaker:
    """Per-host circuit breaker isolating LLM, Embedding, and Vector DB failures."""

    def __init__(self, failure_threshold: int = 3, cooldown_seconds: float = 15.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._lock = Lock()
        self._state: dict[str, dict[str, Any]] = {}

    def _entry(self, key: str) -> dict[str, Any]:
        return self._state.setdefault(key, {"failures": 0, "opened_at": 0.0, "status": "closed"})

    def before_call(self, key: str) -> None:
        with self._lock:
            entry = self._entry(key)
            if entry["status"] == "open":
                if time.monotonic() - entry["opened_at"] >= self.cooldown_seconds:
                    entry["status"] = "half_open"
                else:
                    raise DependencyUnavailableError(f"Circuit open for {key}")

    def record_success(self, key: str) -> None:
        with self._lock:
            self._state[key] = {"failures": 0, "opened_at": 0.0, "status": "closed"}

    def record_failure(self, key: str) -> None:
        with self._lock:
            entry = self._entry(key)
            entry["failures"] += 1
            if entry["failures"] >= self.failure_threshold or entry["status"] == "half_open":
                entry["status"] = "open"
                entry["opened_at"] = time.monotonic()

    def snapshot(self) -> dict[str, str]:
        with self._lock:
            now = time.monotonic()
            out: dict[str, str] = {}
            for key, entry in self._state.items():
                if entry["status"] == "open" and now - entry["opened_at"] >= self.cooldown_seconds:
                    out[key] = "half_open"
                else:
                    out[key] = entry["status"]
            return out

    def reset(self) -> None:
        with self._lock:
            self._state.clear()


default_breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=15.0)


def resilient_json_request(
    method: str,
    url: str,
    *,
    breaker: CircuitBreaker = default_breaker,
    timeout: float = 4.0,
    **kwargs: Any,
) -> dict[str, Any]:
    host = urlsplit(url).netloc or "local"
    breaker.before_call(host)
    try:
        response = httpx.request(method, url, timeout=timeout, **kwargs)
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        breaker.record_failure(host)
        raise DependencyUnavailableError(f"Dependency call failed ({type(exc).__name__})") from exc
    breaker.record_success(host)
    return payload

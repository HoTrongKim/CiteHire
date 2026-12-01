"""Circuit breakers, deadline budgets & resilient HTTP helpers (A-01, A-03, RT-09).

Implements independent named circuit breakers (`llm_breaker`, `vector_breaker`, `embed_breaker`)
with Closed -> Open -> Half-Open (single-probe) -> Closed transitions and strict connect/read timeouts.
"""
from __future__ import annotations

import time
from threading import Lock
from typing import Any
from urllib.parse import urlsplit

import httpx


class DependencyUnavailableError(RuntimeError):
    """Sanitized dependency failure error (never leaks raw secrets or stack details)."""


class DependencyTimeoutError(DependencyUnavailableError):
    """Raised when an upstream dependency or request deadline budget is exceeded (maps to HTTP 504)."""


class CircuitBreaker:
    """Per-host circuit breaker with true Half-Open single-probe protection."""

    def __init__(
        self,
        failure_threshold: int = 3,
        cooldown_seconds: float = 15.0,
        *,
        name: str = "default",
    ) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._lock = Lock()
        self._state: dict[str, dict[str, Any]] = {}

    def _entry(self, key: str) -> dict[str, Any]:
        return self._state.setdefault(
            key,
            {"failures": 0, "opened_at": 0.0, "status": "closed", "probe_in_flight": False},
        )

    def before_call(self, key: str) -> None:
        with self._lock:
            entry = self._entry(key)
            status = entry["status"]
            if status == "open":
                if time.monotonic() - entry["opened_at"] >= self.cooldown_seconds:
                    entry["status"] = "half_open"
                    entry["probe_in_flight"] = True
                else:
                    raise DependencyUnavailableError(f"Circuit open for {self.name}:{key}")
            elif status == "half_open":
                if entry.get("probe_in_flight", False):
                    raise DependencyUnavailableError(f"Circuit half-open probe in flight for {self.name}:{key}")
                entry["probe_in_flight"] = True

    def record_success(self, key: str) -> None:
        with self._lock:
            self._state[key] = {
                "failures": 0,
                "opened_at": 0.0,
                "status": "closed",
                "probe_in_flight": False,
            }

    def record_failure(self, key: str) -> None:
        with self._lock:
            entry = self._entry(key)
            entry["failures"] += 1
            entry["probe_in_flight"] = False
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


# Independent circuit breakers per external dependency domain (A-01, A-03, RT-09)
llm_breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=15.0, name="llm")
vector_breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=15.0, name="vector")
embed_breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=15.0, name="embed")
default_breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=15.0, name="default")


def all_circuit_breakers_snapshot() -> dict[str, dict[str, str]]:
    return {
        "llm": llm_breaker.snapshot(),
        "vector": vector_breaker.snapshot(),
        "embed": embed_breaker.snapshot(),
    }


def reset_all_breakers() -> None:
    llm_breaker.reset()
    vector_breaker.reset()
    embed_breaker.reset()
    default_breaker.reset()


def remaining_budget(
    deadline_epoch: float | None,
    default_timeout: float,
    *,
    max_timeout: float | None = None,
    min_floor: float = 0.05,
) -> float:
    """Compute remaining request timeout budget without exceeding deadline or per-dependency cap."""
    cap = min(default_timeout, max_timeout) if max_timeout is not None else default_timeout
    if deadline_epoch is None:
        return max(min_floor, cap)
    remaining = float(deadline_epoch) - time.time()
    if remaining <= min_floor:
        raise DependencyTimeoutError("Request deadline exceeded")
    return min(remaining, cap)


def build_httpx_timeout(timeout: float) -> httpx.Timeout:
    """Construct strict httpx.Timeout with fast connect/write/pool bounds (<= 2.0s)."""
    read_timeout = max(0.05, float(timeout))
    connect_bound = min(2.0, read_timeout)
    return httpx.Timeout(
        connect=connect_bound,
        read=read_timeout,
        write=connect_bound,
        pool=connect_bound,
    )


def resilient_json_request(
    method: str,
    url: str,
    *,
    breaker: CircuitBreaker = default_breaker,
    timeout: float = 4.0,
    **kwargs: Any,
) -> dict[str, Any]:
    if isinstance(timeout, (int, float)) and timeout <= 0:
        raise DependencyTimeoutError("Request timeout budget exhausted")

    host = urlsplit(url).netloc or "local"
    breaker.before_call(host)
    httpx_timeout = timeout if isinstance(timeout, httpx.Timeout) else build_httpx_timeout(float(timeout))
    try:
        response = httpx.request(method, url, timeout=httpx_timeout, **kwargs)
        response.raise_for_status()
        payload = response.json()
    except httpx.TimeoutException as exc:
        breaker.record_failure(host)
        raise DependencyTimeoutError(f"Dependency call timed out ({type(exc).__name__})") from exc
    except (httpx.HTTPError, ValueError) as exc:
        breaker.record_failure(host)
        raise DependencyUnavailableError(f"Dependency call failed ({type(exc).__name__})") from exc
    breaker.record_success(host)
    return payload

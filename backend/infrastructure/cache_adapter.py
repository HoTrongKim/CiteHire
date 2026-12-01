"""Scoped Result Cache Adapters implementing ICacheStore (P-03, S-03, C16)."""
from __future__ import annotations

import fnmatch
import json
import os
import time
from threading import Lock
from typing import Any

from domain.ports import ICacheStore

try:
    import redis  # type: ignore
except ImportError:  # pragma: no cover
    redis = None


class NullCacheAdapter(ICacheStore):
    def get(self, key: str) -> dict[str, Any] | None:
        return None

    def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
        return None

    def invalidate_prefix(self, prefix: str) -> int:
        return 0

    def invalidate_pattern(self, pattern: str) -> int:
        return 0

    def health(self) -> dict[str, Any]:
        return {"provider": "disabled", "status": "bypassed"}


class InMemoryCacheAdapter(ICacheStore):
    """Thread-safe TTL-aware in-memory cache for local/CI P-03 tests and standalone runs."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}

    def get(self, key: str) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if not entry:
                return None
            expires_at, value = entry
            if now >= expires_at:
                del self._entries[key]
                return None
            return dict(value)

    def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
        expires_at = time.monotonic() + max(1, int(ttl_seconds))
        with self._lock:
            self._entries[key] = (expires_at, dict(value))

    def invalidate_prefix(self, prefix: str) -> int:
        with self._lock:
            keys = [k for k in self._entries if k.startswith(prefix)]
            for k in keys:
                del self._entries[k]
            return len(keys)

    def invalidate_pattern(self, pattern: str) -> int:
        with self._lock:
            keys = [k for k in self._entries if fnmatch.fnmatchcase(k, pattern)]
            for k in keys:
                del self._entries[k]
            return len(keys)

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {"provider": "memory", "status": "available", "keys": len(self._entries)}


class RedisCacheAdapter(ICacheStore):
    """Version-, tenant-, and epoch-aware Redis cache; safely bypasses on Redis outage (C16)."""

    def __init__(self, url: str | None = None) -> None:
        self._url = url or os.getenv("REDIS_URL", "")
        self._client = (
            redis.Redis.from_url(
                self._url,
                socket_timeout=1.5,
                socket_connect_timeout=1.5,
                decode_responses=True,
            )
            if (redis and self._url)
            else None
        )

    def get(self, key: str) -> dict[str, Any] | None:
        if not self._client:
            return None
        try:
            raw = self._client.get(key)
            return json.loads(raw) if raw else None
        except Exception:
            return None

    def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
        if not self._client:
            return
        try:
            self._client.setex(key, ttl_seconds, json.dumps(value, ensure_ascii=False))
        except Exception:
            return

    def invalidate_prefix(self, prefix: str) -> int:
        return self.invalidate_pattern(f"{prefix}*")

    def invalidate_pattern(self, pattern: str) -> int:
        if not self._client:
            return 0
        removed = 0
        try:
            for key in self._client.scan_iter(match=pattern):
                removed += int(self._client.delete(key))
        except Exception:
            return 0
        return removed

    def health(self) -> dict[str, Any]:
        if not self._client:
            return {"provider": "redis", "status": "unconfigured"}
        try:
            self._client.ping()
            return {"provider": "redis", "status": "available"}
        except Exception:
            return {"provider": "redis", "status": "unavailable"}


def build_cache_store() -> ICacheStore:
    if os.getenv("REDIS_URL"):
        return RedisCacheAdapter()
    if os.getenv("CACHE_PROVIDER", "").strip().lower() == "memory":
        return InMemoryCacheAdapter()
    return NullCacheAdapter()

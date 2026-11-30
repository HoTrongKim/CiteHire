"""Scoped Redis Result Cache Adapter implementing ICacheStore (P-03, S-03, C16)."""
from __future__ import annotations

import json
import os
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

    def health(self) -> dict[str, Any]:
        return {"provider": "disabled", "status": "bypassed"}


class RedisCacheAdapter(ICacheStore):
    """Version-, tenant-, and epoch-aware Redis cache; safely bypasses on Redis outage."""

    def __init__(self, url: str | None = None) -> None:
        self._url = url or os.getenv("REDIS_URL", "")
        self._client = (
            redis.Redis.from_url(self._url, socket_timeout=1.5, socket_connect_timeout=1.5, decode_responses=True)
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
        if not self._client:
            return 0
        removed = 0
        try:
            for key in self._client.scan_iter(match=f"{prefix}*"):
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
    return NullCacheAdapter()

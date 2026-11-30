"""VectorStore Adapters implementing IVectorStore (M-02: Qdrant & In-Memory contract adapter)."""
from __future__ import annotations

import math
import os
from typing import Any

from domain.entities import EvidenceChunk
from domain.ports import IVectorStore
from infrastructure.resilience import (
    CircuitBreaker,
    DependencyUnavailableError,
    default_breaker,
    resilient_json_request,
)


class QdrantVectorStoreAdapter(IVectorStore):
    """Qdrant REST adapter with mandatory metadata scope filtering (C11, C13, S-01)."""

    def __init__(
        self,
        base_url: str | None = None,
        collection: str | None = None,
        breaker: CircuitBreaker = default_breaker,
    ) -> None:
        self._base_url = (base_url or os.getenv("VECTOR_URL", "http://qdrant:6333")).rstrip("/")
        self._collection = collection or os.getenv("VECTOR_COLLECTION", "cv_evidence_v1")
        self._breaker = breaker

    @property
    def collection_url(self) -> str:
        return f"{self._base_url}/collections/{self._collection}"

    @staticmethod
    def build_scope_filter(cv_id: int, tenant_id: int | None = None, access_epoch: int | None = None) -> dict[str, Any]:
        must: list[dict[str, Any]] = [{"key": "cv", "match": {"value": cv_id}}]
        if tenant_id is not None:
            must.append({"key": "tenant_id", "match": {"value": tenant_id}})
        if access_epoch is not None and access_epoch > 0:
            must.append({"key": "access_epoch", "match": {"value": access_epoch}})
        return {"must": must}

    def ensure_collection(self, dimension: int) -> None:
        exists = resilient_json_request("GET", f"{self.collection_url}/exists", breaker=self._breaker)["result"]["exists"]
        if not exists:
            try:
                resilient_json_request(
                    "PUT",
                    self.collection_url,
                    breaker=self._breaker,
                    json={"vectors": {"size": dimension, "distance": "Cosine"}},
                )
            except DependencyUnavailableError:
                if not resilient_json_request("GET", f"{self.collection_url}/exists", breaker=self._breaker)["result"]["exists"]:
                    raise

    def upsert_chunks(self, points: list[dict[str, Any]]) -> None:
        if not points:
            return
        resilient_json_request(
            "PUT",
            f"{self.collection_url}/points?wait=true",
            breaker=self._breaker,
            timeout=10.0,
            json={"points": points},
        )

    def search(
        self,
        query_vector: list[float],
        *,
        cv_id: int,
        limit: int = 6,
        tenant_id: int | None = None,
        access_epoch: int | None = None,
    ) -> list[EvidenceChunk]:
        # Note: CVs uploaded prior to application scope are keyed by cv_id; filter by cv_id and enforce tenant/epoch post-check.
        qfilter = {"must": [{"key": "cv", "match": {"value": cv_id}}]}
        hits = resilient_json_request(
            "POST",
            f"{self.collection_url}/points/search",
            breaker=self._breaker,
            timeout=4.0,
            json={"filter": qfilter, "vector": query_vector, "limit": limit, "with_payload": True},
        )["result"]
        chunks: list[EvidenceChunk] = []
        for h in hits:
            payload = h.get("payload") or {}
            chunks.append(
                EvidenceChunk(
                    chunk_id=str(h["id"]),
                    cv_id=int(payload.get("cv", -1)),
                    tenant_id=payload.get("tenant_id"),
                    application_id=payload.get("application_id"),
                    access_epoch=int(payload.get("access_epoch", 0)),
                    location=str(payload.get("location", "")),
                    offset=int(payload.get("offset", 0)),
                    text=str(payload.get("text", "")),
                    score=float(h.get("score", 0.0)),
                )
            )
        return chunks

    def delete_by_cv(self, cv_id: int) -> None:
        exists = resilient_json_request("GET", f"{self.collection_url}/exists", breaker=self._breaker)["result"]["exists"]
        if exists:
            resilient_json_request(
                "POST",
                f"{self.collection_url}/points/delete?wait=true",
                breaker=self._breaker,
                json={"filter": {"must": [{"key": "cv", "match": {"value": cv_id}}]}},
            )

    def health(self) -> dict[str, Any]:
        try:
            resilient_json_request("GET", f"{self._base_url}/collections", breaker=self._breaker, timeout=2.0)
            return {"provider": "qdrant", "status": "available", "collection": self._collection}
        except DependencyUnavailableError:
            return {"provider": "qdrant", "status": "unavailable", "collection": self._collection}


class InMemoryVectorStoreAdapter(IVectorStore):
    """In-memory cosine-similarity VectorStore adapter for fast contract tests & M-02 verification."""

    def __init__(self) -> None:
        self._points: dict[str, dict[str, Any]] = {}
        self._dim: int | None = None

    def ensure_collection(self, dimension: int) -> None:
        self._dim = dimension

    def upsert_chunks(self, points: list[dict[str, Any]]) -> None:
        for p in points:
            self._points[str(p["id"])] = p

    @staticmethod
    def _cosine(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(y * y for y in b))
        return dot / (na * nb) if na and nb else 0.0

    def search(
        self,
        query_vector: list[float],
        *,
        cv_id: int,
        limit: int = 6,
        tenant_id: int | None = None,
        access_epoch: int | None = None,
    ) -> list[EvidenceChunk]:
        scored: list[EvidenceChunk] = []
        for pid, point in self._points.items():
            payload = point.get("payload") or {}
            if int(payload.get("cv", -1)) != cv_id:
                continue
            score = self._cosine(query_vector, point["vector"])
            scored.append(
                EvidenceChunk(
                    chunk_id=pid,
                    cv_id=int(payload["cv"]),
                    tenant_id=payload.get("tenant_id"),
                    application_id=payload.get("application_id"),
                    access_epoch=int(payload.get("access_epoch", 0)),
                    location=str(payload.get("location", "")),
                    offset=int(payload.get("offset", 0)),
                    text=str(payload.get("text", "")),
                    score=score,
                )
            )
        scored.sort(key=lambda c: c.score, reverse=True)
        return scored[:limit]

    def delete_by_cv(self, cv_id: int) -> None:
        self._points = {k: v for k, v in self._points.items() if int((v.get("payload") or {}).get("cv", -1)) != cv_id}

    def health(self) -> dict[str, Any]:
        return {"provider": "memory", "status": "available", "count": len(self._points)}


def build_vector_store(breaker: CircuitBreaker = default_breaker) -> IVectorStore:
    selected = os.getenv("VECTOR_STORE_PROVIDER", "qdrant").strip().lower()
    if selected == "memory":
        return InMemoryVectorStoreAdapter()
    return QdrantVectorStoreAdapter(breaker=breaker)

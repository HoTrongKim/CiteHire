"""VectorStore Adapters implementing IVectorStore (M-02: Qdrant, ChromaDB & In-Memory).

Enforces mandatory multi-tenant, application, and access_epoch scope filtering across every adapter
(S-01, C11, C13, R2, A-03).
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from threading import Lock
from typing import Any

from domain.entities import EvidenceChunk
from domain.ports import IVectorStore
from infrastructure.resilience import (
    CircuitBreaker,
    DependencyUnavailableError,
    resilient_json_request,
    vector_breaker,
)

try:
    import chromadb  # type: ignore
except ImportError:  # pragma: no cover
    chromadb = None

_QDRANT_INDEXED_FIELDS = ("tenant_id", "application_id", "cv", "access_epoch")


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _chunk_from_payload(chunk_id: str, payload: dict[str, Any], score: float = 0.0) -> EvidenceChunk:
    return EvidenceChunk(
        chunk_id=str(payload.get("chunk_id") or chunk_id),
        cv_id=int(payload.get("cv", -1)),
        tenant_id=payload.get("tenant_id"),
        application_id=payload.get("application_id"),
        access_epoch=int(payload.get("access_epoch", 0)),
        location=str(payload.get("location", "")),
        offset=int(payload.get("offset", 0)),
        text=str(payload.get("text", "")),
        score=float(score),
        cv_version_id=payload.get("cv_version_id"),
        doc_kind=str(payload.get("doc_kind", "CV")),
        ordinal=int(payload.get("ordinal", 0)),
        page_no=payload.get("page_no"),
        paragraph_no=payload.get("paragraph_no"),
        embedding_version=str(payload.get("embedding_version", "")),
    )


def _matches_scope(
    payload: dict[str, Any],
    *,
    cv_id: int,
    tenant_id: int | None = None,
    application_id: int | None = None,
    access_epoch: int | None = None,
) -> bool:
    if payload.get("cv") is None or int(payload["cv"]) != cv_id:
        return False
    if tenant_id is not None and payload.get("tenant_id") != tenant_id:
        return False
    if application_id is not None and payload.get("application_id") != application_id:
        return False
    if access_epoch is not None and payload.get("access_epoch") != access_epoch:
        return False
    return True


class QdrantVectorStoreAdapter(IVectorStore):
    """Qdrant REST adapter with mandatory metadata scope filtering and payload indexes (C11, C13, S-01)."""

    UPSERT_BATCH_SIZE = 256

    def __init__(
        self,
        base_url: str | None = None,
        collection: str | None = None,
        breaker: CircuitBreaker = vector_breaker,
    ) -> None:
        self._base_url = (base_url or os.getenv("VECTOR_URL", "http://qdrant:6333")).rstrip("/")
        self._collection = collection or os.getenv("VECTOR_COLLECTION", "cv_evidence_v1")
        self._breaker = breaker
        self._indexed_collections: set[str] = set()

    @property
    def collection_url(self) -> str:
        return f"{self._base_url}/collections/{self._collection}"

    @staticmethod
    def build_scope_filter(
        cv_id: int,
        tenant_id: int | None = None,
        application_id: int | None = None,
        access_epoch: int | None = None,
    ) -> dict[str, Any]:
        must: list[dict[str, Any]] = [{"key": "cv", "match": {"value": cv_id}}]
        if tenant_id is not None:
            must.append({"key": "tenant_id", "match": {"value": tenant_id}})
        if application_id is not None:
            must.append({"key": "application_id", "match": {"value": application_id}})
        if access_epoch is not None:
            must.append({"key": "access_epoch", "match": {"value": access_epoch}})
        return {"must": must}

    @staticmethod
    def build_application_scope_filter(
        application_id: int,
        tenant_id: int | None = None,
    ) -> dict[str, Any]:
        must: list[dict[str, Any]] = [{"key": "application_id", "match": {"value": application_id}}]
        if tenant_id is not None:
            must.append({"key": "tenant_id", "match": {"value": tenant_id}})
        return {"must": must}

    def _ensure_payload_indexes(self) -> None:
        if self._collection in self._indexed_collections:
            return
        for field_name in _QDRANT_INDEXED_FIELDS:
            try:
                resilient_json_request(
                    "PUT",
                    f"{self.collection_url}/index?wait=true",
                    breaker=self._breaker,
                    timeout=4.0,
                    json={"field_name": field_name, "field_schema": "integer"},
                )
            except DependencyUnavailableError:
                # Non-fatal if index already exists or backend rejects duplicate index definition
                continue
        self._indexed_collections.add(self._collection)

    def ensure_collection(self, dimension: int) -> None:
        exists = resilient_json_request(
            "GET",
            f"{self.collection_url}/exists",
            breaker=self._breaker,
            timeout=4.0,
        )["result"]["exists"]
        if not exists:
            try:
                resilient_json_request(
                    "PUT",
                    self.collection_url,
                    breaker=self._breaker,
                    timeout=4.0,
                    json={"vectors": {"size": dimension, "distance": "Cosine"}},
                )
            except DependencyUnavailableError:
                if not resilient_json_request(
                    "GET",
                    f"{self.collection_url}/exists",
                    breaker=self._breaker,
                    timeout=4.0,
                )["result"]["exists"]:
                    raise
        self._ensure_payload_indexes()

    def upsert_chunks(self, points: list[dict[str, Any]]) -> None:
        if not points:
            return
        for offset in range(0, len(points), self.UPSERT_BATCH_SIZE):
            batch = points[offset : offset + self.UPSERT_BATCH_SIZE]
            resilient_json_request(
                "PUT",
                f"{self.collection_url}/points?wait=true",
                breaker=self._breaker,
                timeout=10.0,
                json={"points": batch},
            )

    def search(
        self,
        query_vector: list[float],
        *,
        cv_id: int,
        limit: int = 6,
        tenant_id: int | None = None,
        application_id: int | None = None,
        access_epoch: int | None = None,
        timeout: float | None = None,
    ) -> list[EvidenceChunk]:
        qfilter = self.build_scope_filter(
            cv_id,
            tenant_id=tenant_id,
            application_id=application_id,
            access_epoch=access_epoch,
        )
        eff_timeout = min(float(timeout), 4.0) if timeout is not None else 4.0
        hits = resilient_json_request(
            "POST",
            f"{self.collection_url}/points/search",
            breaker=self._breaker,
            timeout=eff_timeout,
            json={"filter": qfilter, "vector": query_vector, "limit": limit, "with_payload": True},
        )["result"]
        return [
            _chunk_from_payload(str(h["id"]), h.get("payload") or {}, float(h.get("score", 0.0)))
            for h in hits
        ]

    def delete_by_cv(self, cv_id: int) -> None:
        exists = resilient_json_request(
            "GET",
            f"{self.collection_url}/exists",
            breaker=self._breaker,
            timeout=4.0,
        )["result"]["exists"]
        if exists:
            resilient_json_request(
                "POST",
                f"{self.collection_url}/points/delete?wait=true",
                breaker=self._breaker,
                timeout=4.0,
                json={"filter": {"must": [{"key": "cv", "match": {"value": cv_id}}]}},
            )

    def delete_by_scope(self, application_id: int, tenant_id: int | None = None) -> None:
        exists = resilient_json_request(
            "GET",
            f"{self.collection_url}/exists",
            breaker=self._breaker,
            timeout=4.0,
        )["result"]["exists"]
        if exists:
            qfilter = self.build_application_scope_filter(application_id, tenant_id=tenant_id)
            resilient_json_request(
                "POST",
                f"{self.collection_url}/points/delete?wait=true",
                breaker=self._breaker,
                timeout=4.0,
                json={"filter": qfilter},
            )

    def export_points(self, page_size: int = 256) -> list[dict[str, Any]]:
        """Scroll all points (with vectors and payloads) for M-02 cross-DB reindex verification."""
        exists = resilient_json_request(
            "GET",
            f"{self.collection_url}/exists",
            breaker=self._breaker,
            timeout=4.0,
        )["result"]["exists"]
        if not exists:
            return []
        collected: list[dict[str, Any]] = []
        next_offset: Any = None
        while True:
            body: dict[str, Any] = {"limit": page_size, "with_payload": True, "with_vector": True}
            if next_offset is not None:
                body["offset"] = next_offset
            res = resilient_json_request(
                "POST",
                f"{self.collection_url}/points/scroll",
                breaker=self._breaker,
                timeout=10.0,
                json=body,
            )["result"]
            for p in res.get("points") or []:
                collected.append(
                    {
                        "id": str(p["id"]),
                        "vector": p["vector"],
                        "payload": p.get("payload") or {},
                    }
                )
            next_offset = res.get("next_page_offset")
            if next_offset is None:
                break
        return collected

    def health(self) -> dict[str, Any]:
        try:
            resilient_json_request("GET", f"{self._base_url}/collections", breaker=self._breaker, timeout=2.0)
            return {"provider": "qdrant", "status": "available", "collection": self._collection}
        except DependencyUnavailableError:
            return {"provider": "qdrant", "status": "unavailable", "collection": self._collection}


class ChromaVectorStoreAdapter(IVectorStore):
    """ChromaDB VectorStore adapter (M-02: selected via VECTOR_STORE_PROVIDER=chroma).

    Supports:
    1. Remote ChromaDB HTTP REST server (`CHROMA_URL`, v2 API with v1 fallback).
    2. Local `chromadb` PersistentClient / EphemeralClient when `chromadb` package is installed.
    3. Built-in local persistent Chroma-compatible store (`CHROMA_PERSIST_DIR` or `:memory:`)
       enforcing identical Chroma `$and`/`$eq` metadata filtering when neither server nor SDK is present.
    """

    def __init__(
        self,
        base_url: str | None = None,
        collection: str | None = None,
        persist_dir: str | None = None,
        breaker: CircuitBreaker = vector_breaker,
    ) -> None:
        self._base_url = (base_url if base_url is not None else os.getenv("CHROMA_URL", "")).strip().rstrip("/")
        self._collection = collection or os.getenv("VECTOR_COLLECTION", "cv_evidence_v1")
        self._persist_dir = persist_dir if persist_dir is not None else os.getenv("CHROMA_PERSIST_DIR", "")
        self._breaker = breaker
        self._collection_id: str | None = None
        self._api_prefix: str | None = None
        self._dim: int | None = None
        self._lock = Lock()
        self._local_points: dict[str, dict[str, Any]] = {}
        self._chroma_client: Any = None
        self._chroma_collection: Any = None

        if not self._base_url:
            if chromadb is not None:
                if self._persist_dir and self._persist_dir != ":memory:":
                    Path(self._persist_dir).mkdir(parents=True, exist_ok=True)
                    self._chroma_client = chromadb.PersistentClient(path=self._persist_dir)
                else:
                    self._chroma_client = chromadb.EphemeralClient()
            elif self._persist_dir and self._persist_dir != ":memory:":
                self._load_local_file()

    @property
    def _local_file_path(self) -> Path | None:
        if not self._persist_dir or self._persist_dir == ":memory:":
            return None
        return Path(self._persist_dir) / f"{self._collection}.chroma.json"

    def _load_local_file(self) -> None:
        path = self._local_file_path
        if path and path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self._dim = data.get("dimension")
                self._local_points = data.get("points") or {}
            except (OSError, ValueError):
                self._local_points = {}

    def _save_local_file(self) -> None:
        path = self._local_file_path
        if not path:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"collection": self._collection, "dimension": self._dim, "points": self._local_points}),
            encoding="utf-8",
        )

    @staticmethod
    def _sanitize_metadata(payload: dict[str, Any]) -> dict[str, Any]:
        """Chroma metadata values must be str/int/float/bool (no None values)."""
        clean: dict[str, Any] = {}
        for k, v in payload.items():
            if k == "text" or v is None:
                continue
            if isinstance(v, (str, int, float, bool)):
                clean[k] = v
            else:
                clean[k] = str(v)
        return clean

    @staticmethod
    def build_where_filter(
        cv_id: int,
        tenant_id: int | None = None,
        application_id: int | None = None,
        access_epoch: int | None = None,
    ) -> dict[str, Any]:
        clauses: list[dict[str, Any]] = [{"cv": {"$eq": cv_id}}]
        if tenant_id is not None:
            clauses.append({"tenant_id": {"$eq": tenant_id}})
        if application_id is not None:
            clauses.append({"application_id": {"$eq": application_id}})
        if access_epoch is not None:
            clauses.append({"access_epoch": {"$eq": access_epoch}})
        return clauses[0] if len(clauses) == 1 else {"$and": clauses}

    @staticmethod
    def build_scope_where(application_id: int, tenant_id: int | None = None) -> dict[str, Any]:
        clauses: list[dict[str, Any]] = [{"application_id": {"$eq": application_id}}]
        if tenant_id is not None:
            clauses.append({"tenant_id": {"$eq": tenant_id}})
        return clauses[0] if len(clauses) == 1 else {"$and": clauses}

    def _http_prefix(self) -> str:
        if self._api_prefix:
            return self._api_prefix
        v2 = f"{self._base_url}/api/v2/tenants/default_tenant/databases/default_database"
        try:
            resilient_json_request("GET", f"{self._base_url}/api/v2/heartbeat", breaker=self._breaker, timeout=2.0)
            self._api_prefix = v2
            return v2
        except DependencyUnavailableError:
            self._api_prefix = f"{self._base_url}/api/v1"
            return self._api_prefix

    def _ensure_http_collection(self) -> str:
        if self._collection_id:
            return self._collection_id
        prefix = self._http_prefix()
        res = resilient_json_request(
            "POST",
            f"{prefix}/collections",
            breaker=self._breaker,
            timeout=4.0,
            json={
                "name": self._collection,
                "get_or_create": True,
                "metadata": {"hnsw:space": "cosine"},
            },
        )
        self._collection_id = str(res["id"])
        return self._collection_id

    def ensure_collection(self, dimension: int) -> None:
        self._dim = dimension
        if self._base_url:
            self._ensure_http_collection()
            return
        if self._chroma_client is not None:
            self._chroma_collection = self._chroma_client.get_or_create_collection(
                name=self._collection,
                metadata={"hnsw:space": "cosine"},
            )
            return
        with self._lock:
            self._save_local_file()

    def upsert_chunks(self, points: list[dict[str, Any]]) -> None:
        if not points:
            return
        if self._base_url:
            cid = self._ensure_http_collection()
            prefix = self._http_prefix()
            ids = [str(p["id"]) for p in points]
            embeddings = [p["vector"] for p in points]
            documents = [str((p.get("payload") or {}).get("text", "")) for p in points]
            metadatas = [self._sanitize_metadata(p.get("payload") or {}) for p in points]
            resilient_json_request(
                "POST",
                f"{prefix}/collections/{cid}/upsert",
                breaker=self._breaker,
                timeout=10.0,
                json={
                    "ids": ids,
                    "embeddings": embeddings,
                    "documents": documents,
                    "metadatas": metadatas,
                },
            )
            return
        if self._chroma_client is not None:
            if self._chroma_collection is None:
                self.ensure_collection(len(points[0]["vector"]))
            self._chroma_collection.upsert(
                ids=[str(p["id"]) for p in points],
                embeddings=[p["vector"] for p in points],
                documents=[str((p.get("payload") or {}).get("text", "")) for p in points],
                metadatas=[self._sanitize_metadata(p.get("payload") or {}) for p in points],
            )
            return
        with self._lock:
            for p in points:
                self._local_points[str(p["id"])] = {
                    "id": str(p["id"]),
                    "vector": list(p["vector"]),
                    "payload": dict(p.get("payload") or {}),
                }
            self._save_local_file()

    def search(
        self,
        query_vector: list[float],
        *,
        cv_id: int,
        limit: int = 6,
        tenant_id: int | None = None,
        application_id: int | None = None,
        access_epoch: int | None = None,
        timeout: float | None = None,
    ) -> list[EvidenceChunk]:
        where = self.build_where_filter(
            cv_id,
            tenant_id=tenant_id,
            application_id=application_id,
            access_epoch=access_epoch,
        )
        if self._base_url:
            cid = self._ensure_http_collection()
            prefix = self._http_prefix()
            eff_timeout = min(float(timeout), 4.0) if timeout is not None else 4.0
            res = resilient_json_request(
                "POST",
                f"{prefix}/collections/{cid}/query",
                breaker=self._breaker,
                timeout=eff_timeout,
                json={
                    "query_embeddings": [query_vector],
                    "n_results": limit,
                    "where": where,
                    "include": ["documents", "metadatas", "distances"],
                },
            )
            ids = (res.get("ids") or [[]])[0]
            docs = (res.get("documents") or [[]])[0]
            metas = (res.get("metadatas") or [[]])[0]
            dists = (res.get("distances") or [[]])[0]
            chunks: list[EvidenceChunk] = []
            for pid, doc, meta, dist in zip(ids, docs, metas, dists):
                payload = dict(meta or {})
                payload["text"] = doc or payload.get("text", "")
                score = max(0.0, 1.0 - float(dist)) if dist is not None else 0.0
                chunks.append(_chunk_from_payload(str(pid), payload, score))
            return chunks

        if self._chroma_client is not None:
            if self._chroma_collection is None:
                return []
            total = self._chroma_collection.count()
            if total == 0:
                return []
            res = self._chroma_collection.query(
                query_embeddings=[query_vector],
                n_results=min(limit, total),
                where=where,
                include=["documents", "metadatas", "distances"],
            )
            ids = (res.get("ids") or [[]])[0]
            docs = (res.get("documents") or [[]])[0]
            metas = (res.get("metadatas") or [[]])[0]
            dists = (res.get("distances") or [[]])[0]
            chunks = []
            for pid, doc, meta, dist in zip(ids, docs, metas, dists):
                payload = dict(meta or {})
                payload["text"] = doc or payload.get("text", "")
                score = max(0.0, 1.0 - float(dist)) if dist is not None else 0.0
                chunks.append(_chunk_from_payload(str(pid), payload, score))
            return chunks

        with self._lock:
            scored: list[EvidenceChunk] = []
            for pid, point in self._local_points.items():
                payload = point.get("payload") or {}
                if not _matches_scope(
                    payload,
                    cv_id=cv_id,
                    tenant_id=tenant_id,
                    application_id=application_id,
                    access_epoch=access_epoch,
                ):
                    continue
                score = _cosine_similarity(query_vector, point["vector"])
                scored.append(_chunk_from_payload(pid, payload, score))
            scored.sort(key=lambda c: c.score, reverse=True)
            return scored[:limit]

    def delete_by_cv(self, cv_id: int) -> None:
        if self._base_url:
            cid = self._ensure_http_collection()
            prefix = self._http_prefix()
            resilient_json_request(
                "POST",
                f"{prefix}/collections/{cid}/delete",
                breaker=self._breaker,
                timeout=4.0,
                json={"where": {"cv": {"$eq": cv_id}}},
            )
            return
        if self._chroma_client is not None:
            if self._chroma_collection is not None:
                self._chroma_collection.delete(where={"cv": {"$eq": cv_id}})
            return
        with self._lock:
            self._local_points = {
                k: v
                for k, v in self._local_points.items()
                if int((v.get("payload") or {}).get("cv", -1)) != cv_id
            }
            self._save_local_file()

    def delete_by_scope(self, application_id: int, tenant_id: int | None = None) -> None:
        where = self.build_scope_where(application_id, tenant_id=tenant_id)
        if self._base_url:
            cid = self._ensure_http_collection()
            prefix = self._http_prefix()
            resilient_json_request(
                "POST",
                f"{prefix}/collections/{cid}/delete",
                breaker=self._breaker,
                timeout=4.0,
                json={"where": where},
            )
            return
        if self._chroma_client is not None:
            if self._chroma_collection is not None:
                self._chroma_collection.delete(where=where)
            return
        with self._lock:
            kept: dict[str, dict[str, Any]] = {}
            for k, v in self._local_points.items():
                payload = v.get("payload") or {}
                same_app = payload.get("application_id") == application_id
                same_tenant = tenant_id is None or payload.get("tenant_id") == tenant_id
                if same_app and same_tenant:
                    continue
                kept[k] = v
            self._local_points = kept
            self._save_local_file()

    def export_points(self) -> list[dict[str, Any]]:
        """Export all stored points (id, vector, payload) for M-02 cross-DB reindex parity checks."""
        if self._base_url:
            cid = self._ensure_http_collection()
            prefix = self._http_prefix()
            res = resilient_json_request(
                "POST",
                f"{prefix}/collections/{cid}/get",
                breaker=self._breaker,
                timeout=10.0,
                json={"include": ["embeddings", "documents", "metadatas"]},
            )
            ids = res.get("ids") or []
            embs = res.get("embeddings") or []
            docs = res.get("documents") or []
            metas = res.get("metadatas") or []
            out: list[dict[str, Any]] = []
            for pid, vec, doc, meta in zip(ids, embs, docs, metas):
                payload = dict(meta or {})
                payload["text"] = doc or payload.get("text", "")
                out.append({"id": str(pid), "vector": list(vec), "payload": payload})
            return out
        if self._chroma_client is not None:
            if self._chroma_collection is None:
                return []
            res = self._chroma_collection.get(include=["embeddings", "documents", "metadatas"])
            ids = res.get("ids") or []
            embs = res.get("embeddings") or []
            docs = res.get("documents") or []
            metas = res.get("metadatas") or []
            out = []
            for pid, vec, doc, meta in zip(ids, embs, docs, metas):
                payload = dict(meta or {})
                payload["text"] = doc or payload.get("text", "")
                out.append({"id": str(pid), "vector": list(vec), "payload": payload})
            return out
        with self._lock:
            return [
                {"id": pid, "vector": list(pt["vector"]), "payload": dict(pt.get("payload") or {})}
                for pid, pt in self._local_points.items()
            ]

    def health(self) -> dict[str, Any]:
        if self._base_url:
            try:
                self._http_prefix()
                return {"provider": "chroma", "status": "available", "collection": self._collection, "mode": "http"}
            except DependencyUnavailableError:
                return {"provider": "chroma", "status": "unavailable", "collection": self._collection, "mode": "http"}
        if self._chroma_client is not None:
            count = self._chroma_collection.count() if self._chroma_collection is not None else 0
            return {
                "provider": "chroma",
                "status": "available",
                "collection": self._collection,
                "mode": "embedded",
                "count": count,
            }
        with self._lock:
            return {
                "provider": "chroma",
                "status": "available",
                "collection": self._collection,
                "mode": "local_persistent" if self._local_file_path else "local_memory",
                "count": len(self._local_points),
            }


class InMemoryVectorStoreAdapter(IVectorStore):
    """In-memory cosine-similarity VectorStore adapter with full G3 scope filtering (M-02, S-01)."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._points: dict[str, dict[str, Any]] = {}
        self._dim: int | None = None

    def ensure_collection(self, dimension: int) -> None:
        self._dim = dimension

    def upsert_chunks(self, points: list[dict[str, Any]]) -> None:
        with self._lock:
            for p in points:
                self._points[str(p["id"])] = p

    @staticmethod
    def _cosine(a: list[float], b: list[float]) -> float:
        return _cosine_similarity(a, b)

    def search(
        self,
        query_vector: list[float],
        *,
        cv_id: int,
        limit: int = 6,
        tenant_id: int | None = None,
        application_id: int | None = None,
        access_epoch: int | None = None,
        timeout: float | None = None,
    ) -> list[EvidenceChunk]:
        with self._lock:
            scored: list[EvidenceChunk] = []
            for pid, point in self._points.items():
                payload = point.get("payload") or {}
                if not _matches_scope(
                    payload,
                    cv_id=cv_id,
                    tenant_id=tenant_id,
                    application_id=application_id,
                    access_epoch=access_epoch,
                ):
                    continue
                score = _cosine_similarity(query_vector, point["vector"])
                scored.append(_chunk_from_payload(pid, payload, score))
            scored.sort(key=lambda c: c.score, reverse=True)
            return scored[:limit]

    def delete_by_cv(self, cv_id: int) -> None:
        with self._lock:
            self._points = {
                k: v
                for k, v in self._points.items()
                if int((v.get("payload") or {}).get("cv", -1)) != cv_id
            }

    def delete_by_scope(self, application_id: int, tenant_id: int | None = None) -> None:
        with self._lock:
            kept: dict[str, dict[str, Any]] = {}
            for k, v in self._points.items():
                payload = v.get("payload") or {}
                same_app = payload.get("application_id") == application_id
                same_tenant = tenant_id is None or payload.get("tenant_id") == tenant_id
                if same_app and same_tenant:
                    continue
                kept[k] = v
            self._points = kept

    def export_points(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {"id": pid, "vector": list(pt["vector"]), "payload": dict(pt.get("payload") or {})}
                for pid, pt in self._points.items()
            ]

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {"provider": "memory", "status": "available", "count": len(self._points)}


def build_vector_store(breaker: CircuitBreaker = vector_breaker) -> IVectorStore:
    selected = os.getenv("VECTOR_STORE_PROVIDER", "qdrant").strip().lower()
    if selected == "memory":
        return InMemoryVectorStoreAdapter()
    if selected == "chroma":
        return ChromaVectorStoreAdapter(breaker=breaker)
    return QdrantVectorStoreAdapter(breaker=breaker)

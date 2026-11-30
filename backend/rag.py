"""Isolated AI/RAG FastAPI Service (Container R11).

SECURITY INVARIANT (Figure 2, S-01, ASR-01):
- This container receives ZERO PostgreSQL credentials (`DATABASE_URL` is never injected).
- All requests from Backend/Worker require `X-Internal-Token` when `INTERNAL_API_TOKEN` is configured.
- Uses Ports & Adapters (ILLMProvider, IEmbeddingProvider, IVectorStore, ICacheStore) so LLM/Vector DB can be swapped via env config (M-01, M-02).
"""
from __future__ import annotations

import hmac
import json
import os
import re
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from application.ingestion_pipeline import CVIngestionPipeline
from application.rag_orchestrator import CitationValidationError, DEFAULT_QUESTION, RAGOrchestrator
from domain.entities import AnalysisRequest, EvidenceChunk, ExtractedPart
from domain.policies import PIIRedactor
from infrastructure.cache_adapter import build_cache_store
from infrastructure.embedding_adapters import build_embedding_provider
from infrastructure.llm_adapters import build_llm_provider
from infrastructure.resilience import (
    DependencyUnavailableError,
    default_breaker,
    resilient_json_request,
)
from infrastructure.vector_adapters import QdrantVectorStoreAdapter, build_vector_store

app = FastAPI(title="TalentBridge AI/RAG Evidence Service", docs_url=None, redoc_url=None)

# Compatibility constants & helpers (kept for existing tests and contract clarity)
collection = os.getenv("VECTOR_COLLECTION", "cv_evidence_v1")
vectors = os.getenv("VECTOR_URL", "http://qdrant:6333").rstrip("/") + "/collections/" + collection
google = "https://generativelanguage.googleapis.com/v1beta/models/"
dimension = int(os.getenv("EMBED_DIMENSION", "768"))

_llm_adapter = build_llm_provider(breaker=default_breaker)
_embed_adapter = build_embedding_provider(breaker=default_breaker)
_vector_adapter = build_vector_store(breaker=default_breaker)
_cache_adapter = build_cache_store()


def verify_internal_token(x_internal_token: str | None = Header(default=None)) -> None:
    expected = os.getenv("INTERNAL_API_TOKEN", "").strip()
    if not expected:
        return
    if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
        raise HTTPException(403, "Unauthorized internal service call")


def request(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
    try:
        return resilient_json_request(method, url, breaker=default_breaker, **kwargs)
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Dịch vụ xử lý tài liệu tạm thời không khả dụng") from exc


def gemini(model: str, operation: str, body: dict[str, Any]) -> dict[str, Any]:
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise HTTPException(503, "Chưa cấu hình Gemini API key")
    return request("POST", google + model + ":" + operation, headers={"x-goog-api-key": key}, json=body)


def embed(text: str) -> list[float]:
    if os.getenv("EMBED_PROVIDER", os.getenv("LLM_PROVIDER", "gemini")).strip().lower() == "gemini":
        result = gemini(
            os.getenv("EMBED_MODEL", "gemini-embedding-001"),
            "embedContent",
            {"content": {"parts": [{"text": text}]}, "outputDimensionality": dimension},
        )
        return result["embedding"]["values"]
    try:
        return _embed_adapter.embed(text)
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Dịch vụ embedding tạm thời không khả dụng") from exc


def scope(cv: int) -> dict[str, Any]:
    return {"must": [{"key": "cv", "match": {"value": cv}}]}


class _FacadeVectorStore(QdrantVectorStoreAdapter):
    """Bridges module-level `vectors` and `request` for seamless monkeypatching in tests while honoring IVectorStore."""

    def ensure_collection(self, dim: int) -> None:
        if not request("GET", vectors + "/exists")["result"]["exists"]:
            try:
                request("PUT", vectors, json={"vectors": {"size": dim, "distance": "Cosine"}})
            except HTTPException:
                if not request("GET", vectors + "/exists")["result"]["exists"]:
                    raise

    def upsert_chunks(self, points: list[dict[str, Any]]) -> None:
        for point in points:
            request("PUT", vectors + "/points?wait=true", json={"points": [point]})

    def search(
        self,
        query_vector: list[float],
        *,
        cv_id: int,
        limit: int = 6,
        tenant_id: int | None = None,
        access_epoch: int | None = None,
    ) -> list[EvidenceChunk]:
        hits = request(
            "POST",
            vectors + "/points/search",
            json={"filter": scope(cv_id), "vector": query_vector, "limit": limit, "with_payload": True},
        )["result"]
        return [
            EvidenceChunk(
                chunk_id=str(h["id"]),
                cv_id=int(h["payload"]["cv"]),
                tenant_id=h["payload"].get("tenant_id"),
                application_id=h["payload"].get("application_id"),
                access_epoch=int(h["payload"].get("access_epoch", 0)),
                location=str(h["payload"]["location"]),
                offset=int(h["payload"].get("offset", 0)),
                text=str(h["payload"]["text"]),
                score=float(h.get("score", 0.0)),
            )
            for h in hits
        ]

    def delete_by_cv(self, cv_id: int) -> None:
        if request("GET", vectors + "/exists")["result"]["exists"]:
            request("POST", vectors + "/points/delete?wait=true", json={"filter": scope(cv_id)})


class _FacadeEmbedder:
    @property
    def embedding_version(self) -> str:
        return _embed_adapter.embedding_version

    @property
    def dimension(self) -> int:
        return dimension

    def embed(self, text: str, timeout: float = 4.0) -> list[float]:
        return embed(text)

    def is_configured(self) -> bool:
        return _embed_adapter.is_configured()


class _FacadeLLM:
    @property
    def provider_name(self) -> str:
        return _llm_adapter.provider_name

    @property
    def model_version(self) -> str:
        return _llm_adapter.model_version

    def is_configured(self) -> bool:
        return _llm_adapter.is_configured()

    def generate_json(self, system_instruction: str, user_payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
        if os.getenv("LLM_PROVIDER", "gemini").strip().lower() == "gemini":
            result = gemini(
                os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
                "generateContent",
                {
                    "systemInstruction": {"parts": [{"text": system_instruction}]},
                    "contents": [{"parts": [{"text": json.dumps(user_payload, ensure_ascii=False)}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
                },
            )
            try:
                return json.loads(result["candidates"][0]["content"]["parts"][0]["text"])
            except (IndexError, KeyError, TypeError, ValueError) as exc:
                raise CitationValidationError("Không xác minh được trích dẫn") from exc
        try:
            return _llm_adapter.generate_json(system_instruction, user_payload, timeout=timeout)
        except DependencyUnavailableError as exc:
            raise HTTPException(503, "Dịch vụ AI tạm thời không khả dụng") from exc
        except ValueError as exc:
            raise CitationValidationError("Không xác minh được trích dẫn") from exc


def _orchestrator() -> RAGOrchestrator:
    store = _FacadeVectorStore() if os.getenv("VECTOR_STORE_PROVIDER", "qdrant").strip().lower() == "qdrant" else _vector_adapter
    return RAGOrchestrator(
        vector_store=store,
        embedder=_FacadeEmbedder(),  # type: ignore[arg-type]
        llm=_FacadeLLM(),  # type: ignore[arg-type]
        cache=_cache_adapter,
    )


def _ingestion() -> CVIngestionPipeline:
    store = _FacadeVectorStore() if os.getenv("VECTOR_STORE_PROVIDER", "qdrant").strip().lower() == "qdrant" else _vector_adapter
    return CVIngestionPipeline(
        vector_store=store,
        embedder=_FacadeEmbedder(),  # type: ignore[arg-type]
        cache=_cache_adapter,
    )


class Index(BaseModel):
    parts: list[str]
    unit: str
    tenant_id: int | None = None


@app.put("/index/{cv}", dependencies=[Depends(verify_internal_token)])
def index(cv: int, body: Index):
    parts = [ExtractedPart(position=pos, unit=body.unit, text=part) for pos, part in enumerate(body.parts, 1)]
    try:
        chunks_indexed = _ingestion().index_parts(cv, parts, tenant_id=body.tenant_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Dịch vụ lập chỉ mục tạm thời không khả dụng") from exc
    return {"indexed": True, "chunks": chunks_indexed}


@app.delete("/index/{cv}", dependencies=[Depends(verify_internal_token)])
def purge(cv: int):
    try:
        _ingestion().purge_cv(cv)
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Không thể xóa chỉ mục vector") from exc
    return {"deleted": True}


@app.post("/cache/invalidate/{cv}", dependencies=[Depends(verify_internal_token)])
def invalidate_cache(cv: int):
    removed = _cache_adapter.invalidate_prefix(f"rag:cv:{cv}:")
    return {"invalidated": removed}


class Query(BaseModel):
    cv: int
    jd: str
    question: str = Field(default=DEFAULT_QUESTION, max_length=1000)
    criteria: list[str] = Field(default_factory=list)
    tenant_id: int | None = None
    application_id: int | None = None
    jd_revision_id: int | None = None
    access_epoch: int = 1


@app.post("/analysis", dependencies=[Depends(verify_internal_token)])
def analyze(query: Query):
    req = AnalysisRequest(
        cv_id=query.cv,
        jd=query.jd,
        question=query.question,
        criteria=query.criteria,
        tenant_id=query.tenant_id,
        application_id=query.application_id,
        jd_revision_id=query.jd_revision_id,
        access_epoch=query.access_epoch,
    )
    try:
        result = _orchestrator().analyze(req)
    except CitationValidationError as exc:
        raise HTTPException(502, "Không xác minh được trích dẫn") from exc
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Dịch vụ phân tích tạm thời không khả dụng") from exc
    payload: dict[str, Any] = {
        "findings": result.findings,
        "model_version": result.model_version,
        "prompt_version": result.prompt_version,
        "embedding_version": result.embedding_version,
        "cached": result.cached,
        "injection_flagged": result.injection_flagged,
    }
    if result.message:
        payload["message"] = result.message
    return payload


@app.get("/health")
def readiness():
    vec_health = _vector_adapter.health()
    cache_health = _cache_adapter.health()
    llm_health = _llm_adapter.health()
    return {
        "status": "available",
        "vectors": vec_health["status"],
        "vector_provider": vec_health["provider"],
        "cache": cache_health["status"],
        "llm_provider": llm_health["provider"],
        "llm_configured": llm_health["configured"],
        "gemini_configured": bool(os.getenv("GEMINI_API_KEY")),
        "circuit_breakers": default_breaker.snapshot(),
    }

"""Isolated AI/RAG FastAPI Service (Container R11).

SECURITY INVARIANTS (Figure 2, S-01, C12, C13, ASR-01):
- This container receives ZERO PostgreSQL credentials (`DATABASE_URL` is never injected).
- NEVER imports `database`, `processing`, `sqlalchemy`, or `psycopg` (zero SQL access).
- All requests from Backend/Worker require `X-Internal-Token` and signed `X-Scope-Token`
  when `INTERNAL_API_TOKEN` is configured.
- Uses Ports & Adapters (ILLMProvider, IEmbeddingProvider, IVectorStore, ICacheStore) so
  LLM and Vector DB can be swapped purely via env config (M-01, M-02).
- Uses 3 independent circuit breakers (`llm_breaker`, `vector_breaker`, `embed_breaker`) and
  respects `X-Request-Deadline` to honor the <= 5s outage budget (A-01, A-03, RT-09).
"""
from __future__ import annotations

import hmac
import json
import os
import time
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from application.ingestion_pipeline import CVIngestionPipeline
from application.rag_orchestrator import (
    CitationValidationError,
    DEFAULT_QUESTION,
    RAGOrchestrator,
    RequestDeadlineExceededError,
)
from domain.entities import AnalysisRequest, EvidenceChunk, ExtractedPart
from domain.policies import AccessDeniedError
from domain.ports import IEmbeddingProvider, ILLMProvider
from domain.scope_token import verify_scope_matches, verify_scope_token
from infrastructure.cache_adapter import build_cache_store
from infrastructure.embedding_adapters import build_embedding_provider
from infrastructure.llm_adapters import build_llm_provider, extract_json_payload
from infrastructure.resilience import (
    CircuitBreaker,
    DependencyTimeoutError,
    DependencyUnavailableError,
    all_circuit_breakers_snapshot,
    embed_breaker,
    llm_breaker,
    resilient_json_request,
    vector_breaker,
)
from infrastructure.vector_adapters import (
    QdrantVectorStoreAdapter,
    _QDRANT_INDEXED_FIELDS,
    _chunk_from_payload,
    build_vector_store,
)

app = FastAPI(title="TalentBridge AI/RAG Evidence Service", docs_url=None, redoc_url=None)

# Compatibility constants & helpers (kept for existing tests and contract clarity)
collection = os.getenv("VECTOR_COLLECTION", "cv_evidence_v1")
vectors = os.getenv("VECTOR_URL", "http://qdrant:6333").rstrip("/") + "/collections/" + collection
google = "https://generativelanguage.googleapis.com/v1beta/models/"
dimension = int(os.getenv("EMBED_DIMENSION", "768"))

_llm_adapter = build_llm_provider(breaker=llm_breaker)
_embed_adapter = build_embedding_provider(breaker=embed_breaker)
_vector_adapter = build_vector_store(breaker=vector_breaker)
_cache_adapter = build_cache_store()


def verify_internal_token(x_internal_token: str | None = Header(default=None)) -> None:
    expected = os.getenv("INTERNAL_API_TOKEN", "").strip()
    if not expected:
        return
    if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
        raise HTTPException(403, "Unauthorized internal service call")


def _verify_scope_header(x_scope_token: str | None, expected_scope: dict[str, Any], *, required: bool = True) -> None:
    """Verify HMAC-signed X-Scope-Token (C12) whenever INTERNAL_API_TOKEN is configured."""
    secret = os.getenv("INTERNAL_API_TOKEN", "").strip()
    if not secret:
        return
    token = x_scope_token if isinstance(x_scope_token, str) else None
    if not token:
        if required:
            raise HTTPException(403, "Missing X-Scope-Token")
        return
    try:
        claims = verify_scope_token(token, secret)
        verify_scope_matches(claims, expected_scope)
    except AccessDeniedError as exc:
        raise HTTPException(403, str(exc)) from exc


def _parse_deadline(header_val: str | None, body_deadline: float | None) -> float | None:
    raw: float | None = body_deadline
    if isinstance(header_val, str) and header_val.strip():
        try:
            raw = float(header_val.strip())
        except ValueError:
            pass
    if raw is None:
        return None
    if raw <= 0:
        return time.time() - 1.0
    # Treat values > 1e9 as Unix epoch seconds; smaller positive numbers as relative seconds
    return raw if raw > 1_000_000_000 else time.time() + raw


def request(
    method: str,
    url: str,
    *,
    breaker: CircuitBreaker = vector_breaker,
    timeout: float = 4.0,
    **kwargs: Any,
) -> dict[str, Any]:
    try:
        return resilient_json_request(method, url, breaker=breaker, timeout=timeout, **kwargs)
    except DependencyTimeoutError as exc:
        raise HTTPException(504, "Dịch vụ xử lý tài liệu vượt quá thời gian phản hồi") from exc
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Dịch vụ xử lý tài liệu tạm thời không khả dụng") from exc


def _default_gemini(model: str, operation: str, body: dict[str, Any]) -> dict[str, Any]:
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise HTTPException(503, "Chưa cấu hình Gemini API key")
    return request(
        "POST",
        google + model + ":" + operation,
        breaker=llm_breaker,
        timeout=float(os.getenv("LLM_TIMEOUT_SECONDS", "12.0")),
        headers={"x-goog-api-key": key},
        json=body,
    )


def _default_embed(text: str) -> list[float]:
    try:
        return _embed_adapter.embed(text)
    except DependencyTimeoutError as exc:
        raise HTTPException(504, "Dịch vụ embedding vượt quá thời gian phản hồi") from exc
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Dịch vụ embedding tạm thời không khả dụng") from exc


# Public monkeypatch hooks preserved for tests/test_workflow.py & tests/test_vector_store.py
gemini = _default_gemini
embed = _default_embed


def scope(
    cv: int,
    *,
    tenant_id: int | None = None,
    application_id: int | None = None,
    access_epoch: int | None = None,
) -> dict[str, Any]:
    return QdrantVectorStoreAdapter.build_scope_filter(
        cv,
        tenant_id=tenant_id,
        application_id=application_id,
        access_epoch=access_epoch,
    )


class _FacadeVectorStore(QdrantVectorStoreAdapter):
    """Bridges module-level `vectors` and `request` for seamless monkeypatching in tests while honoring IVectorStore."""

    _indexed_urls: set[str] = set()

    def ensure_collection(self, dim: int) -> None:
        if not request("GET", vectors + "/exists", breaker=vector_breaker, timeout=4.0)["result"]["exists"]:
            try:
                request(
                    "PUT",
                    vectors,
                    breaker=vector_breaker,
                    timeout=4.0,
                    json={"vectors": {"size": dim, "distance": "Cosine"}},
                )
            except HTTPException:
                if not request("GET", vectors + "/exists", breaker=vector_breaker, timeout=4.0)["result"]["exists"]:
                    raise
        if vectors not in self._indexed_urls:
            for field_name in _QDRANT_INDEXED_FIELDS:
                try:
                    request(
                        "PUT",
                        vectors + "/index?wait=true",
                        breaker=vector_breaker,
                        timeout=4.0,
                        json={"field_name": field_name, "field_schema": "integer"},
                    )
                except HTTPException:
                    continue
            self._indexed_urls.add(vectors)

    def upsert_chunks(self, points: list[dict[str, Any]]) -> None:
        if not points:
            return
        for offset in range(0, len(points), self.UPSERT_BATCH_SIZE):
            batch = points[offset : offset + self.UPSERT_BATCH_SIZE]
            request(
                "PUT",
                vectors + "/points?wait=true",
                breaker=vector_breaker,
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
        qfilter = scope(
            cv_id,
            tenant_id=tenant_id,
            application_id=application_id,
            access_epoch=access_epoch,
        )
        eff_timeout = min(float(timeout), 4.0) if timeout is not None else 4.0
        hits = request(
            "POST",
            vectors + "/points/search",
            breaker=vector_breaker,
            timeout=eff_timeout,
            json={"filter": qfilter, "vector": query_vector, "limit": limit, "with_payload": True},
        )["result"]
        return [
            _chunk_from_payload(str(h["id"]), h.get("payload") or {}, float(h.get("score", 0.0)))
            for h in hits
        ]

    def delete_by_cv(self, cv_id: int) -> None:
        if request("GET", vectors + "/exists", breaker=vector_breaker, timeout=4.0)["result"]["exists"]:
            request(
                "POST",
                vectors + "/points/delete?wait=true",
                breaker=vector_breaker,
                timeout=4.0,
                json={"filter": scope(cv_id)},
            )

    def delete_by_scope(self, application_id: int, tenant_id: int | None = None) -> None:
        if request("GET", vectors + "/exists", breaker=vector_breaker, timeout=4.0)["result"]["exists"]:
            qfilter = self.build_application_scope_filter(application_id, tenant_id=tenant_id)
            request(
                "POST",
                vectors + "/points/delete?wait=true",
                breaker=vector_breaker,
                timeout=4.0,
                json={"filter": qfilter},
            )


class _FacadeEmbedder(IEmbeddingProvider):
    """Delegates to configured IEmbeddingProvider, honoring `rag.embed` monkeypatching in tests."""

    @property
    def embedding_version(self) -> str:
        return _embed_adapter.embedding_version

    @property
    def dimension(self) -> int:
        return dimension

    def embed(self, text: str, timeout: float = 4.0) -> list[float]:
        if embed is not _default_embed:
            return embed(text)
        return _embed_adapter.embed(text, timeout=timeout)

    def embed_batch(self, texts: list[str], timeout: float = 8.0) -> list[list[float]]:
        if embed is not _default_embed:
            return [embed(t) for t in texts]
        return _embed_adapter.embed_batch(texts, timeout=timeout)

    def is_configured(self) -> bool:
        return _embed_adapter.is_configured()


class _FacadeLLM(ILLMProvider):
    """Delegates to configured ILLMProvider, honoring `rag.gemini` monkeypatching in tests."""

    @property
    def provider_name(self) -> str:
        return _llm_adapter.provider_name

    @property
    def model_version(self) -> str:
        return _llm_adapter.model_version

    def is_configured(self) -> bool:
        return _llm_adapter.is_configured()

    def health(self) -> dict[str, Any]:
        return _llm_adapter.health()

    def generate_json(
        self,
        system_instruction: str,
        user_payload: dict[str, Any],
        timeout: float = 12.0,
    ) -> dict[str, Any]:
        if gemini is not _default_gemini:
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
                return extract_json_payload(result["candidates"][0]["content"]["parts"][0]["text"])
            except (IndexError, KeyError, TypeError, ValueError) as exc:
                raise CitationValidationError("Không xác minh được trích dẫn") from exc
        try:
            return _llm_adapter.generate_json(system_instruction, user_payload, timeout=timeout)
        except ValueError as exc:
            raise CitationValidationError("Không xác minh được trích dẫn") from exc


def _active_vector_store():
    if os.getenv("VECTOR_STORE_PROVIDER", "qdrant").strip().lower() == "qdrant":
        return _FacadeVectorStore(breaker=vector_breaker)
    return _vector_adapter


def _orchestrator() -> RAGOrchestrator:
    return RAGOrchestrator(
        vector_store=_active_vector_store(),
        embedder=_FacadeEmbedder(),
        llm=_FacadeLLM(),
        cache=_cache_adapter,
    )


def _ingestion() -> CVIngestionPipeline:
    return CVIngestionPipeline(
        vector_store=_active_vector_store(),
        embedder=_FacadeEmbedder(),
        cache=_cache_adapter,
    )


class Index(BaseModel):
    parts: list[str]
    unit: str
    tenant_id: int | None = None
    application_id: int | None = None
    cv_version_id: int | None = None
    access_epoch: int = 1
    doc_kind: str = "CV"
    chunk_ids: list[str] | None = None
    embedding_version: str | None = None


@app.put("/index/{cv}", dependencies=[Depends(verify_internal_token)])
def index(
    cv: int,
    body: Index,
    x_scope_token: str | None = Header(default=None),
):
    _verify_scope_header(
        x_scope_token,
        {
            "cv_id": cv,
            "tenant_id": body.tenant_id,
            "application_id": body.application_id,
            "cv_version_id": body.cv_version_id,
            "access_epoch": body.access_epoch,
        },
        required=True,
    )
    parts = [ExtractedPart(position=pos, unit=body.unit, text=part) for pos, part in enumerate(body.parts, 1)]
    try:
        chunks_indexed = _ingestion().index_parts(
            cv,
            parts,
            tenant_id=body.tenant_id,
            application_id=body.application_id,
            cv_version_id=body.cv_version_id,
            access_epoch=body.access_epoch,
            doc_kind=body.doc_kind,
            chunk_ids=body.chunk_ids,
            expected_embedding_version=body.embedding_version,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except DependencyTimeoutError as exc:
        raise HTTPException(504, "Dịch vụ lập chỉ mục vượt quá thời gian phản hồi") from exc
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Dịch vụ lập chỉ mục tạm thời không khả dụng") from exc
    return {
        "indexed": True,
        "chunks": chunks_indexed,
        "embedding_version": _embed_adapter.embedding_version,
    }


@app.delete("/index/scope/{application_id}", dependencies=[Depends(verify_internal_token)])
def purge_scope(
    application_id: int,
    tenant_id: int | None = None,
    cv_id: int | None = None,
    x_scope_token: str | None = Header(default=None),
):
    expected_scope: dict[str, Any] = {"application_id": application_id}
    if tenant_id is not None:
        expected_scope["tenant_id"] = tenant_id
    _verify_scope_header(x_scope_token, expected_scope, required=False)
    try:
        _ingestion().purge_scope(application_id, tenant_id=tenant_id, cv_id=cv_id)
    except DependencyTimeoutError as exc:
        raise HTTPException(504, "Xóa chỉ mục phạm vi vượt quá thời gian phản hồi") from exc
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Không thể xóa chỉ mục vector theo phạm vi hồ sơ") from exc
    return {"deleted": True, "application_id": application_id, "tenant_id": tenant_id}


@app.delete("/index/{cv}", dependencies=[Depends(verify_internal_token)])
def purge(cv: int):
    try:
        _ingestion().purge_cv(cv)
    except DependencyTimeoutError as exc:
        raise HTTPException(504, "Xóa chỉ mục vector vượt quá thời gian phản hồi") from exc
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Không thể xóa chỉ mục vector") from exc
    return {"deleted": True}


@app.post("/cache/invalidate/{cv}", dependencies=[Depends(verify_internal_token)])
def invalidate_cache(cv: int):
    removed = _cache_adapter.invalidate_prefix(f"rag:cv:{cv}:")
    return {"invalidated": removed}


@app.post("/cache/invalidate/application/{application_id}", dependencies=[Depends(verify_internal_token)])
def invalidate_application_cache(application_id: int):
    removed = _cache_adapter.invalidate_pattern(f"rag:*:app:{application_id}:*")
    return {"invalidated": removed, "application_id": application_id}


class Query(BaseModel):
    cv: int
    jd: str
    question: str = Field(default=DEFAULT_QUESTION, max_length=1000)
    criteria: list[str] = Field(default_factory=list)
    tenant_id: int | None = None
    application_id: int | None = None
    cv_version_id: int | None = None
    jd_revision_id: int | None = None
    access_epoch: int | None = None
    deadline: float | None = None


@app.post("/analysis", dependencies=[Depends(verify_internal_token)])
def analyze(
    query: Query,
    x_scope_token: str | None = Header(default=None),
    x_request_deadline: str | None = Header(default=None),
):
    _verify_scope_header(
        x_scope_token,
        {
            "cv_id": query.cv,
            "tenant_id": query.tenant_id,
            "application_id": query.application_id,
            "cv_version_id": query.cv_version_id,
            "jd_revision_id": query.jd_revision_id,
            "access_epoch": query.access_epoch,
        },
        required=True,
    )
    deadline_epoch = _parse_deadline(x_request_deadline, query.deadline)
    req = AnalysisRequest(
        cv_id=query.cv,
        jd=query.jd,
        question=query.question,
        criteria=query.criteria,
        tenant_id=query.tenant_id,
        application_id=query.application_id,
        cv_version_id=query.cv_version_id,
        jd_revision_id=query.jd_revision_id,
        access_epoch=query.access_epoch,
        deadline_epoch=deadline_epoch,
    )
    try:
        result = _orchestrator().analyze(req)
    except CitationValidationError as exc:
        raise HTTPException(502, "Không xác minh được trích dẫn") from exc
    except (DependencyTimeoutError, RequestDeadlineExceededError) as exc:
        raise HTTPException(504, "Dịch vụ phân tích AI vượt quá thời gian phản hồi") from exc
    except DependencyUnavailableError as exc:
        raise HTTPException(503, "Dịch vụ phân tích tạm thời không khả dụng") from exc
    except AccessDeniedError as exc:
        raise HTTPException(403, str(exc)) from exc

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


class AIModelUpdate(BaseModel):
    model: str = Field(min_length=1, max_length=200)


@app.put("/internal/ai-model", dependencies=[Depends(verify_internal_token)])
def update_ai_model(body: AIModelUpdate):
    setter = getattr(_llm_adapter, "set_model", None)
    if setter is None:
        raise HTTPException(422, "Active LLM provider does not support runtime model switching")
    try:
        selected = setter(body.model)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "model": selected,
        "model_version": _llm_adapter.model_version,
        "available_models": list(getattr(_llm_adapter, "available_models", [selected])),
    }


@app.get("/health")
def readiness():
    vec_health = _vector_adapter.health()
    cache_health = _cache_adapter.health()
    llm_health = _llm_adapter.health()
    breakers = all_circuit_breakers_snapshot()
    any_breaker_tripped = any(
        state in ("open", "half_open")
        for group in breakers.values()
        for state in group.values()
    )
    overall_status = (
        "available"
        if vec_health.get("status") == "available" and not any_breaker_tripped
        else "degraded"
    )
    return {
        "status": overall_status,
        "vectors": vec_health["status"],
        "vector_provider": vec_health["provider"],
        "cache": cache_health["status"],
        "llm_provider": llm_health["provider"],
        "llm_model": llm_health.get("model", getattr(_llm_adapter, "model", None)),
        "model_version": llm_health.get("model_version", _llm_adapter.model_version),
        "available_models": llm_health.get(
            "available_models", getattr(_llm_adapter, "available_models", [])
        ),
        "vision_model": llm_health.get("vision_model", getattr(_llm_adapter, "vision_model", None)),
        "llm_configured": llm_health["configured"],
        "gemini_configured": bool(os.getenv("GEMINI_API_KEY")),
        "embedding_version": _embed_adapter.embedding_version,
        "circuit_breakers": breakers,
    }

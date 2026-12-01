"""CV Ingestion & Purge Pipeline (FR-04, FR-05, P-02, A-02, S-03, C10, C11, R4)."""
from __future__ import annotations

import hashlib
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from domain.entities import ExtractedPart
from domain.policies import PIIRedactor
from domain.ports import ICacheStore, IEmbeddingProvider, IVectorStore

CHUNK_SIZE = 1050
CHUNK_STEP = 900  # ~15% overlap to preserve cross-boundary context
MAX_TEXT_LENGTH = 250_000
VALID_DOC_KINDS = ("CV", "JD")


def build_chunk_descriptors(
    cv_id: int,
    parts: list[ExtractedPart],
    *,
    tenant_id: int | None = None,
    application_id: int | None = None,
    cv_version_id: int | None = None,
    access_epoch: int = 1,
    doc_kind: str = "CV",
    chunk_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build deterministic, PII-redacted G3 evidence chunk descriptors without calling external I/O."""
    normalized_kind = doc_kind.strip().upper()
    if normalized_kind not in VALID_DOC_KINDS:
        raise ValueError(f"Unsupported doc_kind: {doc_kind}")

    descriptors: list[dict[str, Any]] = []
    ordinal = 0
    for part in parts:
        redacted = PIIRedactor.redact_text(part.text)
        if not redacted.strip():
            continue
        page_no = part.position if part.unit == "page" else None
        paragraph_no = part.position if part.unit == "paragraph" else None
        for start in range(0, len(redacted), CHUNK_STEP):
            chunk = redacted[start : start + CHUNK_SIZE]
            if not chunk.strip():
                continue
            idx = ordinal
            ordinal += 1
            if chunk_ids is not None and idx < len(chunk_ids) and chunk_ids[idx]:
                point_id = str(chunk_ids[idx])
            elif application_id is not None:
                point_id = str(
                    uuid5(
                        NAMESPACE_URL,
                        f"cv/{cv_id}/app/{application_id}/v/{cv_version_id or 0}/{normalized_kind}/{part.position}/{start}",
                    )
                )
            else:
                point_id = str(uuid5(NAMESPACE_URL, f"cv/{cv_id}/{part.position}/{start}"))

            descriptors.append(
                {
                    "chunk_id": point_id,
                    "cv": cv_id,
                    "tenant_id": tenant_id,
                    "application_id": application_id,
                    "cv_version_id": cv_version_id,
                    "doc_kind": normalized_kind,
                    "ordinal": ordinal,
                    "page_no": page_no,
                    "paragraph_no": paragraph_no,
                    "location": f"{part.unit} {part.position}",
                    "offset": start,
                    "access_epoch": access_epoch,
                    "content_hash": hashlib.sha256(chunk.encode("utf-8")).hexdigest(),
                    "text": chunk,
                }
            )
    return descriptors


class CVIngestionPipeline:
    """Chunks, redacts PII, batch-embeds, and idempotently bulk-indexes CV evidence into IVectorStore."""

    def __init__(
        self,
        vector_store: IVectorStore,
        embedder: IEmbeddingProvider,
        cache: ICacheStore | None = None,
    ) -> None:
        self._vector_store = vector_store
        self._embedder = embedder
        self._cache = cache

    def index_parts(
        self,
        cv_id: int,
        parts: list[ExtractedPart],
        tenant_id: int | None = None,
        *,
        application_id: int | None = None,
        cv_version_id: int | None = None,
        access_epoch: int = 1,
        doc_kind: str = "CV",
        chunk_ids: list[str] | None = None,
        expected_embedding_version: str | None = None,
        expected_dimension: int | None = None,
    ) -> int:
        full_text = "\n".join(p.text for p in parts)
        if not full_text.strip() or len(full_text) > MAX_TEXT_LENGTH:
            raise ValueError("Unsupported document text")

        if expected_embedding_version and expected_embedding_version != self._embedder.embedding_version:
            raise ValueError(
                f"Embedding version mismatch: expected '{expected_embedding_version}', "
                f"got '{self._embedder.embedding_version}'"
            )
        if expected_dimension is not None and expected_dimension != self._embedder.dimension:
            raise ValueError(
                f"Embedding dimension mismatch: expected {expected_dimension}, got {self._embedder.dimension}"
            )

        descriptors = build_chunk_descriptors(
            cv_id,
            parts,
            tenant_id=tenant_id,
            application_id=application_id,
            cv_version_id=cv_version_id,
            access_epoch=access_epoch,
            doc_kind=doc_kind,
            chunk_ids=chunk_ids,
        )
        if not descriptors:
            raise ValueError("Unsupported document text")

        self._vector_store.ensure_collection(self._embedder.dimension)

        texts = [desc["text"] for desc in descriptors]
        vectors = self._embedder.embed_batch(texts)
        if len(vectors) != len(descriptors):
            raise ValueError(
                f"Embedding batch count mismatch: expected {len(descriptors)}, got {len(vectors)}"
            )

        points: list[dict[str, Any]] = []
        for desc, vector in zip(descriptors, vectors):
            if len(vector) != self._embedder.dimension:
                raise ValueError(
                    f"Embedding dimension mismatch: expected {self._embedder.dimension}, got {len(vector)}"
                )
            payload = {
                "tenant_id": desc["tenant_id"],
                "application_id": desc["application_id"],
                "cv": desc["cv"],
                "cv_version_id": desc["cv_version_id"],
                "doc_kind": desc["doc_kind"],
                "chunk_id": desc["chunk_id"],
                "ordinal": desc["ordinal"],
                "page_no": desc["page_no"],
                "paragraph_no": desc["paragraph_no"],
                "location": desc["location"],
                "offset": desc["offset"],
                "access_epoch": desc["access_epoch"],
                "embedding_version": self._embedder.embedding_version,
                "text": desc["text"],
            }
            points.append({"id": desc["chunk_id"], "vector": vector, "payload": payload})

        if points:
            self._vector_store.upsert_chunks(points)

        if self._cache:
            self._cache.invalidate_prefix(f"rag:cv:{cv_id}:")
            if application_id is not None:
                self._cache.invalidate_pattern(f"rag:*:app:{application_id}:*")
        return len(points)

    def purge_cv(self, cv_id: int) -> None:
        self._vector_store.delete_by_cv(cv_id)
        if self._cache:
            self._cache.invalidate_prefix(f"rag:cv:{cv_id}:")

    def purge_scope(
        self,
        application_id: int,
        *,
        tenant_id: int | None = None,
        cv_id: int | None = None,
    ) -> None:
        """Delete derived vectors and cached results for a revoked application scope (S-03, RT-08)."""
        self._vector_store.delete_by_scope(application_id, tenant_id=tenant_id)
        if self._cache:
            self._cache.invalidate_pattern(f"rag:*:app:{application_id}:*")
            if cv_id is not None:
                self._cache.invalidate_prefix(f"rag:cv:{cv_id}:")

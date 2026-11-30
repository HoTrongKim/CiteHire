"""CV Ingestion & Purge Pipeline (FR-04, FR-05, P-02, A-02, S-03, R4)."""
from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from domain.entities import ExtractedPart
from domain.policies import PIIRedactor
from domain.ports import ICacheStore, IEmbeddingProvider, IVectorStore

CHUNK_SIZE = 1050
CHUNK_STEP = 900  # ~15% overlap to preserve cross-boundary context
MAX_TEXT_LENGTH = 250_000


class CVIngestionPipeline:
    """Chunks, redacts PII, embeds, and idempotently indexes CV evidence into IVectorStore."""

    def __init__(
        self,
        vector_store: IVectorStore,
        embedder: IEmbeddingProvider,
        cache: ICacheStore | None = None,
    ) -> None:
        self._vector_store = vector_store
        self._embedder = embedder
        self._cache = cache

    def index_parts(self, cv_id: int, parts: list[ExtractedPart], tenant_id: int | None = None) -> int:
        full_text = "\n".join(p.text for p in parts)
        if not full_text.strip() or len(full_text) > MAX_TEXT_LENGTH:
            raise ValueError("Unsupported document text")

        self._vector_store.ensure_collection(self._embedder.dimension)
        points: list[dict] = []
        for part in parts:
            redacted = PIIRedactor.redact_text(part.text)
            if not redacted.strip():
                continue
            for start in range(0, len(redacted), CHUNK_STEP):
                chunk = redacted[start : start + CHUNK_SIZE]
                if not chunk.strip():
                    continue
                point_id = str(uuid5(NAMESPACE_URL, f"cv/{cv_id}/{part.position}/{start}"))
                vector = self._embedder.embed(chunk)
                points.append(
                    {
                        "id": point_id,
                        "vector": vector,
                        "payload": {
                            "cv": cv_id,
                            "tenant_id": tenant_id,
                            "location": f"{part.unit} {part.position}",
                            "offset": start,
                            "text": chunk,
                            "embedding_version": self._embedder.embedding_version,
                        },
                    }
                )
        if points:
            self._vector_store.upsert_chunks(points)
        if self._cache:
            self._cache.invalidate_prefix(f"rag:cv:{cv_id}:")
        return len(points)

    def purge_cv(self, cv_id: int) -> None:
        self._vector_store.delete_by_cv(cv_id)
        if self._cache:
            self._cache.invalidate_prefix(f"rag:cv:{cv_id}:")

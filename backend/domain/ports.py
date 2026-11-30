"""Domain Ports (ABC interfaces) enforcing Dependency Inversion (ADD Iterations 1–3, M-01, M-02, M-03)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from domain.entities import EvidenceChunk, ExtractedPart


class ILLMProvider(ABC):
    """Port for swappable LLM inference providers (M-01: Gemini / OpenAI / Ollama)."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        ...

    @property
    @abstractmethod
    def model_version(self) -> str:
        ...

    @abstractmethod
    def generate_json(self, system_instruction: str, user_payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
        ...

    @abstractmethod
    def is_configured(self) -> bool:
        ...

    @abstractmethod
    def health(self) -> dict[str, Any]:
        ...


class IEmbeddingProvider(ABC):
    """Port for dense vector embedding generation (aligned with vector index dimension)."""

    @property
    @abstractmethod
    def embedding_version(self) -> str:
        ...

    @property
    @abstractmethod
    def dimension(self) -> int:
        ...

    @abstractmethod
    def embed(self, text: str, timeout: float = 4.0) -> list[float]:
        ...

    @abstractmethod
    def is_configured(self) -> bool:
        ...


class IVectorStore(ABC):
    """Port for swappable Vector DB implementations (M-02: Qdrant / Chroma / In-Memory)."""

    @abstractmethod
    def ensure_collection(self, dimension: int) -> None:
        ...

    @abstractmethod
    def upsert_chunks(self, points: list[dict[str, Any]]) -> None:
        ...

    @abstractmethod
    def search(
        self,
        query_vector: list[float],
        *,
        cv_id: int,
        limit: int = 6,
        tenant_id: int | None = None,
        access_epoch: int | None = None,
    ) -> list[EvidenceChunk]:
        ...

    @abstractmethod
    def delete_by_cv(self, cv_id: int) -> None:
        ...

    @abstractmethod
    def health(self) -> dict[str, Any]:
        ...


class IDocumentExtractor(ABC):
    """Strategy / Plugin Port for CV document readers (M-03: PDF, DOCX, future OCR plugin)."""

    @abstractmethod
    def supports(self, suffix: str) -> bool:
        ...

    @abstractmethod
    def extract(self, path: Path) -> list[ExtractedPart]:
        ...


class ICacheStore(ABC):
    """Port for tenant-, version-, and epoch-scoped result cache (P-03, S-03)."""

    @abstractmethod
    def get(self, key: str) -> dict[str, Any] | None:
        ...

    @abstractmethod
    def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
        ...

    @abstractmethod
    def invalidate_prefix(self, prefix: str) -> int:
        ...

    @abstractmethod
    def health(self) -> dict[str, Any]:
        ...


class IFileStorage(ABC):
    """Port for private original CV storage (FR-04, S-03)."""

    @abstractmethod
    def validate_and_store(self, filename: str, content: bytes) -> tuple[str, str, str, int]:
        """Validate file safety, store privately, return (stored_path, sha256, mime_type, size_bytes)."""
        ...

    @abstractmethod
    def delete(self, stored_path: str) -> None:
        ...

    @abstractmethod
    def exists(self, stored_path: str) -> bool:
        ...

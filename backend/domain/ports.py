"""Domain Ports (ABC interfaces) enforcing Dependency Inversion (ADD Iterations 1–3, M-01, M-02, M-03).

INVARIANT (C-02): Pure Python stdlib only — zero third-party or infrastructure SDK imports.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from domain.entities import EvidenceChunk, ExtractedPart


@dataclass(frozen=True)
class GoogleUserInfo:
    """Verified identity profile returned by Google OAuth 2.0 / OIDC userinfo."""

    sub: str
    email: str
    email_verified: bool
    name: str
    avatar_url: str | None = None


class IGoogleOAuthClient(ABC):
    """Port for Google OAuth 2.0 / OIDC authorization and userinfo exchange."""

    @abstractmethod
    def is_configured(self) -> bool:
        ...

    @property
    @abstractmethod
    def client_id(self) -> str | None:
        ...

    @abstractmethod
    def build_authorize_url(self, state: str, redirect_uri: str | None = None) -> str:
        ...

    @abstractmethod
    def exchange_code_for_userinfo(self, code: str, redirect_uri: str | None = None) -> GoogleUserInfo:
        ...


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
    def generate_json(self, system_instruction: str, user_payload: dict[str, Any], timeout: float = 12.0) -> dict[str, Any]:
        ...

    @abstractmethod
    def is_configured(self) -> bool:
        ...

    @abstractmethod
    def health(self) -> dict[str, Any]:
        ...


class IEmbeddingProvider(ABC):
    """Port for dense vector embedding generation (aligned with vector index dimension, C10)."""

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

    def embed_batch(self, texts: list[str], timeout: float = 8.0) -> list[list[float]]:
        """Embed a batch of texts in order (C10, P-02). Adapters override with native batch APIs."""
        return [self.embed(text, timeout=timeout) for text in texts]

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
        application_id: int | None = None,
        access_epoch: int | None = None,
        timeout: float | None = None,
    ) -> list[EvidenceChunk]:
        ...

    @abstractmethod
    def delete_by_cv(self, cv_id: int) -> None:
        ...

    @abstractmethod
    def delete_by_scope(self, application_id: int, tenant_id: int | None = None) -> None:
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
    """Port for tenant-, version-, and epoch-scoped result cache (P-03, S-03, C16)."""

    @abstractmethod
    def get(self, key: str) -> dict[str, Any] | None:
        ...

    @abstractmethod
    def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
        ...

    @abstractmethod
    def invalidate_prefix(self, prefix: str) -> int:
        ...

    def invalidate_pattern(self, pattern: str) -> int:
        """Invalidate keys matching a glob pattern (e.g. `rag:*:app:42:*`)."""
        return self.invalidate_prefix(pattern.rstrip("*"))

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

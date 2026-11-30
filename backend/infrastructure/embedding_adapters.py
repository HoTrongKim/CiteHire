"""Embedding Provider Adapters implementing IEmbeddingProvider."""
from __future__ import annotations

import hashlib
import math
import os
import re
import unicodedata

from domain.ports import IEmbeddingProvider
from infrastructure.resilience import (
    CircuitBreaker,
    DependencyUnavailableError,
    default_breaker,
    resilient_json_request,
)

_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ_+#.-]{2,}", re.UNICODE)


def _strip_accents(value: str) -> str:
    nfkd = unicodedata.normalize("NFKD", value.replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


class LocalEmbeddingAdapter(IEmbeddingProvider):
    """Deterministic multilingual dense feature-hashing embedder (768-dim, L2-normalized).

    Works offline in <1ms for Vietnamese & English CVs when the LLM gateway does not expose /embeddings.
    """

    def __init__(self, dim: int = 768) -> None:
        self._dim = dim

    @property
    def embedding_version(self) -> str:
        return f"local:multilingual-ngram-v1:{self._dim}"

    @property
    def dimension(self) -> int:
        return self._dim

    def is_configured(self) -> bool:
        return True

    def _add_feature(self, vec: list[float], feature: str, weight: float) -> None:
        digest = hashlib.sha256(feature.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "little") % self._dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight

    def embed(self, text: str, timeout: float = 4.0) -> list[float]:
        vec = [0.0] * self._dim
        tokens = [t.lower() for t in _TOKEN_RE.findall(text or "")]
        if not tokens:
            vec[0] = 1.0
            return vec
        folded = [_strip_accents(t) for t in tokens]
        for tok, fold in zip(tokens, folded):
            self._add_feature(vec, f"w:{tok}", 2.0)
            if fold != tok:
                self._add_feature(vec, f"f:{fold}", 1.5)
            if len(fold) >= 4:
                for i in range(len(fold) - 2):
                    self._add_feature(vec, f"c:{fold[i:i+3]}", 0.5)
        for a, b in zip(folded, folded[1:]):
            self._add_feature(vec, f"bg:{a}_{b}", 1.25)
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


class GeminiEmbeddingAdapter(IEmbeddingProvider):
    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models/"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        dim: int = 768,
        breaker: CircuitBreaker = default_breaker,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")
        self._model = model or os.getenv("EMBED_MODEL", "gemini-embedding-001")
        self._dim = dim
        self._breaker = breaker

    @property
    def embedding_version(self) -> str:
        return f"gemini:{self._model}:{self._dim}"

    @property
    def dimension(self) -> int:
        return self._dim

    def is_configured(self) -> bool:
        return bool(self._api_key or os.getenv("GEMINI_API_KEY"))

    def embed(self, text: str, timeout: float = 4.0) -> list[float]:
        key = self._api_key or os.getenv("GEMINI_API_KEY", "")
        if not key:
            raise DependencyUnavailableError("Gemini API key not configured")
        raw = resilient_json_request(
            "POST",
            f"{self.BASE_URL}{self._model}:embedContent",
            breaker=self._breaker,
            timeout=timeout,
            headers={"x-goog-api-key": key},
            json={"content": {"parts": [{"text": text}]}, "outputDimensionality": self._dim},
        )
        return raw["embedding"]["values"]


class OpenAIEmbeddingAdapter(IEmbeddingProvider):
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        dim: int = 768,
        breaker: CircuitBreaker = default_breaker,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        self._model = model or os.getenv("OPENAI_EMBED_MODEL", "text-embedding-3-small")
        self._base_url = (base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self._dim = dim
        self._breaker = breaker

    @property
    def embedding_version(self) -> str:
        return f"openai:{self._model}:{self._dim}"

    @property
    def dimension(self) -> int:
        return self._dim

    def is_configured(self) -> bool:
        return bool(self._api_key or os.getenv("OPENAI_API_KEY"))

    def embed(self, text: str, timeout: float = 4.0) -> list[float]:
        key = self._api_key or os.getenv("OPENAI_API_KEY", "")
        if not key:
            raise DependencyUnavailableError("OpenAI API key not configured")
        raw = resilient_json_request(
            "POST",
            f"{self._base_url}/embeddings",
            breaker=self._breaker,
            timeout=timeout,
            headers={"Authorization": f"Bearer {key}"},
            json={"model": self._model, "input": text, "dimensions": self._dim},
        )
        return raw["data"][0]["embedding"]


class OllamaEmbeddingAdapter(IEmbeddingProvider):
    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        dim: int = 768,
        breaker: CircuitBreaker = default_breaker,
    ) -> None:
        self._base_url = (base_url or os.getenv("OLLAMA_URL", "http://ollama:11434")).rstrip("/")
        self._model = model or os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")
        self._dim = dim
        self._breaker = breaker

    @property
    def embedding_version(self) -> str:
        return f"ollama:{self._model}:{self._dim}"

    @property
    def dimension(self) -> int:
        return self._dim

    def is_configured(self) -> bool:
        return bool(self._base_url and self._model)

    def embed(self, text: str, timeout: float = 6.0) -> list[float]:
        raw = resilient_json_request(
            "POST",
            f"{self._base_url}/api/embeddings",
            breaker=self._breaker,
            timeout=timeout,
            json={"model": self._model, "prompt": text},
        )
        return raw["embedding"]


def build_embedding_provider(breaker: CircuitBreaker = default_breaker) -> IEmbeddingProvider:
    selected = os.getenv("EMBED_PROVIDER", os.getenv("LLM_PROVIDER", "local")).strip().lower()
    dim = int(os.getenv("EMBED_DIMENSION", "768"))
    if selected == "local":
        return LocalEmbeddingAdapter(dim=dim)
    if selected == "openai":
        return OpenAIEmbeddingAdapter(dim=dim, breaker=breaker)
    if selected == "ollama":
        return OllamaEmbeddingAdapter(dim=dim, breaker=breaker)
    return GeminiEmbeddingAdapter(dim=dim, breaker=breaker)

"""LLM Provider Adapters implementing ILLMProvider (M-01: Gemini / OpenAI-compatible / Ollama)."""
from __future__ import annotations

import json
import os
import re
from typing import Any

from domain.ports import ILLMProvider
from infrastructure.resilience import (
    CircuitBreaker,
    DependencyUnavailableError,
    llm_breaker,
    resilient_json_request,
)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.DOTALL)


def default_llm_timeout() -> float:
    try:
        return max(0.5, float(os.getenv("LLM_TIMEOUT_SECONDS", "12.0")))
    except ValueError:
        return 12.0


def extract_json_payload(raw_text: str) -> dict[str, Any]:
    """Parse JSON cleanly even when an OpenAI-compatible/Mistral model wraps it in markdown fences."""
    cleaned = _CODE_FENCE_RE.sub("", (raw_text or "").strip()).strip()
    try:
        return json.loads(cleaned)
    except ValueError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise


class GeminiLLMAdapter(ILLMProvider):
    """Google Gemini REST adapter."""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models/"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        breaker: CircuitBreaker = llm_breaker,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")
        self._model = model or os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        self._breaker = breaker

    @property
    def provider_name(self) -> str:
        return "gemini"

    @property
    def model_version(self) -> str:
        return f"gemini:{self._model}"

    def is_configured(self) -> bool:
        return bool(self._api_key or os.getenv("GEMINI_API_KEY"))

    def _key(self) -> str:
        return self._api_key or os.getenv("GEMINI_API_KEY", "")

    def generate_json(
        self,
        system_instruction: str,
        user_payload: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        key = self._key()
        if not key:
            raise DependencyUnavailableError("LLM API key not configured")
        eff_timeout = default_llm_timeout() if timeout is None else float(timeout)
        body = {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": [{"parts": [{"text": json.dumps(user_payload, ensure_ascii=False)}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
        }
        raw = resilient_json_request(
            "POST",
            f"{self.BASE_URL}{self._model}:generateContent",
            breaker=self._breaker,
            timeout=eff_timeout,
            headers={"x-goog-api-key": key},
            json=body,
        )
        try:
            text = raw["candidates"][0]["content"]["parts"][0]["text"]
            return extract_json_payload(text)
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid structured JSON response from Gemini") from exc

    def health(self) -> dict[str, Any]:
        return {"provider": self.provider_name, "model": self._model, "configured": self.is_configured()}


class OpenAILLMAdapter(ILLMProvider):
    """OpenAI-compatible Chat Completions adapter (OpenAI, xKiro/Mistral, Azure, vLLM, etc.)."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        breaker: CircuitBreaker = llm_breaker,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        self._model = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self._base_url = (base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self._breaker = breaker

    @property
    def provider_name(self) -> str:
        return "openai"

    @property
    def model_version(self) -> str:
        return f"openai:{self._model}"

    def is_configured(self) -> bool:
        return bool(self._api_key or os.getenv("OPENAI_API_KEY"))

    def generate_json(
        self,
        system_instruction: str,
        user_payload: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        key = self._api_key or os.getenv("OPENAI_API_KEY", "")
        if not key:
            raise DependencyUnavailableError("OpenAI API key not configured")
        eff_timeout = default_llm_timeout() if timeout is None else float(timeout)
        body = {
            "model": self._model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
        }
        raw = resilient_json_request(
            "POST",
            f"{self._base_url}/chat/completions",
            breaker=self._breaker,
            timeout=eff_timeout,
            headers={"Authorization": f"Bearer {key}", "User-Agent": "TalentBridge/1.0"},
            json=body,
        )
        try:
            text = raw["choices"][0]["message"]["content"]
            return extract_json_payload(text)
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid structured JSON response from OpenAI-compatible API") from exc

    def health(self) -> dict[str, Any]:
        return {"provider": self.provider_name, "model": self._model, "configured": self.is_configured()}


class OllamaLLMAdapter(ILLMProvider):
    """Local Ollama inference adapter (M-01 switchable via LLM_PROVIDER=ollama, no UI/Domain edits)."""

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        breaker: CircuitBreaker = llm_breaker,
    ) -> None:
        self._base_url = (base_url or os.getenv("OLLAMA_URL", "http://ollama:11434")).rstrip("/")
        self._model = model or os.getenv("OLLAMA_MODEL", "llama3.1:8b")
        self._breaker = breaker

    @property
    def provider_name(self) -> str:
        return "ollama"

    @property
    def model_version(self) -> str:
        return f"ollama:{self._model}"

    def is_configured(self) -> bool:
        return bool(self._base_url and self._model)

    def generate_json(
        self,
        system_instruction: str,
        user_payload: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        eff_timeout = default_llm_timeout() if timeout is None else float(timeout)
        body = {
            "model": self._model,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
        }
        raw = resilient_json_request(
            "POST",
            f"{self._base_url}/api/chat",
            breaker=self._breaker,
            timeout=eff_timeout,
            json=body,
        )
        try:
            text = raw["message"]["content"]
            return extract_json_payload(text)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid structured JSON response from Ollama") from exc

    def health(self) -> dict[str, Any]:
        return {"provider": self.provider_name, "model": self._model, "configured": self.is_configured()}


def build_llm_provider(breaker: CircuitBreaker = llm_breaker) -> ILLMProvider:
    """Composition root factory: switch LLM provider purely by config (M-01)."""
    selected = os.getenv("LLM_PROVIDER", "gemini").strip().lower()
    if selected == "openai":
        return OpenAILLMAdapter(breaker=breaker)
    if selected == "ollama":
        return OllamaLLMAdapter(breaker=breaker)
    return GeminiLLMAdapter(breaker=breaker)

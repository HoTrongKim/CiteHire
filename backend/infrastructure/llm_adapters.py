"""LLM Provider Adapters implementing ILLMProvider (M-01: Gemini / OpenAI-compatible / Ollama)."""
from __future__ import annotations

from collections.abc import Sequence
import json
import os
import re
from threading import Lock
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


def _parse_model_list(raw: Sequence[str] | str | None) -> list[str]:
    """Parse a comma-separated string or sequence of model IDs, preserving order and uniqueness."""
    if raw is None:
        return []
    items = raw.split(",") if isinstance(raw, str) else raw
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = str(item).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


class _ModelSwitchMixin:
    """Thread-safe active model state, allowlist validation, and health metadata."""

    def _init_model_state(
        self,
        active_model: str,
        *,
        allowlist: Sequence[str] | str | None = None,
        vision_model: str | None = None,
    ) -> None:
        self._model_lock = Lock()
        self._model = active_model
        self._allowlist = _parse_model_list(allowlist)
        cleaned_vision = vision_model.strip() if isinstance(vision_model, str) else ""
        self._vision_model: str | None = cleaned_vision or None

    @property
    def model(self) -> str:
        with self._model_lock:
            return self._model

    @property
    def model_version(self) -> str:
        return f"{self.provider_name}:{self.model}"

    def _available_models_locked(self) -> list[str]:
        if not self._allowlist:
            return [self._model]
        models = list(self._allowlist)
        if self._model not in models:
            models.insert(0, self._model)
        return models

    @property
    def available_models(self) -> list[str]:
        with self._model_lock:
            return self._available_models_locked()

    @property
    def vision_model(self) -> str | None:
        with self._model_lock:
            return self._vision_model

    def set_model(self, model: str) -> str:
        """Switch active model at runtime, enforcing allowlist when configured."""
        candidate = (model or "").strip()
        if not candidate:
            raise ValueError("Model name must not be empty")
        with self._model_lock:
            if self._allowlist and candidate not in self._available_models_locked():
                raise ValueError(
                    f"Model {candidate!r} is not in available_models: {self._available_models_locked()}"
                )
            self._model = candidate
            return self._model

    def health(self) -> dict[str, Any]:
        with self._model_lock:
            active = self._model
            avail = self._available_models_locked()
            vision = self._vision_model
        return {
            "provider": self.provider_name,
            "model": active,
            "model_version": f"{self.provider_name}:{active}",
            "available_models": avail,
            "vision_model": vision,
            "configured": self.is_configured(),
        }


class GeminiLLMAdapter(_ModelSwitchMixin, ILLMProvider):
    """Google Gemini REST adapter."""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models/"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        breaker: CircuitBreaker = llm_breaker,
        available_models: Sequence[str] | None = None,
        vision_model: str | None = None,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")
        self._breaker = breaker
        self._init_model_state(
            model or os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            allowlist=available_models,
            vision_model=vision_model,
        )

    @property
    def provider_name(self) -> str:
        return "gemini"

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
        active_model = self.model
        eff_timeout = default_llm_timeout() if timeout is None else float(timeout)
        body = {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": [{"parts": [{"text": json.dumps(user_payload, ensure_ascii=False)}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
        }
        raw = resilient_json_request(
            "POST",
            f"{self.BASE_URL}{active_model}:generateContent",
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


class OpenAILLMAdapter(_ModelSwitchMixin, ILLMProvider):
    """OpenAI-compatible Chat Completions adapter (OpenAI, xKiro/Cohere, Azure, vLLM, etc.)."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        breaker: CircuitBreaker = llm_breaker,
        available_models: Sequence[str] | str | None = None,
        vision_model: str | None = None,
    ) -> None:
        self._explicit_api_key = api_key
        resolved_base = (
            base_url
            or os.getenv("OPENAI_BASE_URL", "").strip()
            or os.getenv("LLM_BASE_URL", "").strip()
            or "https://api.openai.com/v1"
        ).rstrip("/")
        self._base_url = resolved_base
        default_model = "cohere/command-a" if "xkiro" in resolved_base.lower() else "gpt-4o-mini"
        resolved_model = (
            model
            or os.getenv("OPENAI_MODEL", "").strip()
            or os.getenv("LLM_MODEL", "").strip()
            or default_model
        )
        resolved_allowlist = (
            available_models
            if available_models is not None
            else os.getenv("LLM_AVAILABLE_MODELS", "")
        )
        resolved_vision = (
            vision_model if vision_model is not None else os.getenv("VISION_LLM_MODEL", "")
        )
        self._breaker = breaker
        self._init_model_state(
            resolved_model,
            allowlist=resolved_allowlist,
            vision_model=resolved_vision,
        )

    @property
    def provider_name(self) -> str:
        return "openai"

    def _key(self) -> str:
        if self._explicit_api_key is not None:
            return self._explicit_api_key
        return (
            os.getenv("OPENAI_API_KEY", "").strip()
            or os.getenv("LLM_API_KEY", "").strip()
            or os.getenv("XKIRO_API_KEY", "").strip()
        )

    def is_configured(self) -> bool:
        return bool(self._key())

    def generate_json(
        self,
        system_instruction: str,
        user_payload: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        key = self._key()
        if not key:
            raise DependencyUnavailableError("OpenAI API key not configured")
        active_model = self.model
        eff_timeout = default_llm_timeout() if timeout is None else float(timeout)
        body = {
            "model": active_model,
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


class OllamaLLMAdapter(_ModelSwitchMixin, ILLMProvider):
    """Local Ollama inference adapter (M-01 switchable via LLM_PROVIDER=ollama, no UI/Domain edits)."""

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        breaker: CircuitBreaker = llm_breaker,
        available_models: Sequence[str] | None = None,
        vision_model: str | None = None,
    ) -> None:
        self._base_url = (base_url or os.getenv("OLLAMA_URL", "http://ollama:11434")).rstrip("/")
        self._breaker = breaker
        self._init_model_state(
            model or os.getenv("OLLAMA_MODEL", "llama3.1:8b"),
            allowlist=available_models,
            vision_model=vision_model,
        )

    @property
    def provider_name(self) -> str:
        return "ollama"

    def is_configured(self) -> bool:
        return bool(self._base_url and self.model)

    def generate_json(
        self,
        system_instruction: str,
        user_payload: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        active_model = self.model
        eff_timeout = default_llm_timeout() if timeout is None else float(timeout)
        body = {
            "model": active_model,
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


def build_llm_provider(breaker: CircuitBreaker = llm_breaker) -> ILLMProvider:
    """Composition root factory: switch LLM provider purely by config (M-01)."""
    selected = os.getenv("LLM_PROVIDER", "gemini").strip().lower()
    if selected == "openai":
        return OpenAILLMAdapter(breaker=breaker)
    if selected == "ollama":
        return OllamaLLMAdapter(breaker=breaker)
    return GeminiLLMAdapter(breaker=breaker)

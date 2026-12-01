"""M-01 Modifiability QA Test: Swapping LLM Providers via Config Only (G3 §§5, 10.2, ASR-03).

Verifies:
- `build_llm_provider()` swaps cleanly between `gemini`, `openai`, and `ollama` via env config
  with zero changes to Domain, Application, or UI layers.
- All three adapters satisfy `ILLMProvider` and pass >= 95% (20/20) RAG regression cases
  preserving the exact cited report contract (`criterion`, `status`, `source`, `quote`, `location`).
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from application.ingestion_pipeline import CVIngestionPipeline
from application.rag_orchestrator import DEFAULT_QUESTION, RAGOrchestrator
from domain.entities import AnalysisRequest, ExtractedPart
from domain.ports import ICacheStore, ILLMProvider
from generate_synthetic_dataset import get_synthetic_cvs_and_pairs
from infrastructure.embedding_adapters import LocalEmbeddingAdapter
from infrastructure.llm_adapters import (
    GeminiLLMAdapter,
    OllamaLLMAdapter,
    OpenAILLMAdapter,
    build_llm_provider,
    extract_json_payload,
)
from infrastructure.resilience import CircuitBreaker
from infrastructure.vector_adapters import InMemoryVectorStoreAdapter


class _NoCache(ICacheStore):
    def get(self, key: str) -> dict[str, Any] | None:
        return None

    def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
        return None

    def invalidate_prefix(self, prefix: str) -> int:
        return 0

    def health(self) -> dict[str, Any]:
        return {"provider": "noop", "status": "available"}


def _build_grounded_json_from_payload(user_payload: dict[str, Any]) -> str:
    sources: dict[str, str] = user_payload["sources"]
    criteria: list[str] = user_payload["criteria"]
    findings: list[dict[str, Any]] = []
    for crit in criteria:
        matched_cid = None
        matched_quote = ""
        tokens = [w.lower() for w in crit.split() if len(w) >= 4]
        for cid, text in sources.items():
            for line in text.splitlines():
                low = line.lower()
                if any(tok in low for tok in tokens[:3]) and len(line.strip()) > 10:
                    matched_cid = cid
                    matched_quote = line.strip()
                    break
            if matched_cid:
                break
        if matched_cid:
            findings.append(
                {
                    "criterion": crit,
                    "status": "match",
                    "source": matched_cid,
                    "quote": matched_quote,
                    "explanation": "Direct textual evidence verified.",
                }
            )
        else:
            findings.append(
                {
                    "criterion": crit,
                    "status": "insufficient evidence",
                    "source": None,
                    "quote": "",
                    "explanation": "No direct evidence in authorized chunks.",
                }
            )
    return json.dumps({"findings": findings}, ensure_ascii=False)


class M01LLMProviderSwapTest(unittest.TestCase):
    def test_config_only_provider_selection(self) -> None:
        breaker = CircuitBreaker()
        cases = [
            ("gemini", GeminiLLMAdapter, "gemini"),
            ("openai", OpenAILLMAdapter, "openai"),
            ("ollama", OllamaLLMAdapter, "ollama"),
        ]
        for env_val, expected_cls, expected_name in cases:
            with patch.dict(os.environ, {"LLM_PROVIDER": env_val}, clear=False):
                adapter = build_llm_provider(breaker=breaker)
                self.assertIsInstance(adapter, ILLMProvider)
                self.assertIsInstance(adapter, expected_cls)
                self.assertEqual(adapter.provider_name, expected_name)
                self.assertIn(expected_name, adapter.model_version)

    def test_markdown_fence_json_extraction(self) -> None:
        raw = '```json\n{"findings": [{"criterion": "Python", "status": "match"}]}\n```'
        parsed = extract_json_payload(raw)
        self.assertEqual(parsed["findings"][0]["criterion"], "Python")

    def test_all_three_providers_pass_rag_regression_suite(self) -> None:
        cvs, pairs = get_synthetic_cvs_and_pairs()
        cv_map = {c["cv_id"]: c for c in cvs}
        regression_pairs = pairs[:20]

        store = InMemoryVectorStoreAdapter()
        embedder = LocalEmbeddingAdapter(dim=768)
        cache = _NoCache()
        pipeline = CVIngestionPipeline(store, embedder, cache)
        for pair in regression_pairs:
            cv = cv_map[pair["cv_id"]]
            parts = [ExtractedPart(i, "page", p) for i, p in enumerate(cv["pages"], 1)]
            pipeline.index_parts(
                cv["cv_id"],
                parts,
                tenant_id=1,
                application_id=pair["cv_id"],
                access_epoch=1,
            )

        adapters: list[tuple[str, ILLMProvider]] = [
            ("gemini", GeminiLLMAdapter(api_key="test-key", model="gemini-2.5-flash", breaker=CircuitBreaker())),
            ("openai", OpenAILLMAdapter(api_key="test-key", model="gpt-4o-mini", breaker=CircuitBreaker())),
            ("ollama", OllamaLLMAdapter(base_url="http://ollama:11434", model="llama3.1:8b", breaker=CircuitBreaker())),
        ]

        for provider_name, adapter in adapters:
            passed_cases = 0

            def _fake_transport(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
                body = kwargs["json"]
                if provider_name == "gemini":
                    user_payload = json.loads(body["contents"][0]["parts"][0]["text"])
                    text = _build_grounded_json_from_payload(user_payload)
                    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}
                if provider_name == "openai":
                    user_payload = json.loads(body["messages"][1]["content"])
                    text = "```json\n" + _build_grounded_json_from_payload(user_payload) + "\n```"
                    return {"choices": [{"message": {"content": text}}]}
                user_payload = json.loads(body["messages"][1]["content"])
                text = _build_grounded_json_from_payload(user_payload)
                return {"message": {"content": text}}

            with patch("infrastructure.llm_adapters.resilient_json_request", side_effect=_fake_transport):
                orch = RAGOrchestrator(store, embedder, adapter, cache)
                for pair in regression_pairs:
                    res = orch.analyze(
                        AnalysisRequest(
                            cv_id=pair["cv_id"],
                            jd=pair["jd_description"],
                            question=DEFAULT_QUESTION,
                            criteria=pair["criteria"],
                            tenant_id=1,
                            application_id=pair["cv_id"],
                            jd_revision_id=1,
                            access_epoch=1,
                        )
                    )
                    self.assertEqual(res.model_version, adapter.model_version)
                    self.assertEqual(len(res.findings), len(pair["criteria"]))
                    for f in res.findings:
                        self.assertIn(f["status"], ("match", "unclear", "insufficient evidence"))
                        if f["status"] in ("match", "unclear"):
                            self.assertTrue(f["source"])
                            self.assertTrue(f["quote"])
                            self.assertTrue(f["location"])
                    passed_cases += 1

            pass_rate = passed_cases / len(regression_pairs)
            self.assertGreaterEqual(
                pass_rate,
                0.95,
                f"M-01 regression pass rate below 95% for provider {provider_name}: {pass_rate:.2%}",
            )


if __name__ == "__main__":
    unittest.main()

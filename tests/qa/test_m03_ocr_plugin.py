"""M-03 Modifiability QA Test: OCR Extractor Plugin & 20/20 Baseline CV Extraction (G3 §§5, 10.2, ASR-09).

Verifies:
- A new OCR plugin implementing `IDocumentExtractor` can be registered via `DocumentExtractorRegistry`
  without modifying `CVIngestionPipeline`, `RAGOrchestrator`, or Frontend code.
- OCR-extracted parts flow through chunking, embedding, vector indexing, and cited RAG retrieval.
- 20/20 baseline text-based CVs (10 PDFs + 10 DOCXs) continue to extract accurately with
  proper 1-based `page` / `paragraph` source locations.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from application.ingestion_pipeline import CVIngestionPipeline
from application.rag_orchestrator import DEFAULT_QUESTION, RAGOrchestrator
from domain.entities import AnalysisRequest, ExtractedPart
from domain.ports import ICacheStore, IDocumentExtractor, ILLMProvider
from generate_synthetic_dataset import (
    build_docx_bytes,
    build_minimal_pdf_bytes,
    get_synthetic_cvs_and_pairs,
)
from infrastructure.embedding_adapters import LocalEmbeddingAdapter
from infrastructure.extractors import DocumentExtractorRegistry
from infrastructure.vector_adapters import InMemoryVectorStoreAdapter


class _MockOCRScannedCVExtractor(IDocumentExtractor):
    """Plugin simulating OCR extraction for scanned PNG/TIFF CV images (M-03)."""

    def supports(self, suffix: str) -> bool:
        return suffix.lower() in {".png", ".tiff", ".tif"}

    def extract(self, path: Path) -> list[ExtractedPart]:
        raw_text = path.read_text(encoding="utf-8")
        return [
            ExtractedPart(position=idx, unit="page", text=page)
            for idx, page in enumerate(raw_text.split("---PAGE---"), 1)
            if page.strip()
        ]


class _MemCache(ICacheStore):
    def __init__(self) -> None:
        self._d: dict[str, Any] = {}

    def get(self, key: str) -> dict[str, Any] | None:
        return self._d.get(key)

    def set(self, key: str, value: dict[str, Any], ttl_seconds: int = 600) -> None:
        self._d[key] = value

    def invalidate_prefix(self, prefix: str) -> int:
        return 0

    def health(self) -> dict[str, Any]:
        return {"provider": "mem", "status": "available"}


class _QuoteLLM(ILLMProvider):
    @property
    def provider_name(self) -> str:
        return "mock-ocr-llm"

    @property
    def model_version(self) -> str:
        return "mock-ocr-llm:v1"

    def is_configured(self) -> bool:
        return True

    def health(self) -> dict[str, Any]:
        return {"provider": self.provider_name, "configured": True}

    def generate_json(
        self, system_instruction: str, user_payload: dict[str, Any], timeout: float = 10.0
    ) -> dict[str, Any]:
        cid, text = next(iter(user_payload["sources"].items()))
        return {
            "findings": [
                {
                    "criterion": user_payload["criteria"][0],
                    "status": "match",
                    "source": cid,
                    "quote": "Scanned OCR: 4 years Python FastAPI & Qdrant experience.",
                    "explanation": "Extracted via OCR plugin.",
                }
            ]
        }


class M03OCRPluginTest(unittest.TestCase):
    def test_ocr_plugin_registers_without_modifying_core_and_feeds_rag(self) -> None:
        registry = DocumentExtractorRegistry()
        # Unsupported before plugin registration
        with tempfile.TemporaryDirectory() as tmp:
            scanned = Path(tmp) / "scanned_cv.png"
            scanned.write_text(
                "Scanned OCR: 4 years Python FastAPI & Qdrant experience.---PAGE---Bachelor of Computer Science.",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                registry.extract(scanned)

            # Register OCR plugin
            registry.register(_MockOCRScannedCVExtractor())
            parts = registry.extract(scanned)
            self.assertEqual(len(parts), 2)
            self.assertEqual(parts[0].unit, "page")
            self.assertEqual(parts[0].position, 1)
            self.assertEqual(parts[1].position, 2)

            # Feed OCR parts directly into unchanged CVIngestionPipeline & RAGOrchestrator
            store = InMemoryVectorStoreAdapter()
            embedder = LocalEmbeddingAdapter(dim=768)
            cache = _MemCache()
            pipeline = CVIngestionPipeline(store, embedder, cache)
            indexed = pipeline.index_parts(
                901,
                parts,
                tenant_id=1,
                application_id=901,
                access_epoch=1,
            )
            self.assertEqual(indexed, 2)

            orch = RAGOrchestrator(store, embedder, _QuoteLLM(), cache)
            res = orch.analyze(
                AnalysisRequest(
                    cv_id=901,
                    jd="Python FastAPI",
                    question=DEFAULT_QUESTION,
                    criteria=["Python FastAPI"],
                    tenant_id=1,
                    application_id=901,
                    jd_revision_id=1,
                    access_epoch=1,
                )
            )
            self.assertEqual(res.findings[0]["status"], "match")
            self.assertEqual(res.findings[0]["location"], "page 1")

    def test_20_of_20_baseline_pdf_and_docx_cvs_extract_cleanly(self) -> None:
        cvs, _ = get_synthetic_cvs_and_pairs()
        pdfs = [c for c in cvs if c["format"] == "pdf"][:10]
        docxs = [c for c in cvs if c["format"] == "docx"][:10]
        baseline_20 = pdfs + docxs
        self.assertEqual(len(baseline_20), 20)

        registry = DocumentExtractorRegistry()
        registry.register(_MockOCRScannedCVExtractor())  # Must not regress PDF/DOCX extractors

        extracted_ok = 0
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for cv in baseline_20:
                fpath = tmp_path / cv["filename"]
                if cv["format"] == "pdf":
                    fpath.write_bytes(build_minimal_pdf_bytes(cv["pages"]))
                    expected_unit = "page"
                else:
                    fpath.write_bytes(build_docx_bytes(cv["paragraphs"]))
                    expected_unit = "paragraph"

                parts = registry.extract(fpath)
                self.assertGreaterEqual(len(parts), 1, f"Empty extraction for {cv['filename']}")
                self.assertEqual(parts[0].unit, expected_unit)
                self.assertEqual(parts[0].position, 1)
                combined = "\n".join(p.text for p in parts)
                self.assertIn(cv["cv_code"], combined)
                extracted_ok += 1

        self.assertEqual(extracted_ok, 20)


if __name__ == "__main__":
    unittest.main()

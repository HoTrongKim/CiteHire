"""Optional OCR Document Extractor Plugin & Registry Factory (M-03, C-05).

- Disabled by default in MVP (`ENABLE_OCR=false`, per C-05).
- Plugs cleanly into `DocumentExtractorRegistry` via `IDocumentExtractor` without
  modifying Ingestion, Retrieval, or Analysis core logic (M-03).
- Supports scanned image CVs (`.png`, `.jpg`, `.jpeg`, `.tiff`, `.tif`) and scanned
  PDFs whose embedded text layer is empty.
- Supports injectable `ocr_fn` for deterministic contract testing without native OCR binaries.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Sequence

from domain.entities import ExtractedPart
from domain.ports import IDocumentExtractor
from infrastructure.extractors import (
    DocumentExtractorRegistry,
    DocxDocumentExtractor,
    PDFDocumentExtractor,
)

OCR_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".tiff", ".tif"})
OCR_SUPPORTED_SUFFIXES = OCR_IMAGE_SUFFIXES | {".pdf"}

OCRCallable = Callable[[Path], Sequence[ExtractedPart] | Sequence[str] | str]


def _is_ocr_enabled(explicit: bool | None = None) -> bool:
    if explicit is not None:
        return bool(explicit)
    return os.getenv("ENABLE_OCR", "false").strip().lower() in {"1", "true", "yes", "on"}


def _normalize_ocr_output(raw: Sequence[ExtractedPart] | Sequence[str] | str) -> list[ExtractedPart]:
    if isinstance(raw, str):
        return [ExtractedPart(position=1, unit="page", text=raw)]
    parts: list[ExtractedPart] = []
    for idx, item in enumerate(raw, 1):
        if isinstance(item, ExtractedPart):
            parts.append(item)
        else:
            parts.append(ExtractedPart(position=idx, unit="page", text=str(item)))
    return parts


class OCRDocumentExtractor(IDocumentExtractor):
    """Pluggable OCR extractor for scanned PDFs and CV images (M-03, C-05)."""

    def __init__(
        self,
        *,
        ocr_fn: OCRCallable | None = None,
        lang: str = "eng+vie",
    ) -> None:
        self._ocr_fn = ocr_fn
        self._lang = lang

    def supports(self, suffix: str) -> bool:
        return suffix.lower() in OCR_SUPPORTED_SUFFIXES

    def _run_native_ocr(self, path: Path) -> list[ExtractedPart]:
        try:
            import pytesseract  # type: ignore[import-not-found]
            from PIL import Image  # type: ignore[import-not-found]
        except Exception as exc:
            raise RuntimeError("OCR engine unavailable") from exc

        suffix = path.suffix.lower()
        try:
            if suffix == ".pdf":
                try:
                    from pdf2image import convert_from_path  # type: ignore[import-not-found]
                except Exception as exc:
                    raise RuntimeError("OCR engine unavailable") from exc
                images = convert_from_path(str(path))
                return [
                    ExtractedPart(
                        position=idx,
                        unit="page",
                        text=pytesseract.image_to_string(img, lang=self._lang) or "",
                    )
                    for idx, img in enumerate(images, 1)
                ]

            with Image.open(path) as img:
                text = pytesseract.image_to_string(img, lang=self._lang) or ""
            return [ExtractedPart(position=1, unit="page", text=text)]
        except RuntimeError:
            raise
        except Exception as exc:
            # Missing tesseract/poppler binary or engine failure
            if exc.__class__.__name__ in {
                "TesseractNotFoundError",
                "PDFInfoNotInstalledError",
                "PDFPageCountError",
                "FileNotFoundError",
            } or isinstance(exc, (FileNotFoundError, OSError)):
                raise RuntimeError("OCR engine unavailable") from exc
            raise

    def extract(self, path: Path) -> list[ExtractedPart]:
        suffix = path.suffix.lower()
        if not self.supports(suffix):
            raise ValueError(f"Unsupported OCR file format: {suffix}")
        if self._ocr_fn is not None:
            return _normalize_ocr_output(self._ocr_fn(path))
        return self._run_native_ocr(path)


class _OCRAwareExtractorRegistry(DocumentExtractorRegistry):
    """DocumentExtractorRegistry that falls back to registered OCR plugins on empty-text scanned PDFs."""

    def extract(self, path: Path) -> list[ExtractedPart]:
        suffix = path.suffix.lower()
        matching = [ext for ext in self._extractors if ext.supports(suffix)]
        if not matching:
            raise ValueError(f"Unsupported file format: {suffix}")

        parts = matching[0].extract(path)
        if suffix == ".pdf" and len(matching) > 1:
            combined = "\n".join(p.text for p in parts).strip()
            if not combined:
                for fallback in matching[1:]:
                    return fallback.extract(path)
        return parts


def build_extractor_registry(
    *,
    enable_ocr: bool | None = None,
    ocr_fn: OCRCallable | None = None,
) -> DocumentExtractorRegistry:
    """Build extractor registry with PDF & DOCX extractors, plus OCRDocumentExtractor ONLY when ENABLE_OCR=true."""
    registry: DocumentExtractorRegistry = _OCRAwareExtractorRegistry(
        [PDFDocumentExtractor(), DocxDocumentExtractor()]
    )
    if _is_ocr_enabled(enable_ocr):
        registry.register(OCRDocumentExtractor(ocr_fn=ocr_fn))
    return registry

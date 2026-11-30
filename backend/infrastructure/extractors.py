"""DocumentExtractor Strategy / Plugin Adapters (M-03, FR-04)."""
from __future__ import annotations

from pathlib import Path

from docx import Document
from pypdf import PdfReader

from domain.entities import ExtractedPart
from domain.ports import IDocumentExtractor


class PDFDocumentExtractor(IDocumentExtractor):
    """Extracts text from text-based PDFs with 1-based page source locations."""

    def supports(self, suffix: str) -> bool:
        return suffix.lower() == ".pdf"

    def extract(self, path: Path) -> list[ExtractedPart]:
        reader = PdfReader(path)
        return [
            ExtractedPart(position=idx, unit="page", text=(page.extract_text() or ""))
            for idx, page in enumerate(reader.pages, 1)
        ]


class DocxDocumentExtractor(IDocumentExtractor):
    """Extracts text from DOCX paragraphs and tables with 1-based paragraph positions."""

    def supports(self, suffix: str) -> bool:
        return suffix.lower() == ".docx"

    def extract(self, path: Path) -> list[ExtractedPart]:
        doc = Document(path)
        raw_parts = [p.text for p in doc.paragraphs]
        raw_parts.extend(cell.text for table in doc.tables for row in table.rows for cell in row.cells)
        return [
            ExtractedPart(position=idx, unit="paragraph", text=text)
            for idx, text in enumerate(raw_parts, 1)
        ]


class DocumentExtractorRegistry:
    """Plugin registry allowing future OCR extractor registration without modifying Ingestion or Retrieval (M-03)."""

    def __init__(self, extractors: list[IDocumentExtractor] | None = None) -> None:
        self._extractors: list[IDocumentExtractor] = list(
            extractors or [PDFDocumentExtractor(), DocxDocumentExtractor()]
        )

    def register(self, extractor: IDocumentExtractor) -> None:
        self._extractors.append(extractor)

    def extract(self, path: Path) -> list[ExtractedPart]:
        suffix = path.suffix.lower()
        for extractor in self._extractors:
            if extractor.supports(suffix):
                return extractor.extract(path)
        raise ValueError(f"Unsupported file format: {suffix}")

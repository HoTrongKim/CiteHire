"""Private Object / File Storage Adapter implementing IFileStorage (FR-04, S-01, S-03)."""
from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from domain.ports import IFileStorage

ALLOWED_MIMES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB (P-02)
MAX_UNZIPPED_DOCX_BYTES = 32 * 1024 * 1024  # ZIP bomb defense


class LocalPrivateFileStorage(IFileStorage):
    """Stores original CVs in a private volume under opaque UUID keys with SHA-256 & safety checks."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._root.mkdir(parents=True, exist_ok=True)

    def validate_and_store(self, filename: str, content: bytes) -> tuple[str, str, str, int]:
        suffix = Path(filename or "").suffix.lower()
        if suffix not in ALLOWED_MIMES:
            raise ValueError("Use PDF or DOCX")
        if not content or len(content) > MAX_FILE_BYTES:
            raise ValueError("File exceeds 2 MB")
        if suffix == ".pdf" and b"%PDF-" not in content[:1024]:
            raise ValueError("Invalid PDF")
        if suffix == ".docx":
            try:
                with ZipFile(BytesIO(content)) as archive:
                    if "word/document.xml" not in archive.namelist():
                        raise ValueError("Invalid DOCX")
                    if sum(e.file_size for e in archive.infolist()) > MAX_UNZIPPED_DOCX_BYTES:
                        raise ValueError("Invalid DOCX")
            except BadZipFile as exc:
                raise ValueError("Invalid DOCX") from exc
        digest = hashlib.sha256(content).hexdigest()
        target = self._root / f"{uuid4().hex}{suffix}"
        target.write_bytes(content)
        return str(target), digest, ALLOWED_MIMES[suffix], len(content)

    def delete(self, stored_path: str) -> None:
        Path(stored_path).unlink(missing_ok=True)

    def exists(self, stored_path: str) -> bool:
        return Path(stored_path).exists()

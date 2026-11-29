"""Upload validation: bytes, container and encryption checks.

The extension and the client-declared MIME type are never trusted on their own.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from paper_assistant.core.errors import AppError, ErrorCode

PDF_MAGIC = b"%PDF-"
ALLOWED_SUFFIXES = {".pdf"}


class PdfTooLargeError(AppError):
    code = ErrorCode.PDF_TOO_LARGE
    status_code = 413


class PdfInvalidError(AppError):
    code = ErrorCode.PDF_INVALID
    status_code = 400


@dataclass
class PdfInfo:
    page_count: int
    metadata: dict[str, str] = field(default_factory=dict)
    encrypted: bool = False


def check_upload_shape(filename: str, size_bytes: int, *, max_bytes: int) -> None:
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise PdfInvalidError(
            "only .pdf files are accepted",
            details={"filename": filename[:200], "suffix": suffix or None},
        )
    if size_bytes == 0:
        raise PdfInvalidError("uploaded file is empty")
    if size_bytes > max_bytes:
        raise PdfTooLargeError(
            f"PDF exceeds the configured limit of {max_bytes // (1024 * 1024)} MB",
            details={"size_bytes": size_bytes, "max_bytes": max_bytes},
        )


def validate_pdf(content: bytes, *, max_pages: int) -> PdfInfo:
    """Verify the bytes are a readable, unencrypted PDF within page limits."""
    if not content.startswith(PDF_MAGIC):
        raise PdfInvalidError("file content is not a PDF (missing %PDF- header)")

    try:
        reader = PdfReader(io.BytesIO(content), strict=False)
    except (PdfReadError, ValueError, OSError) as exc:
        raise PdfInvalidError(
            "PDF could not be read", details={"reason": type(exc).__name__}
        ) from exc

    if reader.is_encrypted:
        # Encrypted documents cannot be parsed or cited reliably; refuse instead of
        # silently producing empty text.
        raise PdfInvalidError(
            "encrypted PDFs are not supported; remove the password first",
            details={"encrypted": True},
        )

    try:
        page_count = len(reader.pages)
    except (PdfReadError, ValueError) as exc:  # pragma: no cover - defensive
        raise PdfInvalidError("PDF page tree is unreadable") from exc

    if page_count == 0:
        raise PdfInvalidError("PDF contains no pages")
    if page_count > max_pages:
        raise PdfInvalidError(
            f"PDF has {page_count} pages, above the configured limit of {max_pages}",
            details={"page_count": page_count, "max_pages": max_pages},
        )

    metadata: dict[str, str] = {}
    try:
        raw_metadata: Any = reader.metadata or {}
        metadata = {
            str(key).lstrip("/"): str(value)
            for key, value in raw_metadata.items()
            # Preserve invalid explicit years so conflict validation cannot
            # mistake a supplied empty field for an absent one.
            if value not in (None, "")
            or str(key).lstrip("/") in {"PublicationYear", "publication_year"}
        }
    except Exception:
        metadata = {}

    return PdfInfo(page_count=page_count, metadata=metadata)

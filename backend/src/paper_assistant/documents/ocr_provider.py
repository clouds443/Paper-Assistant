"""Adapter for the isolated local OCR service.

The application never imports an OCR framework: it posts rendered page images to a
separate service and validates the reply against :mod:`paper_assistant.schemas.ocr`.
Every failure mode is a distinct exception so the job layer can decide between
"retry", "the service is down" and "the engine returned garbage".
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol

from paper_assistant.schemas.ocr import OCRPageResult


class OCRError(Exception):
    """Base class for OCR adapter failures."""


class OCRUnavailable(OCRError):
    """The OCR service is not reachable or not ready."""


class OCRTimeout(OCRError):
    """The OCR service exceeded the per-page budget."""


class OCRBusy(OCRError):
    """The OCR service rejected the request because it is at capacity."""


class OCRInvalidResult(OCRError):
    """The engine answered with something that is not a valid page result."""


@dataclass(frozen=True)
class OCRPageRequest:
    """One page, already rendered by the application."""

    source_sha256: str
    document_version_id: str
    page_index: int
    image_png: bytes
    geometry: dict[str, float | int]
    render_dpi: float
    engine: str = "pp-structurev3"
    page_options: dict[str, object] = field(default_factory=dict)


class OCRProvider(Protocol):
    def recognize_page(self, request: OCRPageRequest) -> OCRPageResult: ...


class HttpOCRProvider:
    """Talks to ``services/ocr`` over HTTP; the base URL is server-side config."""

    def __init__(self, base_url: str, *, timeout_seconds: float = 180.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    def recognize_page(self, request: OCRPageRequest) -> OCRPageResult:
        payload = json.dumps({
            "source_sha256": request.source_sha256,
            "document_version_id": request.document_version_id,
            "page_index": request.page_index,
            "geometry": request.geometry,
            "render_dpi": request.render_dpi,
            "engine": request.engine,
            "options": request.page_options,
            "image_base64": _encode(request.image_png),
        }).encode()
        http_request = urllib.request.Request(
            f"{self._base_url}/v1/recognize-page", data=payload, method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(http_request, timeout=self._timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            if error.code in (429, 503):
                raise OCRBusy(f"OCR service busy: HTTP {error.code}") from error
            raise OCRError(f"OCR service error: HTTP {error.code}") from error
        except TimeoutError as error:
            raise OCRTimeout("OCR service timed out") from error
        except urllib.error.URLError as error:
            reason = getattr(error, "reason", error)
            if isinstance(reason, TimeoutError):
                raise OCRTimeout("OCR service timed out") from error
            raise OCRUnavailable(f"OCR service unavailable: {reason}") from error
        try:
            data = json.loads(body)
        except ValueError as error:
            raise OCRInvalidResult("OCR response is not JSON") from error
        if not isinstance(data, dict) or "result" not in data:
            raise OCRInvalidResult("OCR response has no result")
        try:
            result = OCRPageResult.model_validate(data["result"])
        except Exception as error:  # pydantic ValidationError and friends
            raise OCRInvalidResult(f"OCR result failed validation: {error}") from error
        if (result.source_sha256 != request.source_sha256
                or result.document_version_id != request.document_version_id
                or result.page_index != request.page_index):
            raise OCRInvalidResult("OCR result belongs to another page")
        return result


def _encode(value: bytes) -> str:
    import base64

    return base64.b64encode(value).decode("ascii")

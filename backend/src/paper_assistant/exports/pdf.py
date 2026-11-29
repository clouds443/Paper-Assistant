"""PDF export through a locally installed Chromium/Edge.

Rules (design section 16):

* a real browser print is used -- never rename HTML to ``.pdf``;
* the browser is never launched with ``--no-sandbox``; instead each export gets an
  isolated temporary profile directory;
* if no browser is available the exporter raises ``CAPABILITY_UNAVAILABLE`` and the
  caller reports that PDF is unavailable, rather than serving a fake file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from paper_assistant.core.errors import AppError, ErrorCode
from paper_assistant.core.logging import get_logger

logger = get_logger(__name__)

BROWSER_ENV = "PAPER_ASSISTANT_BROWSER"
CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
)
MIN_PDF_BYTES = 8_000
PRINT_TIMEOUT_SECONDS = 120


class PdfUnavailableError(AppError):
    code = ErrorCode.CAPABILITY_UNAVAILABLE
    status_code = 503


@dataclass
class PdfExportResult:
    pdf: bytes
    browser: str


def find_browser() -> Path | None:
    override = os.environ.get(BROWSER_ENV)
    if override:
        candidate = Path(override)
        return candidate if candidate.is_file() else None
    for listed in CANDIDATES:
        path = Path(listed)
        if path.is_file():
            return path
    return None


class BrowserPdfExporter:
    def export(self, bundle_dir: Path, *, html_name: str = "report.html") -> PdfExportResult:
        browser = find_browser()
        if browser is None:
            raise PdfUnavailableError(
                "no Chromium/Edge found for PDF export; set PAPER_ASSISTANT_BROWSER",
                details={"env": BROWSER_ENV},
            )
        source = (bundle_dir / html_name).resolve()
        if not source.is_file():
            raise PdfUnavailableError(
                "report.html is missing from the export bundle",
                details={"path": str(source)},
            )
        output = (bundle_dir / "report.pdf").resolve()

        with tempfile.TemporaryDirectory(prefix="paper-assistant-print-") as profile:
            command = [
                str(browser),
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--no-pdf-header-footer",
                "--virtual-time-budget=10000",
                f"--user-data-dir={profile}",
                f"--print-to-pdf={output}",
                source.as_uri(),
            ]
            try:
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    timeout=PRINT_TIMEOUT_SECONDS,
                    check=False,
                    cwd=str(bundle_dir),
                )
            except subprocess.TimeoutExpired as exc:
                raise PdfUnavailableError(
                    "browser print timed out", details={"seconds": PRINT_TIMEOUT_SECONDS}
                ) from exc

        if not output.is_file():
            raise PdfUnavailableError(
                "browser did not produce a PDF",
                details={"stderr": completed.stderr.decode("utf-8", "replace")[-500:]},
            )
        payload = output.read_bytes()
        self._validate(payload)
        logger.info(
            "pdf_exported",
            extra={"event_type": "export.pdf", "status_code": len(payload)},
        )
        return PdfExportResult(pdf=payload, browser=browser.name)

    def _validate(self, payload: bytes) -> None:
        if not payload.startswith(b"%PDF"):
            raise PdfUnavailableError("exported file is not a PDF (missing %PDF header)")
        if len(payload) < MIN_PDF_BYTES:
            raise PdfUnavailableError(
                "exported PDF is suspiciously small; refusing to serve it",
                details={"size_bytes": len(payload), "min": MIN_PDF_BYTES},
            )
        try:
            from pypdf import PdfReader

            pages = len(PdfReader(__import__("io").BytesIO(payload)).pages)
        except Exception as exc:
            raise PdfUnavailableError(
                "exported PDF cannot be parsed", details={"reason": type(exc).__name__}
            ) from exc
        if pages < 1:
            raise PdfUnavailableError("exported PDF has no pages")


def browser_available() -> bool:
    return find_browser() is not None


def cleanup(bundle_dir: Path) -> None:  # pragma: no cover - helper for callers
    shutil.rmtree(bundle_dir, ignore_errors=True)

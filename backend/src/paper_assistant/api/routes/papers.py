"""Paper upload, listing, structured content, evidence and original file."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse

from paper_assistant.api.deps import get_document_service, get_settings
from paper_assistant.core.config import Settings
from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.documents.service import DocumentService
from paper_assistant.documents.validation import PdfTooLargeError
from paper_assistant.schemas.common import Page
from paper_assistant.schemas.documents import PaperContentResponse
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.ocr import OCRPublicationResponse
from paper_assistant.schemas.papers import PaperSummary, UploadReceipt

router = APIRouter(tags=["papers"])

READ_CHUNK = 1024 * 1024
STREAM_CHUNK = 256 * 1024


@router.post(
    "/projects/{project_id}/papers",
    response_model=UploadReceipt,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a PDF and queue parsing",
)
async def upload_paper(
    project_id: str,
    response: Response,
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
    service: DocumentService = Depends(get_document_service),
) -> UploadReceipt:
    """Stream the upload with a hard byte ceiling, then queue parsing.

    The response is ``202``: the PDF is stored but not parsed yet. Watch the
    returned ``ingestion_run_id`` for progress.
    """
    max_bytes = settings.max_upload_mb * 1024 * 1024
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(READ_CHUNK):
        total += len(chunk)
        if total > max_bytes:
            raise PdfTooLargeError(
                f"PDF exceeds the configured limit of {settings.max_upload_mb} MB",
                details={"max_bytes": max_bytes},
            )
        chunks.append(chunk)
    content = b"".join(chunks)
    filename = file.filename or "upload.pdf"

    receipt = await asyncio.to_thread(service.upload, project_id, content, filename)
    response.headers["Location"] = f"/api/v1/papers/{receipt.paper_id}"
    return receipt


@router.post(
    "/projects/{project_id}/papers/{paper_id}/versions/{version_id}/reparse",
    response_model=UploadReceipt,
    status_code=status.HTTP_202_ACCEPTED,
)
def reparse_paper(
    project_id: str, paper_id: str, version_id: str,
    service: DocumentService = Depends(get_document_service),
) -> UploadReceipt:
    return service.reparse(project_id, paper_id, version_id)


@router.get(
    "/projects/{project_id}/papers",
    response_model=Page[PaperSummary],
    summary="List papers in a project",
)
def list_papers(
    project_id: str,
    status_filter: str | None = Query(default=None, alias="status"),
    query: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, min_length=1, max_length=2048),
    service: DocumentService = Depends(get_document_service),
) -> Page[PaperSummary]:
    return service.list_papers(
        project_id, status=status_filter, query=query, limit=limit, cursor=cursor
    )


@router.get("/papers/{paper_id}", response_model=PaperSummary, summary="Get a paper")
def get_paper(
    paper_id: str, service: DocumentService = Depends(get_document_service)
) -> PaperSummary:
    return service.get_paper(paper_id)


@router.get(
    "/papers/{paper_id}/content",
    response_model=PaperContentResponse,
    summary="Structured content of a parsed paper",
)
def get_paper_content(
    paper_id: str,
    version_id: str | None = Query(default=None),
    page_index: int | None = Query(default=None, ge=0),
    max_blocks: int = Query(default=400, ge=1, le=2000),
    service: DocumentService = Depends(get_document_service),
) -> PaperContentResponse:
    return service.get_content(
        paper_id, version_id=version_id, page_index=page_index, max_blocks=max_blocks
    )


@router.get(
    "/papers/{paper_id}/ocr-publications/{manifest_id}",
    response_model=OCRPublicationResponse,
    summary="Resolve a published OCR PDF and its immutable revision",
)
def get_ocr_publication(
    paper_id: str,
    manifest_id: str,
    version_id: str | None = Query(default=None, min_length=1, max_length=64),
    service: DocumentService = Depends(get_document_service),
) -> OCRPublicationResponse:
    return service.get_ocr_publication(paper_id, manifest_id, version_id=version_id)


@router.get(
    "/papers/{paper_id}/evidence",
    response_model=EvidenceRef,
    summary="Resolve a text span of a parsed paper or an OCR publication into evidence",
)
def get_evidence(
    paper_id: str,
    block_id: str = Query(min_length=1, max_length=64),
    start_char: int | None = Query(default=None, ge=0),
    end_char: int | None = Query(default=None, ge=0),
    version_id: str | None = Query(default=None),
    publication_id: str | None = Query(default=None, min_length=1, max_length=64),
    page_index: int | None = Query(default=None, ge=0),
    service: DocumentService = Depends(get_document_service),
) -> EvidenceRef:
    return service.get_evidence_span(
        paper_id,
        block_id=block_id,
        start_char=start_char,
        end_char=end_char,
        version_id=version_id,
        publication_id=publication_id,
        page_index=page_index,
    )


@router.get(
    "/papers/{paper_id}/file",
    summary="Download the original PDF (supports Range)",
    response_class=StreamingResponse,
)
def get_paper_file(
    request: Request,
    paper_id: str,
    version_id: str | None = Query(default=None),
    service: DocumentService = Depends(get_document_service),
) -> Response:
    path, filename = service.open_original(paper_id, version_id)
    range_header = request.headers.get("range")
    return _range_response(path, filename, range_header)


def _range_response(path: Path, filename: str, range_header: str | None) -> Response:
    size = path.stat().st_size
    disposition = f'inline; filename="{filename}"'
    base_headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": disposition,
        "Cache-Control": "private, max-age=0",
    }
    if not range_header:
        return FileResponse(
            path,
            media_type="application/pdf",
            headers=base_headers,
                filename=filename,
        )

    start, end = _parse_range(range_header, size)
    if start is None or end is None:
        return Response(
            status_code=416,
            headers={"Content-Range": f"bytes */{size}", **base_headers},
        )
    length = end - start + 1
    return StreamingResponse(
        _iter_file_range(path, start, length),
        status_code=206,
        media_type="application/pdf",
        headers={
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Content-Length": str(length),
        },
    )


def _parse_range(header: str, size: int) -> tuple[int | None, int | None]:
    if not header.startswith("bytes=") or "," in header:
        raise ValidationFailedError("only a single byte range is supported")
    raw = header.removeprefix("bytes=").strip()
    start_raw, _, end_raw = raw.partition("-")
    try:
        if start_raw == "":
            # Suffix range: last N bytes.
            suffix = int(end_raw)
            if suffix <= 0:
                return None, None
            start = max(0, size - suffix)
            end = size - 1
        else:
            start = int(start_raw)
            end = int(end_raw) if end_raw else size - 1
    except ValueError as exc:
        raise ValidationFailedError("invalid Range header", details={"range": header[:80]}) from exc

    if start < 0 or start >= size or end < start:
        return None, None
    return start, min(end, size - 1)


def _iter_file_range(path: Path, start: int, length: int) -> Iterator[bytes]:
    remaining = length
    with path.open("rb") as handle:
        handle.seek(start)
        while remaining > 0:
            chunk = handle.read(min(STREAM_CHUNK, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk

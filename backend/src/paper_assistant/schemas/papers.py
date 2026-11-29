"""Paper and document-version contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator

from paper_assistant.schemas.common import Contract

DocumentStatus = Literal[
    "uploaded",
    "parsing",
    "parsed",
    "indexing",
    "ready",
    "needs_ocr",
    "partial",
    "failed",
    "deleted",
]


class PaperMetadata(Contract):
    title: str = Field(min_length=1, max_length=500)
    authors: list[str] = Field(default_factory=list, max_length=50)
    year: int | None = Field(default=None, ge=1500, le=2200)
    doi: str | None = Field(default=None, max_length=200)
    arxiv_id: str | None = Field(default=None, max_length=100)

    @field_validator("authors")
    @classmethod
    def _clean_authors(cls, value: list[str]) -> list[str]:
        return [author.strip() for author in value if author.strip()]


class DocumentVersionSummary(Contract):
    document_version_id: str
    paper_id: str
    status: DocumentStatus
    sha256: str
    parser_version: str
    page_count: int | None = Field(default=None, ge=0)
    created_at: datetime


class PaperSummary(Contract):
    paper_id: str
    project_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    source_kind: str = "upload"
    versions: list[DocumentVersionSummary] = Field(default_factory=list)
    created_at: datetime


class UploadReceipt(Contract):
    """Returned immediately after upload: the work itself runs in a background run."""

    paper_id: str
    document_version_id: str
    ingestion_run_id: str
    status: DocumentStatus = "uploaded"
    duplicate_of_document_version_id: str | None = None

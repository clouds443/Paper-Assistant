"""Shared contract building blocks.

``Contract`` forbids unknown fields everywhere: a model that invents a field must
fail validation instead of silently passing (design section 6.2).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 200


class Contract(BaseModel):
    """Base class for every request/response/tool contract."""

    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        str_strip_whitespace=True,
    )


class ArtifactKind(StrEnum):
    """Kinds of stored artefacts (paths are derived from these, never free text)."""

    TRANSLATION_CHECKPOINT = "translation_checkpoint"
    TRANSLATION_MANIFEST = "translation_manifest"
    TRANSLATED_PDF = "translated_pdf"
    TRANSLATION_ALIGNMENT = "translation_alignment"
    OCR_PAGE_RESULT = "ocr_page_result"
    OCR_SOURCE_PDF = "ocr_source_pdf"
    OCR_SOURCE_MANIFEST = "ocr_source_manifest"
    OCR_SOURCE_REVISION = "ocr_source_revision"
    OCR_WORD_BOXES = "ocr_word_boxes"
    PDF_ORIGINAL = "pdf_original"
    PARSED_DOCUMENT = "parsed_document"
    PAPER_ANALYSIS_JSON = "paper_analysis_json"
    READING_NOTE_MD = "reading_note_md"
    REVIEW_DOCUMENT_JSON = "review_document_json"
    INDEX_MANIFEST = "index_manifest"
    DATASET_SNAPSHOT = "dataset_snapshot"
    PLOT_SPEC_JSON = "plot_spec_json"
    PLOT_SCRIPT = "plot_script"
    PLOT_DATA_MANIFEST = "plot_data_manifest"
    PLOT_PNG = "plot_png"
    PLOT_SVG = "plot_svg"
    REPORT_HTML = "report_html"
    REPORT_PDF = "report_pdf"
    BIBLIOGRAPHY_BIB = "bibliography_bib"
    BIBLIOGRAPHY_RIS = "bibliography_ris"
    EXPORT_BUNDLE = "export_bundle"
    KNOWLEDGE_GRAPH_JSON = "knowledge_graph_json"
    CITATION_CHAIN_JSON = "citation_chain_json"
    EXTERNAL_RESOURCES_JSON = "external_resources_json"
    RUN_STEP_RESULT = "run_step_result"


class ArtifactDescriptor(Contract):
    """A registered, resolvable artefact. Clients only ever see ``artifact_id``."""

    artifact_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    kind: ArtifactKind
    relative_key: str = Field(min_length=1, max_length=500)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    mime: str = Field(min_length=3, max_length=120)
    size_bytes: int = Field(ge=0)
    created_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class Page(Contract, Generic[T]):
    """Cursor pagination envelope used by list endpoints."""

    items: list[T]
    next_cursor: str | None = None
    total: int | None = Field(default=None, ge=0)


class PaginationParams(Contract):
    limit: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)
    cursor: str | None = Field(default=None, max_length=200)


def clamp_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_PAGE_SIZE
    return max(1, min(limit, MAX_PAGE_SIZE))

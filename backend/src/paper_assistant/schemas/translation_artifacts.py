"""Published translation receipts shared by the API and generated frontend client."""
from typing import Literal

from pydantic import Field

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.documents import BBox
from paper_assistant.schemas.reading_scope import FullDocument, ReadingScope


class ReviewPosition(Contract):
    page_index: int = Field(ge=0)
    bbox: BBox | None = None


class TranslationReviewItem(Contract):
    id: str
    block_id: str
    reason: str
    excerpt: str
    source: ReviewPosition | None = None
    targets: list[ReviewPosition] = Field(default_factory=list)


class TranslationPublication(Contract):
    project_id: str
    paper_id: str
    document_version_id: str
    target_language: str
    pdf_artifact_id: str
    alignment_artifact_id: str
    manifest_artifact_id: str | None = None
    run_id: str | None = None
    scope: ReadingScope = Field(default_factory=FullDocument)
    status: Literal["completed", "needs_review"] = "completed"
    review_items: list[TranslationReviewItem] = Field(default_factory=list)
    operation_id: str | None = None
    source_sha256: str | None = None
    parse_sha256: str | None = None
    manifest_sha256: str | None = None
    translations_sha256: str | None = None
    translation_revision: str | None = None
    renderer_revision: str | None = None


class TranslationCheckpoint(Contract):
    project_id: str
    paper_id: str
    document_version_id: str
    target_language: str
    run_id: str
    total_units: int = Field(ge=0)
    translated_units: int = Field(ge=0)
    pending_page_indices: list[int]
    reasons: list[str]
    stop_reason: str


class TranslationList(Contract):
    items: list[TranslationPublication]
    checkpoint: TranslationCheckpoint | None = None

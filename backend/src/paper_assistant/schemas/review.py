"""Multi-paper review contracts.

A review is an editable document: matrix, themes, evidence map, section blueprints,
drafted sections and a revision number. Every factual claim keeps evidence ids.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import Claim, ClaimParagraph, EvidenceRef

ComparabilityStatus = Literal["comparable", "not_comparable", "unknown"]


class PaperCard(Contract):
    """Per-paper structured card; the unit the matrix and themes are built from."""

    paper_id: str
    question: str | None = Field(default=None, max_length=1000)
    method: str | None = Field(default=None, max_length=1000)
    dataset: str | None = Field(default=None, max_length=500)
    metric: str | None = Field(default=None, max_length=200)
    headline_result: str | None = Field(default=None, max_length=500)
    limitations: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    field_evidence_ids: dict[str, list[str]] = Field(default_factory=dict)


class CardDraft(Contract):
    question: str | None = None
    method: str | None = None
    dataset: str | None = None
    metric: str | None = None
    headline_result: str | None = None
    limitations: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class MatrixRow(Contract):
    paper_id: str
    cells: dict[str, str] = Field(default_factory=dict)
    comparability: ComparabilityStatus = "unknown"
    group_key: str | None = None
    field_evidence_ids: dict[str, list[str]] = Field(default_factory=dict)


class ThemeDraft(Contract):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=1000)
    paper_ids: list[str] = Field(default_factory=list)


class SectionDraft(Contract):
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=6000)
    claims: list[Claim] = Field(default_factory=list)


class ReviewSection(Contract):
    title: str
    blueprint: list[str] = Field(default_factory=list)
    text: str
    claims: list[Claim] = Field(default_factory=list)
    paragraphs: list[ClaimParagraph] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ReviewDocument(Contract):
    review_id: str
    project_id: str
    topic: str
    corpus_snapshot_id: str | None = None
    revision: int = Field(ge=1)
    matrix: list[MatrixRow] = Field(default_factory=list)
    themes: list[str] = Field(default_factory=list)
    evidence_map: dict[str, list[str]] = Field(default_factory=dict)
    sections: list[ReviewSection] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _claims_have_evidence(self) -> ReviewDocument:
        for section in self.sections:
            for claim in section.claims:
                if claim.kind == "reported_fact" and not claim.evidence_ids:
                    raise ValueError(
                        f"reported fact in section {section.title!r} has no evidence ids"
                    )
        return self

    def claim_ids(self) -> list[str]:
        return [claim.id for section in self.sections for claim in section.claims]


class ReviewSelector(Contract):
    review_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=1)
    topic: str | None = Field(default=None, max_length=500)


class SelectedReview(Contract):
    review: ReviewDocument
    validated_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ReviewHistoryItem(Contract):
    review_id: str
    project_id: str
    topic: str
    revision: int
    corpus_snapshot_id: str | None
    created_at: datetime
    paper_count: int


class ReviewExportSelection(Contract):
    """Exact fields shared by API and skill; no pair retains legacy latest selection."""

    review_id: str | None = Field(default=None, min_length=1, max_length=64)
    review_revision: int | None = Field(default=None, ge=1)
    expected_review_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _paired_identity(self) -> ReviewExportSelection:
        if (self.review_id is None) != (self.review_revision is None):
            raise ValueError("review_id and review_revision must be supplied together")
        if self.expected_review_sha256 and self.review_id is None:
            raise ValueError("expected_review_sha256 requires exact review identity")
        return self

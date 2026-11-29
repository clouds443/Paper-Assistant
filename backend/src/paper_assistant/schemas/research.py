"""Research output contracts: grounded answers, screening, reading, translation.

Every factual field carries ``evidence_ids`` that must exist in the current corpus;
the schemas here define the shape, ``CitationService`` enforces existence.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, PrivateAttr, model_validator

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import Claim, ClaimParagraph, EvidenceExcerpt, EvidenceRef
from paper_assistant.schemas.translation_artifacts import TranslationReviewItem

Rating = Literal["high", "medium", "low", "insufficient_information"]
Verdict = Literal["prioritize", "background", "deprioritize", "insufficient_information"]


class GapCheck(Contract):
    """One proposed answer to an assigned gap, including the supporting verbatim excerpt."""

    gap: str = Field(min_length=1, max_length=1800)
    resolved: bool
    finding: str = Field(default="", max_length=2000)
    excerpts: list[EvidenceExcerpt] = Field(default_factory=list)


class GroundedAnswer(Contract):
    """An answer that is only allowed to say what the retrieved text supports."""

    _generation_diagnostics: list[dict[str, object]] = PrivateAttr(default_factory=list)

    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1, max_length=8000)
    claims: list[Claim] = Field(default_factory=list)
    paragraphs: list[ClaimParagraph] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    # Server-generated native source locators. These include the retrieval candidates
    # and the exact reopened windows shown to the model when checking missing evidence.
    retrieved_source_ids: list[str] = Field(default_factory=list)
    reviewed_source_ids: list[str] = Field(default_factory=list)
    corpus_snapshot_id: str | None = None
    scope_paper_ids: list[str] = Field(default_factory=list)
    insufficient: bool = False
    missing_information: list[str] = Field(default_factory=list)
    checks: list[GapCheck] = Field(default_factory=list, max_length=4)
    warnings: list[str] = Field(default_factory=list)
    generated_by: str = "model"
    usage: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_shape(self) -> GroundedAnswer:
        if not self.insufficient and not self.evidence:
            raise ValueError("a non-insufficient answer requires at least one evidence ref")
        return self


class ScreeningDimension(Contract):
    name: Literal[
        "topic_relevance",
        "problem_clarity",
        "experimental_support",
        "reproducibility",
        "sections_worth_reading",
        "obvious_gaps",
    ]
    rating: Rating
    reason: str = Field(min_length=1, max_length=1000)
    evidence_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _rating_needs_evidence(self) -> ScreeningDimension:
        if self.rating in {"high", "medium", "low"} and not self.evidence_ids:
            raise ValueError("a graded screening dimension requires evidence")
        return self


class ScreeningReport(Contract):
    paper_id: str
    research_topic: str | None = None
    verdict: Verdict = "insufficient_information"
    summary: str = Field(min_length=1, max_length=4000)
    dimensions: list[ScreeningDimension] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)


class PaperAnalysis(Contract):
    """Document-level analysis; the caller fills coverage and evidence."""

    paper_id: str
    document_version_id: str
    summary: str = Field(min_length=1, max_length=8000)
    paragraphs: list[ClaimParagraph] = Field(default_factory=list)
    research_question: str | None = Field(default=None, max_length=2000)
    contributions: list[Claim] = Field(default_factory=list)
    method_components: list[Claim] = Field(default_factory=list)
    experimental_findings: list[Claim] = Field(default_factory=list)
    author_limitations: list[Claim] = Field(default_factory=list)
    analyst_observations: list[Claim] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    coverage: dict[str, str] = Field(default_factory=dict)
    # E03: structured coverage; the legacy ``coverage`` dict stays for old artifacts.
    coverage_details: ReadingCoverage | None = None
    # Older artifacts predate this signal and retain their original interpretation.
    synthesis_completed: bool | None = None
    schema_version: Literal["1.0"] = "1.0"
    usage: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _facts_need_evidence(self) -> PaperAnalysis:
        for claim in self._all_claims():
            if claim.kind == "reported_fact" and not claim.evidence_ids:
                raise ValueError(
                    "reported_fact claims in a paper analysis require evidence ids"
                )
        return self

    def _all_claims(self) -> list[Claim]:
        return [
            *self.contributions,
            *self.method_components,
            *self.experimental_findings,
            *self.author_limitations,
            *self.analyst_observations,
        ]


class TermEntry(Contract):
    source: str = Field(min_length=1, max_length=200)
    target: str = Field(min_length=1, max_length=200)


class AlignedSegment(Contract):
    block_id: str
    page_index: int = Field(ge=0)
    original: str = Field(min_length=1)
    translated: str = Field(min_length=1)
    section_path: list[str] = Field(default_factory=list)


class AlignedTranslation(Contract):
    operation_id: str | None = None
    manifest_artifact_id: str | None = None
    pdf_artifact_id: str | None = None
    alignment_artifact_id: str | None = None
    review_items: list[TranslationReviewItem] = Field(default_factory=list)
    coverage: dict[str, int | str] = Field(default_factory=dict)
    paper_id: str
    document_version_id: str
    target_language: str = Field(min_length=2, max_length=32)
    segments: list[AlignedSegment] = Field(default_factory=list)
    glossary: list[TermEntry] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)


class ReadingRange(Contract):
    section_path: str
    block_id: str
    page_index: int
    start_char: int
    end_char: int
    raw_start_char: int | None = None
    raw_end_char: int | None = None
    reason: str | None = None


class SectionProgress(Contract):
    section_path: str
    processed_chars: int
    total_chars: int


class ReadingCoverage(Contract):
    reading_mode: Literal["quick", "full_document"] = "quick"
    manifest_id: str | None = None
    document_total_chars: int = 0
    excluded_counts: dict[str, int] = Field(default_factory=dict)
    excluded_ranges: list[ReadingRange] = Field(default_factory=list)
    uncertain_classification: list[str] = Field(default_factory=list)
    pending_ranges: list[ReadingRange] = Field(default_factory=list)
    failed_ranges: list[ReadingRange] = Field(default_factory=list)
    section_progress: list[SectionProgress] = Field(default_factory=list)
    completed_batches: int = 0
    total_batches: int = 0
    pending_batches: int = 0
    failed_batches: int = 0
    current_round: int = 1
    calls_used: int = 0
    call_limit: int = 0
    next_batch: dict[str, str] | None = None
    synthesis_status: Literal["pending", "completed", "failed"] = "pending"
    total_sections: int = Field(ge=0)
    processed_sections: int = Field(ge=0)
    skipped_sections: list[str] = Field(default_factory=list)
    coverage_ratio: float = Field(ge=0, le=1)
    # E03 additions: sections only partially read, character-level coverage and why it stopped.
    partial_sections: list[str] = Field(default_factory=list)
    total_source_chars: int = Field(default=0, ge=0)
    processed_source_chars: int = Field(default=0, ge=0)
    source_char_ratio: float = Field(default=0.0, ge=0, le=1)
    planned_sections: int | None = Field(default=None, ge=0)
    planned_source_chars: int | None = Field(default=None, ge=0)
    total_source_blocks: int | None = Field(default=None, ge=0)
    processed_source_blocks: int | None = Field(default=None, ge=0)
    stop_reason: Literal[
        "completed", "section_limit", "token_budget", "call_budget", "no_sections", "error", "pending", "running", "cancelled"
    ] = "completed"

    @model_validator(mode="after")
    def _ratio_matches(self) -> ReadingCoverage:
        expected = (
            0.0
            if self.total_sections == 0
            else round(self.processed_sections / self.total_sections, 4)
        )
        if abs(expected - self.coverage_ratio) > 0.001:
            raise ValueError("coverage_ratio must equal processed/total sections")
        return self

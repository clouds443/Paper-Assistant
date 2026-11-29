"""Citation navigation domain views; offsets use Unicode code points [start, end)."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, model_validator

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.papers import DocumentVersionSummary

ExactText = Annotated[str, StringConstraints(strip_whitespace=False)]
SnapshotStatus = Literal["building", "ready", "partial", "failed", "unsupported"]
MappingStatus = Literal["resolved", "ambiguous", "unresolved"]
MatchStatus = Literal["matched", "ambiguous", "not_found", "rejected"]
LocationStatus = Literal["pending", "ready", "failed", "stale", "not_found"]


class CitationSpan(Contract):
    page_index: int = Field(ge=0)
    block_id: str = Field(min_length=1)
    start_char: int = Field(ge=0)
    end_char: int = Field(ge=1)
    quote: ExactText = Field(min_length=1)

    @model_validator(mode="after")
    def validate_interval(self) -> CitationSpan:
        if self.end_char <= self.start_char:
            raise ValueError("end_char must be greater than start_char")
        if len(self.quote) != self.end_char - self.start_char:
            raise ValueError("quote length must equal Unicode code-point interval")
        return self


class CitationRect(Contract):
    x0: float
    y0: float
    x1: float
    y1: float

    @model_validator(mode="after")
    def validate_rectangle(self) -> CitationRect:
        if self.x1 <= self.x0 or self.y1 <= self.y0:
            raise ValueError("rectangle must have positive area")
        return self


class CitationPageGeometry(Contract):
    page_index: int = Field(ge=0)
    rects: list[CitationRect] = Field(default_factory=list)
    coordinate_space: Literal["pdf_points_top_left", "normalized_top_left"] = "pdf_points_top_left"
    geometry_version: str = "1"
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    rotation: Literal[0, 90, 180, 270] = 0
    crop_box: CitationRect | None = None


class ReferenceEntryView(Contract):
    id: str
    snapshot_id: str
    bibliography_scope: str = "main"
    ordinal: int = Field(ge=0)
    label: str | None = None
    raw_text: ExactText
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    year_suffix: str | None = None
    venue: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    url: str | None = None
    source_spans: list[CitationSpan] = Field(default_factory=list)
    parse_status: Literal["parsed", "partial", "failed", "unparsed"] = "unparsed"
    field_provenance: dict[str, str] = Field(default_factory=dict)


class CitationMentionView(Contract):
    id: str
    snapshot_id: str
    marker_text: ExactText
    citation_style: str
    source_spans: list[CitationSpan]
    context_spans: list[CitationSpan] = Field(default_factory=list)
    section_path: list[str] = Field(default_factory=list)
    page_rects: list[CitationPageGeometry] = Field(default_factory=list)
    detection_status: Literal["detected", "ambiguous", "unsupported"] = "detected"
    detection_method: str
    diagnostics: list[str] = Field(default_factory=list)


class CitationLinkView(Contract):
    id: str
    mention_id: str
    target_ordinal: int = Field(ge=0)
    raw_target_token: ExactText
    reference_entry_id: str | None = None
    mapping_status: MappingStatus
    mapping_method: str
    candidate_reference_ids: list[str] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)
    mapping_revision: int = Field(default=0, ge=0)


class ReferenceMatchView(Contract):
    id: str
    reference_entry_id: str
    project_id: str
    target_paper_id: str | None = None
    match_status: MatchStatus
    match_method: str
    ranking_score: float | None = None
    match_evidence: dict[str, Any] = Field(default_factory=dict)
    candidate_papers: list[dict[str, Any]] = Field(default_factory=list)
    library_revision: int = Field(default=0, ge=0)
    revision: int = Field(default=0, ge=0)


class CitationTargetLocationView(Contract):
    id: str
    citation_link_id: str
    target_paper_id: str
    target_document_version_id: str
    target_parsed_artifact_id: str | None = None
    source_context_hash: str
    resolver_version: str
    retrieval_index_id: str | None = None
    location_kind: Literal["explicit", "recommended", "full_document"]
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)
    candidate_locations: list[dict[str, Any]] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)
    status: LocationStatus


class CitationSnapshotView(Contract):
    id: str
    project_id: str
    paper_id: str
    document_version_id: str
    parsed_artifact_id: str
    parsed_artifact_sha256: str
    extractor_version: str
    configuration_hash: str
    status: SnapshotStatus
    diagnostics: list[str] = Field(default_factory=list)
    created_at: datetime
    published_at: datetime | None = None


class CitationPageResponse(Contract):
    paper_id: str
    document_version_id: str
    snapshot_id: str | None = None
    snapshot_status: SnapshotStatus | Literal["not_ready"]
    mentions: list[CitationMentionView] = Field(default_factory=list)
    next_cursor: str | None = None
    truncated: bool = False
    diagnostics: list[str] = Field(default_factory=list)


class CitationReferenceResponse(Contract):
    snapshot_id: str
    items: list[ReferenceEntryView]
    next_cursor: str | None = None
    truncated: bool = False


class CitationLinkDetail(Contract):
    link: CitationLinkView
    reference: ReferenceEntryView | None = None
    match: ReferenceMatchView | None = None
    locations: list[CitationTargetLocationView] = Field(default_factory=list)


class CitationMentionDetail(Contract):
    source: CitationSnapshotView
    mention: CitationMentionView
    links: list[CitationLinkDetail]
    actions: list[str] = Field(default_factory=list)
    pending_review_count: int = Field(default=0, ge=0)


class CitationGraphNode(Contract):
    id: str
    kind: Literal["paper", "external_reference"]
    title: str
    paper_id: str | None = None
    reference_entry_id: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None


class CitationGraphReference(Contract):
    label: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    raw_text: ExactText
    mention_ids: list[str] = Field(default_factory=list)


class CitationGraphEdge(Contract):
    id: str
    source: str
    target: str
    mention_ids: list[str] = Field(default_factory=list)
    reference_entry_ids: list[str] = Field(default_factory=list)
    bibliography: dict[str, CitationGraphReference] = Field(default_factory=dict)
    count: int = Field(default=1, ge=1)


class CitationGraphResponse(Contract):
    nodes: list[CitationGraphNode]
    edges: list[CitationGraphEdge]
    truncated: bool = False
    diagnostics: list[str] = Field(default_factory=list)


class CitationCorrection(Contract):
    snapshot_id: str
    target_id: str
    correction_kind: Literal["mapping", "reference", "match", "location"]
    revision: int = Field(ge=0)
    before: dict[str, Any] = Field(default_factory=dict)
    after: dict[str, Any]
    reason: str | None = None


class CitationJobReceipt(Contract):
    run_id: str
    location: str
    status: Literal["queued", "running"] = "queued"


class PaperMatchCandidate(Contract):
    paper_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    score: float
    reasons: list[str] = Field(default_factory=list)
    versions: list[DocumentVersionSummary] = Field(default_factory=list)


class CitationMatchCorrection(Contract):
    target_paper_id: str | None = None
    decision: Literal["confirm", "reject", "clear"]
    revision: int = Field(ge=0)
    reason: str | None = None


class CitationReviewView(Contract):
    id: str
    snapshot_id: str
    reference_entry_id: str | None = None
    citation_link_id: str | None = None
    correction_kind: str
    before: dict[str, Any]
    after: dict[str, Any]
    revision: int = Field(ge=0)
    status: Literal["needs_review", "resolved", "dismissed"]
    source_fingerprint: str


class CitationReviewPage(Contract):
    snapshot_id: str
    items: list[CitationReviewView]
    next_cursor: str | None = None


class CitationMappingCandidate(Contract):
    link: CitationLinkView
    mention_id: str
    marker_text: ExactText
    source_spans: list[CitationSpan]
    context_spans: list[CitationSpan]


class CitationMappingCandidatePage(Contract):
    snapshot_id: str
    items: list[CitationMappingCandidate]
    next_cursor: str | None = None


class CitationMatchReviewRequest(Contract):
    kind: Literal["match"]
    reference_entry_id: str = Field(min_length=1, max_length=64)
    target_paper_id: str | None = None
    decision: Literal["confirm", "reject", "clear"]
    match_revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=1000)


class CitationMappingCorrection(Contract):
    snapshot_id: str = Field(min_length=1,max_length=64)
    reference_entry_id: str | None = None
    decision: Literal["confirm","unresolved","clear"]
    revision: int = Field(ge=0)
    reason: str = Field(min_length=1,max_length=1000)

    @model_validator(mode="after")
    def correct_shape(self) -> CitationMappingCorrection:
        if (self.decision == "confirm") != (self.reference_entry_id is not None):
            raise ValueError("only confirmation requires a reference entry")
        return self


class CitationDismissReviewRequest(Contract):
    kind: Literal["dismiss"]
    reason: str = Field(min_length=1, max_length=1000)


class CitationMappingReviewRequest(Contract):
    kind: Literal["mapping"]
    link_id: str = Field(min_length=1,max_length=64)
    reference_entry_id: str | None = None
    decision: Literal["confirm","unresolved","clear"]
    mapping_revision: int = Field(ge=0)
    reason: str = Field(min_length=1,max_length=1000)

    @model_validator(mode="after")
    def correct_shape(self) -> CitationMappingReviewRequest:
        if (self.decision == "confirm") != (self.reference_entry_id is not None):
            raise ValueError("only confirmation requires a reference entry")
        return self


class CitationReviewResolution(Contract):
    snapshot_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=0)
    request: Annotated[CitationMatchReviewRequest | CitationMappingReviewRequest | CitationDismissReviewRequest,
                       Field(discriminator="kind")]


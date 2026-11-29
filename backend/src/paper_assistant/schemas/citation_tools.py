"""Typed citation tool operations, independent of the text-model provider."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from paper_assistant.schemas.citations import (
    CitationGraphResponse,
    CitationMentionDetail,
    CitationMentionView,
    CitationSnapshotView,
    CitationTargetLocationView,
    PaperMatchCandidate,
)
from paper_assistant.schemas.common import Contract


class CitationSpanSelector(Contract):
    block_id: str = Field(min_length=1, max_length=64)
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)

    @model_validator(mode="after")
    def forward_interval(self) -> CitationSpanSelector:
        if self.end_char <= self.start_char:
            raise ValueError("citation span must be nonempty and forward")
        return self


class MentionSelector(Contract):
    kind: Literal["mention"]
    mention_id: str = Field(min_length=1, max_length=64)


class SpanSelector(Contract):
    kind: Literal["span"]
    spans: list[CitationSpanSelector] = Field(min_length=1, max_length=8)


Selector = Annotated[MentionSelector | SpanSelector, Field(discriminator="kind")]


class CitationListRequest(Contract):
    operation: Literal["list"]
    page_index: int | None = Field(default=None, ge=0)
    limit: int = Field(default=20, ge=1, le=50)
    cursor: str | None = Field(default=None, max_length=2048)


class CitationResolveRequest(Contract):
    operation: Literal["resolve"]
    selector: Selector
    include_paragraph: bool = False


class CitationSearchRequest(Contract):
    operation: Literal["search"]
    reference_entry_id: str = Field(min_length=1, max_length=64)
    query: str | None = Field(default=None, min_length=1, max_length=200)
    limit: int = Field(default=10, ge=1, le=20)


class CitationLocateRequest(Contract):
    operation: Literal["locate"]
    link_id: str = Field(min_length=1, max_length=64)
    target_paper_id: str = Field(min_length=1, max_length=64)
    target_document_version_id: str = Field(min_length=1, max_length=64)
    max_candidates: int = Field(default=3, ge=1, le=3)


class CitationTraverseRequest(Contract):
    operation: Literal["traverse"]
    depth: int = Field(default=1, ge=1, le=2)
    max_papers: int = Field(default=10, ge=1, le=20)
    max_edges: int = Field(default=30, ge=1, le=50)


Request = Annotated[
    CitationListRequest | CitationResolveRequest | CitationSearchRequest
    | CitationLocateRequest | CitationTraverseRequest,
    Field(discriminator="operation"),
]


class CitationChainInput(Contract):
    paper_id: str = Field(min_length=1, max_length=64)
    document_version_id: str = Field(min_length=1, max_length=64)
    snapshot_id: str = Field(min_length=1, max_length=64)
    request: Request

class CitationNavigationRecipe(CitationChainInput):
    version: Literal["1"]
    follow_mode: Literal["selected_only", "project_citations"] = "selected_only"




class CitationChainResult(Contract):
    schema_version: Literal["1"] = "1"
    operation: str
    source: CitationSnapshotView
    business_status: Literal["ready", "ambiguous", "not_found", "requires_scope_extension"] = "ready"
    mentions: list[CitationMentionView] = Field(default_factory=list)
    detail: CitationMentionDetail | None = None
    candidates: list[PaperMatchCandidate] = Field(default_factory=list)
    locations: list[CitationTargetLocationView] = Field(default_factory=list)
    network: CitationGraphResponse | None = None
    selected_link_id: str | None = None
    selected_target_paper_id: str | None = None
    selected_target_document_version_id: str | None = None
    next_cursor: str | None = None
    truncated: bool = False
    limitations: list[str] = Field(default_factory=list)


class RunCitationSnapshot(Contract):
    project_id: str
    run_id: str
    step_id: str
    attempt: int = Field(ge=1)
    result_ref: str
    artifact_id: str
    result: CitationChainResult
    warnings: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)

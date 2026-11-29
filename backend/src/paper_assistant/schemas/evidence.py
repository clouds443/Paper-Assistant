"""Evidence and tool-result contracts.

These are the schemas that keep answers traceable. Business rules enforced here
are structural; whether a reference really exists in the frozen corpus is
checked later by ``CitationService`` against the database (T08).
"""

from __future__ import annotations

from typing import Annotated, Generic, Literal, TypeVar

from pydantic import Field, StringConstraints, model_validator

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.documents import BBox

SourceLevel = Literal["full_text", "abstract", "metadata", "user_data"]
SupportStatus = Literal["supports", "partial", "contradicts", "unverified"]
ClaimKind = Literal["reported_fact", "interpretation", "hypothesis"]
ClaimSupport = Literal["supported", "partial", "unsupported", "conflicting"]

T = TypeVar("T")


class TableLocator(Contract):
    """Labels read at a native PDF location, in top-left page points."""

    precision: Literal["cell", "caption", "table", "page"]
    table_label: str = ""
    caption: str = ""
    row_label: str = ""
    column_path: list[str] = Field(default_factory=list)
    column_headers: list[str] = Field(default_factory=list)
    value: str = ""
    unit: str = ""
    footnotes: list[str] = Field(default_factory=list)
    table_bbox: BBox | None = None


class EquationLocator(Contract):
    """Numbered display from the original PDF, with a conservative transcription."""

    label: str = Field(pattern=r"^\d+(?:\.\d+)*[a-z]?$")
    precision: Literal["expression", "region"]
    latex: str = Field(default="", max_length=4000)
    context_block_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_expression(self) -> EquationLocator:
        if bool(self.latex) != (self.precision == "expression"):
            raise ValueError("only an expression locator carries a complete transcription")
        return self


class EvidenceRef(Contract):
    """A verifiable pointer into one document version.

    Invariants:
    * ``full_text`` requires a document version, page index and block id;
    * ``abstract``/``metadata`` must NOT carry PDF coordinates, because a
      page/block there would be fabricated;
    * when a character span is given it must be forward and inside the block.
    """

    evidence_id: str = Field(min_length=1, max_length=128)
    source_id: str = Field(min_length=1, max_length=64)
    source_level: SourceLevel
    document_version_id: str | None = None
    page_index: int | None = Field(default=None, ge=0)
    block_id: str | None = Field(default=None, max_length=64)
    start_char: int | None = Field(default=None, ge=0)
    end_char: int | None = Field(default=None, ge=0)
    # Quotes are exact original character spans, including boundary whitespace.
    quote: Annotated[str, StringConstraints(strip_whitespace=False)] = Field(
        max_length=2000
    )
    support_status: SupportStatus
    publication_id: str | None = Field(default=None, min_length=1, max_length=64)
    revision_artifact_id: str | None = Field(default=None, min_length=1, max_length=64)
    bbox: BBox | None = None
    table_locator: TableLocator | None = None
    equation_locator: EquationLocator | None = None

    @model_validator(mode="after")
    def _check_span(self) -> EvidenceRef:
        if (self.start_char is None) != (self.end_char is None):
            raise ValueError("start_char and end_char must be provided together")
        if (
            self.start_char is not None
            and self.end_char is not None
            and self.end_char <= self.start_char
        ):
            raise ValueError("end_char must be greater than start_char")
        return self

    @model_validator(mode="after")
    def _check_locator(self) -> EvidenceRef:
        if self.equation_locator is not None:
            if (self.source_level != "full_text" or self.bbox is None
                    or self.table_locator is not None or self.publication_id is not None
                    or self.start_char is None):
                raise ValueError("an equation requires a native PDF box and frozen anchor span")
            if self.equation_locator.precision == "region" and self.support_status != "unverified":
                raise ValueError("an untranscribed equation region is unverified")
        page_only = self.table_locator is not None and self.table_locator.precision == "page"
        if not self.quote and not page_only:
            raise ValueError("a readable evidence span requires a quote")
        if self.table_locator is not None:
            if self.source_level != "full_text":
                raise ValueError("a table locator requires the original PDF")
            if page_only:
                if self.support_status != "unverified" or self.block_id or self.bbox or self.quote:
                    raise ValueError("an unreadable page has no verified text or coordinates")
            elif self.bbox is None:
                raise ValueError("a table or cell location requires PDF coordinates")
        if (self.publication_id is None) != (self.revision_artifact_id is None):
            raise ValueError("publication_id and revision_artifact_id must be provided together")
        if self.publication_id is not None and self.bbox is None:
            raise ValueError("publication evidence requires a bbox")
        if self.source_level == "full_text":
            if self.document_version_id is None:
                raise ValueError("full_text evidence requires document_version_id")
            if self.page_index is None:
                raise ValueError("full_text evidence requires page_index")
            if self.block_id is None and not page_only:
                raise ValueError("full_text evidence requires block_id")
        else:
            if any(locator is not None for locator in (
                self.page_index, self.block_id, self.publication_id, self.bbox,
            )):
                raise ValueError(
                    f"{self.source_level} evidence must not carry PDF page/block locators"
                )
        return self


class EvidenceExcerpt(Contract):
    evidence_id: str = Field(min_length=1, max_length=128)
    quote: Annotated[str, StringConstraints(strip_whitespace=False)] = Field(min_length=1, max_length=2000)


class KeyQuote(EvidenceExcerpt):
    """Verbatim excerpt, at a Unicode code-point offset within the linked evidence."""

    start_in_quote: int = Field(ge=0)


class Claim(Contract):
    """A single statement plus how well the evidence supports it."""

    id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=4000)
    kind: ClaimKind
    evidence_ids: list[str] = Field(default_factory=list)
    key_quotes: list[KeyQuote] = Field(default_factory=list)
    support_status: ClaimSupport
    limitations: list[str] = Field(default_factory=list)
    # E04: the setting this claim is limited to (environment, dataset, condition). Empty for
    # older artifacts and for claims that genuinely apply to the whole paper.
    scope: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def _check_support(self) -> Claim:
        if self.support_status == "supported" and not self.evidence_ids:
            raise ValueError("supported claims require at least one evidence id")
        # A fact without evidence may only be kept as an unsupported draft.
        if (
            self.kind == "reported_fact"
            and not self.evidence_ids
            and self.support_status in {"supported", "partial"}
        ):
            raise ValueError(
                "reported_fact without evidence must be unsupported (draft), "
                "not claimed as supported"
            )
        return self


class ClaimParagraph(Contract):
    """Server-produced prose with an explicit link to the validated claims."""

    text: str
    claim_ids: list[str] = Field(min_length=1)
    kind: ClaimKind
    support_status: ClaimSupport


class ToolFailure(Contract):
    code: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=2000)
    retryable: bool = False


class ToolResult(Contract, Generic[T]):
    """Uniform wrapper for every tool/service result.

    ``ok`` accepts ``data``; ``partial`` requires ``data`` and at least one
    warning; ``error`` requires ``error`` and no ``data``.
    """

    status: Literal["ok", "partial", "error"]
    data: T | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    artifact_ids: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: ToolFailure | None = None

    @model_validator(mode="after")
    def _check_status_shape(self) -> ToolResult[T]:
        if self.status == "error":
            if self.error is None:
                raise ValueError("error results require an error payload")
            if self.data is not None:
                raise ValueError("error results must not carry data")
        else:
            if self.error is not None:
                raise ValueError(f"{self.status} results must not carry an error payload")
        if self.status == "partial" and not self.warnings:
            raise ValueError("partial results must explain what is missing in warnings")
        return self


class ValidationReport(Contract):
    """Outcome of checking claims against the frozen corpus (T08)."""

    total_claims: int = Field(ge=0)
    supported: int = Field(ge=0)
    unsupported: int = Field(ge=0)
    partial: int = Field(default=0, ge=0)
    observations: int = Field(default=0, ge=0)
    invalid_evidence_ids: list[str] = Field(default_factory=list)
    cross_corpus_evidence_ids: list[str] = Field(default_factory=list)
    findings: list[str] = Field(default_factory=list)

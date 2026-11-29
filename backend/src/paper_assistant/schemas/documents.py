"""Contracts for parsed PDF content.

Coordinates are PDF points with the **top-left** origin, matching the coordinate
system a browser PDF viewer uses after applying the page transform.
"""

from __future__ import annotations

from itertools import pairwise
from typing import Literal

from pydantic import Field, model_validator

from paper_assistant.schemas.common import Contract

# Default for hand-built/synthetic documents only; the live value is reported by
# ``PdfParser.parser_version`` (1.1.6 since whole-expression formula protection).
PARSER_VERSION = "1.0.0"

BlockKind = Literal["text", "heading", "caption", "figure", "table", "formula", "list"]
ParsedStatus = Literal["parsed", "needs_ocr", "partial"]
ReadingOrderRisk = Literal["low", "medium", "high"]


class BBox(Contract):
    """Axis-aligned box in page points, origin at the top-left corner."""

    x0: float = Field(ge=0)
    y0: float = Field(ge=0)
    x1: float = Field(ge=0)
    y1: float = Field(ge=0)

    @model_validator(mode="after")
    def _check_order(self) -> BBox:
        if self.x1 <= self.x0 or self.y1 <= self.y0:
            raise ValueError("bbox must have positive width and height")
        return self

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0


class InlineFormula(Contract):
    """Original PDF math span; never a guessed LaTeX reconstruction."""
    formula_id: str = Field(min_length=1, max_length=64)
    label: int = Field(ge=1)
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    source_text: str
    bbox: BBox

    @model_validator(mode="after")
    def ordered(self) -> InlineFormula:
        if self.end_char <= self.start_char:
            raise ValueError("formula character range must be positive")
        return self


class ParsedBlock(Contract):
    """A reading-order unit: paragraph, heading, caption, table or figure area."""

    block_id: str = Field(min_length=1, max_length=64)
    page_index: int = Field(ge=0)
    kind: BlockKind
    text: str = ""
    raw_text: str = ""
    bbox: BBox
    reading_order: int = Field(ge=0)
    heading_level: int | None = Field(default=None, ge=1, le=6)
    section_path: list[str] = Field(default_factory=list)
    # Maps each character of ``text`` back to an index in ``raw_text``; only
    # present when normalisation changed the string.
    raw_to_normalized: list[int] | None = None
    formulas: list[InlineFormula] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_heading(self) -> ParsedBlock:
        if self.kind == "heading" and self.heading_level is None:
            raise ValueError("heading blocks require heading_level")
        if self.kind != "heading" and self.heading_level is not None:
            raise ValueError("only heading blocks carry heading_level")
        if len({f.formula_id for f in self.formulas}) != len(self.formulas):
            raise ValueError("formula IDs must be unique within the block")
        if len({f.label for f in self.formulas}) != len(self.formulas):
            raise ValueError("formula labels must be unique within the block")
        if any(f.end_char > len(self.text) for f in self.formulas):
            raise ValueError("formula character range exceeds the source block")
        if any(f.source_text != self.text[f.start_char:f.end_char] for f in self.formulas):
            raise ValueError("formula source text does not match the character range")
        ordered = sorted(self.formulas, key=lambda f:f.start_char)
        if any(left.end_char > right.start_char for left,right in pairwise(ordered)):
            raise ValueError("formula character ranges overlap")
        return self


class PageDiagnostics(Contract):
    page_index: int = Field(ge=0)
    char_count: int = Field(ge=0)
    text_coverage: float = Field(ge=0, le=1)
    reading_order_risk: ReadingOrderRisk
    column_count: int = Field(ge=1)
    table_parse_status: Literal["none", "detected", "unparsed"] = "none"
    has_images: bool = False
    notes: list[str] = Field(default_factory=list)


class ParsedPage(Contract):
    page_index: int = Field(ge=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    rotation: int = 0
    # True when /CropBox differs from /MediaBox: glyph boxes are reported in the
    # media box while pdfium renders the visible crop box, so crops would shift.
    cropped: bool = False
    block_ids: list[str] = Field(default_factory=list)
    diagnostics: PageDiagnostics


class SectionNode(Contract):
    title: str = Field(min_length=1)
    level: int = Field(ge=1, le=6)
    page_index: int = Field(ge=0)
    block_id: str
    children: list[SectionNode] = Field(default_factory=list)


class DocumentQuality(Contract):
    status: ParsedStatus
    page_count: int = Field(ge=0)
    text_pages: int = Field(ge=0)
    empty_pages: list[int] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ParsedDocument(Contract):
    document_version_id: str = Field(min_length=1)
    parser_version: str = PARSER_VERSION
    pages: list[ParsedPage]
    blocks: list[ParsedBlock]
    sections: list[SectionNode]
    quality: DocumentQuality
    metadata: dict[str, str] = Field(default_factory=dict)
    # Additive OCR provenance. Both default to "no OCR"; the canonical parse
    # payload drops them at their defaults so a legacy parsed document keeps the
    # exact same hash and its paid translation checkpoints stay reusable.
    ocr_pages: list[int] = Field(default_factory=list)
    ocr_engine: str | None = None

    def block(self, block_id: str) -> ParsedBlock | None:
        for block in self.blocks:
            if block.block_id == block_id:
                return block
        return None

    def blocks_for_page(self, page_index: int) -> list[ParsedBlock]:
        return [block for block in self.blocks if block.page_index == page_index]


class PaperContentResponse(Contract):
    """Structured content for one page (or the first page) of a parsed paper."""

    paper_id: str
    document_version_id: str
    status: str
    page_index: int | None = None
    page_count: int | None = None
    blocks: list[ParsedBlock] = Field(default_factory=list)
    sections: list[SectionNode] = Field(default_factory=list)
    pages: list[ParsedPage] = Field(default_factory=list)
    quality: DocumentQuality | None = None
    truncated: bool = False


SectionNode.model_rebuild()

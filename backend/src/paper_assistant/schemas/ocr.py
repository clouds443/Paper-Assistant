"""Contracts for the local OCR pipeline.

These types are the only shape the application accepts from an OCR engine. The
engine's native JSON never reaches business code: the adapter validates it here,
so an out-of-page box, a missing page number or a fabricated confidence score
fails closed instead of producing misplaced highlights.

Coordinate space: source page points with the origin at the **top-left** of the
MediaBox, matching :class:`paper_assistant.schemas.documents.BBox`. Every result
echoes the source hash and page index it belongs to, and the geometry that was
used to produce it, so a mismatched page can never be attributed to a paper.
"""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import Field, model_validator

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.documents import BBox

COORDINATE_SPACE_REVISION = "source-top-v1"

RegionKind = Literal["text", "title", "heading", "caption", "table", "figure", "footnote", "list", "formula", "other"]
RegionOrigin = Literal["native", "ocr"]
PageQuality = Literal["ok", "low_text", "empty", "failed"]
VerificationStatus = Literal["unverified", "verified", "rejected"]


class Point(Contract):
    """One vertex of a recognized region, in source page points."""

    x: float
    y: float

    @model_validator(mode="after")
    def _finite(self) -> Point:
        if not math.isfinite(self.x) or not math.isfinite(self.y):
            raise ValueError("point coordinates must be finite")
        return self


class PageGeometry(Contract):
    """The page box the engine saw, in source page points (top-left origin).

    ``rotation`` is the /Rotate value already applied by the application before
    rendering; the engine never rotates pages itself.
    """

    media_width: float = Field(gt=0)
    media_height: float = Field(gt=0)
    visible_x0: float = Field(ge=0)
    visible_y0: float = Field(ge=0)
    visible_width: float = Field(gt=0)
    visible_height: float = Field(gt=0)
    rotation: Literal[0, 90, 180, 270] = 0

    def contains(self, box: BBox, *, tolerance: float = 0.5) -> bool:
        return (
            box.x0 >= self.visible_x0 - tolerance
            and box.y0 >= self.visible_y0 - tolerance
            and box.x1 <= self.visible_x0 + self.visible_width + tolerance
            and box.y1 <= self.visible_y0 + self.visible_height + tolerance
        )


class OCRRegion(Contract):
    """A recognized text region with its source geometry."""

    region_id: str = Field(min_length=1)
    kind: RegionKind
    reading_order: int = Field(ge=0)
    raw_text: str
    normalized_text: str
    normalization_map: list[int] | None = None
    source_polygon: list[Point] = Field(min_length=4)
    source_bbox: BBox
    recognition_score: float | None = Field(default=None, ge=0, le=1)
    quality_flags: list[str] = Field(default_factory=list)
    origin: RegionOrigin = "ocr"

    @model_validator(mode="after")
    def _map_matches_text(self) -> OCRRegion:
        if self.normalization_map is not None and len(self.normalization_map) != len(self.normalized_text):
            raise ValueError("normalization_map must have one entry per normalized character")
        return self


class OCRFormulaRegion(Contract):
    """Formula geometry kept apart from text: the original crop stays canonical.

    ``candidate_latex`` is a candidate transcription only. It is never written into
    the searchable text or used as a source for editing the formula image.
    """

    region_id: str = Field(min_length=1)
    source_polygon: list[Point] = Field(min_length=4)
    source_bbox: BBox
    crop_artifact_id: str | None = None
    candidate_latex: str | None = None
    recognition_score: float | None = Field(default=None, ge=0, le=1)
    verification_status: VerificationStatus = "unverified"


class OCRPageResult(Contract):
    """Everything one OCR request produced for one page."""

    source_sha256: str = Field(min_length=1)
    document_version_id: str = Field(min_length=1)
    page_index: int = Field(ge=0)
    engine_name: str = Field(min_length=1)
    engine_version: str = Field(min_length=1)
    model_hashes: dict[str, str] = Field(default_factory=dict)
    config_hash: str = Field(min_length=1)
    source_page_geometry: PageGeometry
    render_width_px: int = Field(gt=0)
    render_height_px: int = Field(gt=0)
    render_dpi: float = Field(gt=0)
    word_boxes_artifact_id: str | None = None
    transform_chain: list[str] = Field(default_factory=list)
    coordinate_space_revision: str = COORDINATE_SPACE_REVISION
    regions: list[OCRRegion] = Field(default_factory=list)
    formula_regions: list[OCRFormulaRegion] = Field(default_factory=list)
    page_quality: PageQuality = "ok"
    warnings: list[str] = Field(default_factory=list)
    raw_result_artifact_id: str | None = None

    @model_validator(mode="after")
    def _geometry_is_consistent(self) -> OCRPageResult:
        if self.coordinate_space_revision != COORDINATE_SPACE_REVISION:
            raise ValueError(f"unsupported coordinate space {self.coordinate_space_revision!r}")
        for region in self.regions:
            if not self.source_page_geometry.contains(region.source_bbox):
                raise ValueError(f"region {region.region_id} falls outside the visible page")
        for formula in self.formula_regions:
            if not self.source_page_geometry.contains(formula.source_bbox):
                raise ValueError(f"formula {formula.region_id} falls outside the visible page")
        orders = [region.reading_order for region in self.regions]
        if len(set(orders)) != len(orders):
            raise ValueError("reading_order must be unique per page")
        ids = [region.region_id for region in self.regions]
        if len(set(ids)) != len(ids):
            raise ValueError("region_id must be unique per page")
        return self


class OCRSubmitRequest(Contract):
    """Parameters frozen into a ``document.ocr`` run at submission time."""

    page_indexes: list[int] | None = None
    engine: str = "pp-ocrv5"
    render_dpi: float = Field(default=200.0, ge=72, le=400)
    word_boxes_artifact_id: str | None = None


class OCRPublicationResponse(Contract):
    """A validated, immutable PDF and its exact serialized source revision."""

    manifest_artifact_id: str
    pdf_artifact_id: str
    revision_artifact_id: str
    paper_id: str
    document_version_id: str
    source_sha256: str
    revision: dict[str, Any]

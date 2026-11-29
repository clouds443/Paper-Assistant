"""O03: per-page routing between native text and OCR, plus region merging.

Native text is authoritative wherever it is reliable; OCR only fills pages or
regions the native layer cannot serve. Merging never duplicates body text and never
promotes figure/table labels into prose. Every merged block keeps its provenance so
a later revision can explain where a sentence came from.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from paper_assistant.schemas.documents import BBox, ParsedBlock, ParsedDocument
from paper_assistant.schemas.ocr import OCRRegion

RouteKind = Literal["native", "ocr", "mixed", "blank"]
Origin = Literal["native", "ocr"]

MIN_NATIVE_CHARS = 80
MIN_NATIVE_COVERAGE = 0.05
RELIABLE_BLOCK_CHARS = 40
GRAPHIC_KINDS = {"table", "figure"}
_CID = re.compile(r"\(cid:\d+\)|\ufffd")


@dataclass(frozen=True)
class PageRouting:
    page_index: int
    route: RouteKind
    reasons: list[str]
    native_chars: int
    image_regions: int
    text_coverage: float


@dataclass
class MergedBlock:
    block_id: str
    page_index: int
    text: str
    bbox: BBox
    origin: Origin
    kind: str = "text"
    reading_order: int = 0
    ocr_region_ids: list[str] = field(default_factory=list)
    quality_flags: list[str] = field(default_factory=list)


def _page_text(parsed: ParsedDocument, page_index: int) -> str:
    return " ".join(block.text for block in parsed.blocks_for_page(page_index))


def plan_page_routing(parsed: ParsedDocument, *,
                      image_regions_by_page: dict[int, int] | None = None) -> list[PageRouting]:
    """Decide per page whether native text, OCR, both or nothing is needed."""
    images = image_regions_by_page or {}
    routes: list[PageRouting] = []
    for page in parsed.pages:
        text = _page_text(parsed, page.page_index).strip()
        chars = len(text)
        coverage = float(getattr(page.diagnostics, "text_coverage", 0.0) or 0.0)
        images_on_page = int(images.get(page.page_index, 0))
        reasons: list[str] = []
        if chars == 0 and images_on_page == 0:
            route: RouteKind = "blank"
            reasons.append("no text and no image regions")
        elif chars < MIN_NATIVE_CHARS or coverage < MIN_NATIVE_COVERAGE:
            route = "ocr"
            reasons.append(f"native text too thin ({chars} chars, coverage {coverage:.2f})")
        elif images_on_page > 0:
            route = "mixed"
            reasons.append(f"{chars} native chars plus {images_on_page} image region(s)")
        else:
            route = "native"
            reasons.append(f"{chars} native chars")
        routes.append(PageRouting(page.page_index, route, reasons, chars, images_on_page, coverage))
    return routes


def _reliable(block: ParsedBlock) -> bool:
    text = block.text.strip()
    return len(text) >= RELIABLE_BLOCK_CHARS and not _CID.search(text)


def _overlaps(a: BBox, b: BBox) -> float:
    inter_x = max(0.0, min(a.x1, b.x1) - max(a.x0, b.x0))
    inter_y = max(0.0, min(a.y1, b.y1) - max(a.y0, b.y0))
    inter = inter_x * inter_y
    if inter <= 0:
        return 0.0
    smaller = min((a.x1 - a.x0) * (a.y1 - a.y0), (b.x1 - b.x0) * (b.y1 - b.y0))
    return inter / smaller if smaller else 0.0


def merge_page(native: list[ParsedBlock], ocr_regions: list[OCRRegion], *,
               protected: list[BBox] | None = None,
               overlap_threshold: float = 0.6) -> list[MergedBlock]:
    """Combine native and OCR text for one page without duplicating prose."""
    protected = protected or []
    merged: list[MergedBlock] = []
    reliable_boxes: list[BBox] = []
    for block in sorted(native, key=lambda item: item.reading_order):
        if not block.text.strip():
            continue
        merged.append(MergedBlock(block_id=block.block_id, page_index=block.page_index,
                                  text=block.text, bbox=block.bbox, origin="native",
                                  kind=block.kind, reading_order=block.reading_order))
        if _reliable(block):
            reliable_boxes.append(block.bbox)
    for region in sorted(ocr_regions, key=lambda item: item.reading_order):
        if region.kind in GRAPHIC_KINDS or not region.normalized_text.strip():
            continue
        if any(_overlaps(region.source_bbox, box) >= overlap_threshold for box in reliable_boxes):
            continue  # native text already covers this area
        if any(_overlaps(region.source_bbox, box) >= overlap_threshold for box in protected):
            continue  # figure/formula crop is protected; labels must not become prose
        merged.append(MergedBlock(block_id=f"ocr-{region.region_id}", page_index=0,
                                  text=region.normalized_text, bbox=region.source_bbox,
                                  origin="ocr", kind=region.kind,
                                  reading_order=region.reading_order + 1000,
                                  ocr_region_ids=[region.region_id],
                                  quality_flags=list(region.quality_flags)))
    merged.sort(key=lambda item: (item.reading_order, item.bbox.y0, item.bbox.x0))
    return merged


def quality_summary(merged: list[MergedBlock]) -> dict[str, int]:
    return {"native": sum(1 for item in merged if item.origin == "native"),
            "ocr": sum(1 for item in merged if item.origin == "ocr"),
            "flagged": sum(1 for item in merged if item.quality_flags)}

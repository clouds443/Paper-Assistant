"""O05-A searchable export with dedup, graphic protection and honest refusal.

Rules (all recorded per skipped region, never silently dropped):

* text dedup compares an OCR region with native blocks **near it** (same column,
  overlapping or neighbouring lines) — page-wide matching is not used, so numbers,
  units, variables and negations are not erased by normalisation;
* figures/tables/formula areas protect their inside labels, and captions stay text;
* a scan page (no reliable native text) is never treated as a protected graphic
  region; only pages that already have reliable native text use graphic protection;
* extreme aspect ratio only marks ``needs_review`` (watermark suspicion), it never
  deletes content;
* pages whose rotation is not 0 are reported as ``unmapped_pages`` and left
  untouched instead of publishing a wrongly positioned text layer.
"""

from __future__ import annotations

import io
import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reportlab.pdfbase.pdfmetrics import getAscentDescent, stringWidth

from paper_assistant.documents.ocr_routing import merge_page
from paper_assistant.schemas.documents import BBox, ParsedBlock
from paper_assistant.schemas.ocr import OCRPageResult

GRAPHIC_KINDS = {"table", "figure"}
NEIGHBOUR_LINES = 2.0  # vertical distance in lines (bbox heights) that counts as nearby


def _norm(value: str) -> str:
    return "".join(value.split()).lower()


def _near(a: BBox, b: BBox) -> bool:
    """Same column and vertically close: within 2 line heights."""
    line = max(6.0, min(a.height, b.height))
    horizontal = min(a.x1, b.x1) - max(a.x0, b.x0)
    if horizontal <= 0:
        return False
    gap = max(0.0, max(a.y0, b.y0) - min(a.y1, b.y1))
    return gap <= line * NEIGHBOUR_LINES


def _line_duplicate(text: str, box: BBox, native_lines: list[tuple[str, BBox]]) -> str | None:
    """Same column, same physical line, same text -> the native layer already has it."""
    norm = _norm(text)
    if not norm:
        return None
    for line_text, line_box in native_lines:
        if not _same_line_zone(box, line_box):
            continue
        line_norm = _norm(line_text)
        if norm in line_norm or line_norm in norm:
            return line_text[:60]
    return None


def _same_line_zone(a: BBox, b: BBox) -> bool:
    """Horizontal overlap (same column) and vertical overlap within half a line."""
    horizontal = min(a.x1, b.x1) - max(a.x0, b.x0)
    if horizontal <= 0:
        return False
    width = min(a.x1 - a.x0, b.x1 - b.x0)
    if width > 0 and horizontal / width < 0.3:
        return False
    line = max(6.0, min(a.height, b.height))
    vertical = min(a.y1, b.y1) - max(a.y0, b.y0)
    return vertical >= -line * 0.6


def filter_additions(native: list[ParsedBlock], regions: Iterable[Any], *,
                     protected: list[BBox] | None = None,
                     native_lines: list[tuple[str, BBox]] | None = None,
                     page_has_native: bool) -> tuple[list[Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (additions, skipped_with_reasons, needs_review)."""
    protected = protected or []
    reliable = [block for block in native if len(block.text.strip()) >= 40]
    additions: list[Any] = []
    skipped: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []

    def overlaps(box: BBox, other: BBox, threshold: float = 0.5) -> bool:
        ix = max(0.0, min(box.x1, other.x1) - max(box.x0, other.x0))
        iy = max(0.0, min(box.y1, other.y1) - max(box.y0, other.y0))
        inter = ix * iy
        smaller = min((box.x1 - box.x0) * (box.y1 - box.y0), (other.x1 - other.x0) * (other.y1 - other.y0))
        return smaller > 0 and inter / smaller >= threshold

    for region in sorted(regions, key=lambda item: item.reading_order):
        text = (getattr(region, "normalized_text", None) or getattr(region, "text", "") or "").strip()
        if not text:
            continue
        box = getattr(region, "source_bbox", None) or region.bbox
        if getattr(region, "kind", "") in GRAPHIC_KINDS:
            skipped.append({"text": text[:60], "reason": "graphic_kind"})
            continue
        if page_has_native and any(overlaps(box, area) for area in protected):
            skipped.append({"text": text[:60], "reason": "inside_protected_graphic"})
            continue
        matched_line = _line_duplicate(text, box, native_lines or [])
        if matched_line is not None:
            skipped.append({"text": text[:60], "reason": "duplicate_native_line",
                            "native_ref": matched_line, "bbox": box.model_dump()})
            continue
        duplicate = None
        for block in reliable:
            if not _near(box, block.bbox):
                continue
            if _norm(text) and _norm(text) in _norm(block.text):
                duplicate = block.block_id
                break
        if duplicate:
            skipped.append({"text": text[:60], "reason": "duplicate_near_native", "native_ref": duplicate})
            continue
        if box.width > 0 and box.height / box.width > 8 and box.width < 40:
            review.append({"text": text[:60], "reason": "suspected_vertical_watermark", "bbox": box.model_dump()})
            continue
        additions.append(region)
    return additions, skipped, review


@dataclass
class SearchableSource:
    pdf_bytes: bytes
    pages_total: int
    pages_with_text: list[int] = field(default_factory=list)
    pages_without_text: list[int] = field(default_factory=list)
    unmapped_pages: list[int] = field(default_factory=list)
    written: list[dict[str, Any]] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)


def build_searchable_pdf(source: Path, results: Iterable[OCRPageResult], *,
                         native_by_page: dict[int, list[ParsedBlock]] | None = None,
                         protected_by_page: dict[int, list[BBox]] | None = None,
                         native_lines_by_page: dict[int, list[tuple[str, BBox]]] | None = None,
                         request_pages: list[int] | None = None,
                         word_boxes: dict[str, list[list[float]]] | None = None,
                         text_overrides: dict[str, str] | None = None,
                         font_name: str | None = None) -> SearchableSource:
    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas as rl_canvas

    from paper_assistant.exports.fonts import register_primary_font

    font = font_name or register_primary_font()
    natives = native_by_page or {}
    protected = protected_by_page or {}
    by_page = {result.page_index: result for result in results}
    reader = PdfReader(str(source))
    writer = PdfWriter()
    written: list[dict[str, Any]] = []
    with_text: list[int] = []
    without: list[int] = []
    unmapped: list[int] = []
    skipped: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    chars = 0
    for index, page in enumerate(reader.pages):
        result = by_page.get(index)
        if result is None or not result.regions:
            writer.add_page(page)
            without.append(index)
            continue
        rotation = int(page.get("/Rotate") or 0) % 360
        crop = page.cropbox
        media = page.mediabox
        cropped = (float(crop.width) + 0.5 < float(media.width)
                   or float(crop.height) + 0.5 < float(media.height))
        if rotation != 0 or cropped:
            writer.add_page(page)
            unmapped.append(index)
            continue
        page_native = natives.get(index, [])
        page_lines = (native_lines_by_page or {}).get(index, [])
        # Stage 1: O03 merge decides native-vs-OCR per region (overlap based).
        merged = merge_page(page_native, result.regions, protected=protected.get(index, []))
        ocr_candidates = [item for item in merged if item.origin == "ocr"]
        # Stage 2: residual duplicates, graphic labels and quality flags.
        additions, page_skipped, page_review = filter_additions(
            page_native, ocr_candidates, protected=protected.get(index, []),
            native_lines=page_lines,
            page_has_native=any(len(b.text.strip()) >= 40 for b in page_native))
        skipped.extend({**item, "page": index} for item in page_skipped)
        review.extend({**item, "page": index} for item in page_review)
        if not additions:
            writer.add_page(page)
            without.append(index)
            continue
        width, height = float(media.width), float(media.height)
        buffer = io.BytesIO()
        canvas = rl_canvas.Canvas(buffer, pagesize=(width, height))
        canvas.setFillAlpha(0)
        canvas.setFillColorRGB(0, 0, 0)
        text_object = canvas.beginText()
        for region in additions:
            text = (getattr(region, "normalized_text", None) or getattr(region, "text", "") or "").strip()
            box = getattr(region, "source_bbox", None) or region.bbox
            size = max(1.0, min(12.0, box.height * 0.60))
            text_object.setFont(font, size)
            ascent, descent = getAscentDescent(font, size)
            baseline = height - (box.y0 + box.y1 + ascent + descent) / 2
            # MergedBlock keeps the raw ids in ocr_region_ids, not region_id.
            raw_ids = getattr(region, "ocr_region_ids", None) or []
            raw_id = raw_ids[0] if raw_ids else getattr(region, "region_id", None)
            key = f"{index}:{raw_id}"
            override = (text_overrides or {}).get(key)
            words = (word_boxes or {}).get(key)
            planned = override or text
            tokens_all = planned.split()
            valid_boxes = (words is not None and len(words) == len(tokens_all)
                           and all(len(b) == 2 and math.isfinite(b[0]) and math.isfinite(b[1])
                                   and b[1] > b[0] for b in words))
            if valid_boxes:
                # The whole group is validated before any PDF write, so a single bad
                # box can never truncate the line.
                text = " ".join(tokens_all)
                for word, (wx0, wx1) in zip(tokens_all, words, strict=True):
                    natural = stringWidth(word, font, size)
                    gaps = max(1, len(word) - 1)
                    spacing = ((wx1 - wx0) - natural) / gaps if natural > 0 else 0.0
                    text_object.setCharSpace(spacing)
                    text_object.setTextOrigin(wx0, baseline)
                    text_object.textLine(word)
                    text_object.setCharSpace(0)
                    written.append({"page": index, "text": word,
                                    "bbox": [wx0, box.y0, wx1, box.y1], "region_id": raw_ids[0] if raw_ids else None})
                chars += len(text)
                continue
            # Fallback must re-tokenise the ORIGINAL text: the transcription fix is
            # only valid together with its verified word boxes.
            line = " ".join(text.split())
            natural_width = stringWidth(line, font, size)
            if natural_width:
                text_object.setHorizScale(100 * box.width / natural_width)
            text_object.setTextOrigin(box.x0, baseline)
            text_object.textLine(line)
            text_object.setHorizScale(100)
            written.append({"page": index, "text": text,
                            "bbox": [box.x0, box.y0, box.x1, box.y1],
                            "region_id": raw_ids[0] if raw_ids else None})
            chars += len(text)
        canvas.drawText(text_object)
        canvas.save()
        buffer.seek(0)
        page.merge_page(PdfReader(buffer).pages[0])
        writer.add_page(page)
        with_text.append(index)
    output = io.BytesIO()
    writer.write(output)
    scope = sorted(set(request_pages)) if request_pages else with_text
    covered = [page for page in scope if page in with_text]
    stats = {
        "native_kept": sum(len(natives.get(page, [])) for page in natives),
        "ocr_added": len(with_text),
        "ocr_added_chars": chars,
        "skipped": skipped,
        "needs_review": review,
        "unmapped_pages": unmapped,
        "request_pages": scope,
        "request_coverage": f"{len(covered)}/{len(scope)}",
        "document_coverage": f"{len(with_text)}/{len(reader.pages)}",
        "pages_without_ocr": without,
    }
    return SearchableSource(pdf_bytes=output.getvalue(), pages_total=len(reader.pages),
                            pages_with_text=with_text, pages_without_text=without,
                            unmapped_pages=unmapped, written=written, stats=stats)

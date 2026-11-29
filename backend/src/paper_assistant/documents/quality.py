"""Parse-quality rules, kept as pure functions so they can be unit tested.

These are engineering signals, never calibrated accuracy claims (design section 7).
"""

from __future__ import annotations

from typing import Literal

from collections.abc import Sequence

from paper_assistant.schemas.documents import DocumentQuality

# A page with fewer extractable characters than this is treated as having no text.
MIN_CHARS_PER_TEXT_PAGE = 12
# Fraction of page area covered by text boxes above which a page is "dense".
DENSE_TEXT_COVERAGE = 0.45
# Gutter (points) that must separate two text columns.
COLUMN_GUTTER_POINTS = 40.0
# Minimum vertical overlap ratio for two clusters to be considered columns.
COLUMN_OVERLAP_RATIO = 0.35


def decide_status(
    page_char_counts: Sequence[int],
    *,
    page_count: int,
    min_chars: int = MIN_CHARS_PER_TEXT_PAGE,
) -> tuple[str, list[int], list[str]]:
    """Return ``(status, empty_pages, notes)`` for a parsed document.

    * no extractable text at all -> ``needs_ocr`` (never silently "ready");
    * some empty pages -> ``partial``;
    * otherwise ``parsed``.
    """
    if page_count == 0:
        return "needs_ocr", [], ["PDF has no pages"]

    empty_pages = [index for index, count in enumerate(page_char_counts) if count < min_chars]
    notes: list[str] = []
    if len(empty_pages) == page_count:
        notes.append("no extractable text on any page; OCR is required")
        return "needs_ocr", empty_pages, notes
    if empty_pages:
        notes.append(
            "pages without extractable text: "
            + ", ".join(str(index + 1) for index in empty_pages)
        )
        return "partial", empty_pages, notes
    return "parsed", empty_pages, notes


def build_quality(
    page_char_counts: Sequence[int],
    *,
    page_count: int,
    extra_notes: Sequence[str] = (),
) -> DocumentQuality:
    status, empty_pages, notes = decide_status(page_char_counts, page_count=page_count)
    return DocumentQuality(
        status=status,  # type: ignore[arg-type]
        page_count=page_count,
        text_pages=sum(
            1 for count in page_char_counts if count >= MIN_CHARS_PER_TEXT_PAGE
        ),
        empty_pages=empty_pages,
        notes=list(notes) + list(extra_notes),
    )


def reading_order_risk(column_count: int, rotation: int, column_overlap: float) -> Literal["low", "medium", "high"]:
    """Heuristic risk label; documented as a signal, not a measured accuracy."""
    if column_count > 2:
        return "high"
    if column_count == 2 and column_overlap < COLUMN_OVERLAP_RATIO:
        # Two clusters that do not overlap vertically are probably not columns
        # (e.g. a title block), so order is still trustworthy.
        return "low"
    if column_count == 2 or rotation % 360 != 0:
        return "medium"
    return "low"


def text_coverage(box_area: float, page_area: float) -> float:
    if page_area <= 0:
        return 0.0
    return max(0.0, min(1.0, box_area / page_area))

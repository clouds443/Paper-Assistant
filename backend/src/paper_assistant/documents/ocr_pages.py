"""OCR page checkpoints and formula-box correction (O04 core + F3 fix).

``PageCheckpoint`` is the durable unit that lets an OCR run resume: a page result
is keyed by source file, engine, config and page, so re-running the same input
reuses it and changing the engine re-processes it.

``correct_formula_bbox`` addresses the F3 defect found on DFPS page 5: the layout
detector's box stopped mid-equation, leaving the equation number outside. The fix
only extends a box towards a **paired** number on the same line, never across the
column boundary and never when it would swallow another box's area; otherwise the
box is returned unchanged and flagged for review.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from paper_assistant.schemas.documents import BBox


def checkpoint_key(source_sha256: str, engine: str, config_hash: str, page_index: int) -> str:
    """Identity of one OCR page result. Changing engine/config changes the key."""
    payload = f"{source_sha256}|{engine}|{config_hash}|{page_index}".encode()
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class PageCheckpoint:
    page_index: int
    key: str
    artifact_id: str
    text_chars: int
    warnings: tuple[str, ...] = ()


def reusable_pages(checkpoints: list[PageCheckpoint], wanted: list[int]) -> list[int]:
    """Pages already recognized under the same identity, in the requested order."""
    done = {checkpoint.page_index for checkpoint in checkpoints}
    return [page for page in wanted if page in done]


def pending_pages(checkpoints: list[PageCheckpoint], wanted: list[int]) -> list[int]:
    done = {checkpoint.page_index for checkpoint in checkpoints}
    return [page for page in wanted if page not in done]


def _same_line(a: BBox, b: BBox, *, min_overlap: float = 0.25) -> bool:
    overlap = min(a.y1, b.y1) - max(a.y0, b.y0)
    smallest = min(a.y1 - a.y0, b.y1 - b.y0)
    return smallest > 0 and overlap / smallest >= min_overlap


def correct_formula_bbox(box: BBox, number_boxes: list[BBox], *, column_x1: float,
                         other_boxes: list[BBox] | None = None,
                         min_gap: float = 4.0, max_gap: float = 140.0) -> tuple[BBox, str]:
    """Extend a formula box to its own equation number, or say why it cannot.

    Returns ``(box, reason)`` where reason is ``corrected``, ``no_number``,
    ``cross_column`` or ``would_overlap``. A box is never moved left or grown
    vertically, so adjacent lines and the other column stay untouched.
    """
    others = other_boxes or []
    candidates = [number for number in number_boxes if _same_line(box, number) and number.x0 >= box.x1]
    if not candidates:
        return box, "no_number"
    number = min(candidates, key=lambda item: item.x0 - box.x1)
    gap = number.x0 - box.x1
    if gap < min_gap or gap > max_gap:
        return box, "no_number"
    target = number.x1
    if target > column_x1:
        return box, "cross_column"
    for other in others:
        if other is box:
            continue
        if other.x0 > box.x1 and other.x0 < target and _same_line(box, other):
            return box, "would_overlap"
    return BBox(x0=box.x0, y0=box.y0, x1=target, y1=box.y1), "corrected"

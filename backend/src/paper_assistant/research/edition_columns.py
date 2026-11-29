"""Recover a two-column band when an archived caption crosses a confirmed gutter."""

from __future__ import annotations

import hashlib
import re
import statistics
from collections import Counter, defaultdict, deque
from itertools import pairwise
from typing import Any

from paper_assistant.documents.parser import (
    PdfParser,
    _block_formulas,
    _BlockDraft,
    _page_lines,
    normalize_text,
)
from paper_assistant.schemas.documents import BBox, ParsedBlock


def repair_caption_columns(
    page: Any, blocks: list[ParsedBlock], *, recover_text: bool
) -> tuple[list[ParsedBlock], float | None]:
    if page.rotation or tuple(page.bbox[:2]) != (0.0, 0.0):
        return blocks, None
    mid = page.width / 2
    numbered = [
        b
        for b in blocks
        if b.kind == "caption" and re.match(r"^(?:fig(?:ure)?\.?|图)\s*\d+", b.text, re.I)
    ]
    # A full-column image ending just above a left-aligned number establishes
    # which side owns that caption. A full-width figure has no such inner edge.
    anchors = [
        (b, im)
        for b in numbered
        for im in page.images
        if page.width * 0.28 <= im["x1"] - im["x0"] <= page.width * 0.5
        and (im["x1"] < mid or im["x0"] > mid)
        and abs(im["x0"] - b.bbox.x0) < 4
        and -1 <= b.bbox.y0 - im["bottom"] <= 18
    ]
    if not anchors:
        return blocks, None
    left = [im["x1"] for _, im in anchors if im["x1"] < mid]
    right = [im["x0"] for _, im in anchors if im["x0"] > mid]
    gutter = (max(left) + min(right)) / 2 if left and right else mid
    if not recover_text:
        return blocks, gutter if left and right else None
    fragments = [b for b in blocks if b.kind == "caption" and b not in numbered]
    suspect = [
        label
        for label, _ in anchors
        if label.bbox.x0 < gutter < label.bbox.x1
        or any(
            abs(f.bbox.x0 - label.bbox.x0) < 2 and -2 <= f.bbox.y0 - label.bbox.y1 <= 6
            for f in fragments
        )
    ]
    if not suspect:
        return blocks, gutter if left and right else None
    # A genuinely spanning title, drawing or paragraph separates column bands.
    # The glyphs on a mixed line leave a continuous strip of clear gutter.
    crossing = [c for c in page.chars if c["text"].strip() and c["x0"] < gutter < c["x1"]]
    barriers = [
        (b.bbox.y0, b.bbox.y1)
        for b in blocks
        if b.bbox.x0 < gutter < b.bbox.x1
        and (
            b.kind in {"figure", "table"}
            or any(b.bbox.y0 - 0.1 <= c["top"] and c["bottom"] <= b.bbox.y1 + 0.1 for c in crossing)
        )
    ]
    bands = set()
    for label in suspect:
        if any(t <= label.bbox.y0 < b for t, b in barriers):
            continue
        top = max((b + 0.1 for _, b in barriers if b <= label.bbox.y0), default=0.0)
        bottom = min((t - 0.1 for t, _ in barriers if t >= label.bbox.y1), default=page.height)
        if top < bottom:
            bands.add((top, bottom))
    if not bands:
        return blocks, None
    body = statistics.median(c["size"] for c in page.chars if c["text"].strip())
    repaired = list(blocks)
    for top, bottom in sorted(bands):
        old = [b for b in blocks if top <= b.bbox.y0 and b.bbox.y1 <= bottom]
        if not old or any(b.bbox.y0 < edge < b.bbox.y1 for b in blocks for edge in (top, bottom)):
            continue
        fresh = []
        for column_left, column_right in ((0.0, gutter), (gutter, page.width)):
            part = page.crop((column_left, top, column_right, bottom))
            column, _, _ = PdfParser()._parse_page(
                part,
                page_index=old[0].page_index,
                document_version_id="edition",
                body_size=body,
                reading_order_offset=0,
            )
            fresh.extend(column)
        out = _original_anchors(old, fresh)
        first = min(repaired.index(b) for b in old)
        repaired = [b for b in repaired if b not in old]
        repaired[first:first] = out
    start = min(b.reading_order for b in blocks)
    return [
        b.model_copy(update={"reading_order": start + n}) for n, b in enumerate(repaired)
    ], gutter


def _original_anchors(old: list[ParsedBlock], fresh: list[ParsedBlock]) -> list[ParsedBlock]:
    # Keep original anchors and formula IDs for exact matches. Changed text
    # gets the original positional anchor where possible; the pipeline
    # authenticates its translation separately using the corrected text.
    def key(b: ParsedBlock) -> tuple:
        return b.kind, b.text, tuple(b.bbox.model_dump().values())

    exact: dict[tuple, deque[ParsedBlock]] = defaultdict(deque)
    for previous in old:
        exact[key(previous)].append(previous)
    fresh_keys = {key(n) for n in fresh}
    available = [b for b in old if key(b) not in fresh_keys]
    out = []
    for block in fresh:
        if exact.get(key(block)):
            out.append(exact[key(block)].popleft())
            continue
        anchor = next(
            (
                b
                for b in available
                if abs(b.bbox.x0 - block.bbox.x0) <= 1
                and abs(b.bbox.y0 - block.bbox.y0) <= 3
                and bool(b.text) == bool(block.text)
            ),
            None,
        )
        digest = hashlib.sha256(repr(key(block)).encode()).hexdigest()[:20]
        block_id = f"column-p{block.page_index}-{digest}"
        if anchor:
            available.remove(anchor)
            block_id = anchor.block_id
        formulas = [
            f.model_copy(
                update={
                    "formula_id": "f-"
                    + hashlib.sha256(
                        f"{block_id}:{f.start_char}:{f.end_char}".encode()
                    ).hexdigest()[:20]
                }
            )
            for f in block.formulas
        ]
        out.append(
            block.model_copy(
                update={
                    "block_id": block_id,
                    "formulas": formulas,
                    "section_path": anchor.section_path if anchor else old[0].section_path,
                }
            )
        )
    return out


def repair_reference_columns(page: Any, blocks: list[ParsedBlock]) -> list[ParsedBlock]:
    """Recover independent entries when the archived parser interleaved two reference columns."""
    label = re.compile(r"\[(\d+)\]")
    archived = [int(n) for b in blocks for n in label.findall(b.text)]
    if (
        len(archived) < 6
        or archived == sorted(archived)
        or page.rotation
        or tuple(page.bbox[:2]) != (0.0, 0.0)
        or any(b.kind != "text" for b in blocks)
    ):
        return blocks
    gutter = page.width / 2
    if any(c["text"].strip() and c["x0"] < gutter < c["x1"] for c in page.chars):
        return blocks
    fresh = []
    indices = []
    for left, right in ((0.0, gutter), (gutter, page.width)):
        lines = _page_lines(page.crop((left, 0, right, page.height)))
        numbered = [line for line in lines if label.match(line.text)]
        if (
            len(numbered) < 3
            or max(line.x0 for line in numbered) - min(line.x0 for line in numbered) > 7
        ):
            return blocks
        groups = []
        for line in lines:
            match = label.match(line.text)
            if match:
                indices.append(int(match[1]))
            if not groups or match:
                groups.append([])
            groups[-1].append(line)
        for group in groups:
            draft = _BlockDraft(kind="text", lines=group)
            raw = draft.raw_text().strip()
            value, mapping = normalize_text(raw)
            x0, y0, x1, y1 = draft.bbox()
            bounds = BBox(x0=round(x0, 2), y0=round(y0, 2), x1=round(x1, 2), y1=round(y1, 2))
            model = blocks[0].model_copy(
                update={
                    "text": value,
                    "bbox": bounds,
                    "raw_text": raw,
                    "raw_to_normalized": mapping,
                    "formulas": _block_formulas(draft, value, mapping, "reference"),
                }
            )
            fresh.append(model)
    if indices != list(range(indices[0], indices[-1] + 1)) or indices != sorted(archived):
        return blocks
    start = min(b.reading_order for b in blocks)
    return [
        b.model_copy(update={"reading_order": start + i})
        for i, b in enumerate(_original_anchors(blocks, fresh))
    ]


def repair_fragmented_rows(page: Any, blocks: list[ParsedBlock]) -> list[ParsedBlock]:
    """Re-read connected prose only if adjacent same-baseline fragments run backwards."""
    if page.rotation or tuple(page.bbox[:2]) != (0., 0.):
        return blocks
    mid = page.width / 2
    runs: list[list[ParsedBlock]] = []
    for block in blocks:
        box = block.bbox
        single_column = box.x1 < mid or box.x0 > mid
        eligible = block.kind == "text" and not block.formulas and single_column
        prev = runs[-1][-1] if runs else None
        if prev is not None:
            last = prev.bbox
            same_line = max(last.height, box.height) < 16 and abs(box.y0 - last.y0) <= 0.75
            next_line = -0.5 <= box.y0 - last.y1 <= 4
            if (
                eligible
                and prev.kind == "text"
                and not prev.formulas
                and (max(box.x1, last.x1) < mid or min(box.x0, last.x0) > mid)
                and (same_line or next_line)
            ):
                runs[-1].append(block)
                continue
        runs.append([block])
    merged = {}
    consumed = set()
    for run in runs:
        if not any(
            abs(a.bbox.y0 - b.bbox.y0) <= 0.75 and b.bbox.x1 <= a.bbox.x0 + 0.1
            for a, b in pairwise(run)
        ):
            continue
        x0, y0 = min(b.bbox.x0 for b in run), min(b.bbox.y0 for b in run)
        x1, y1 = max(b.bbox.x1 for b in run), max(b.bbox.y1 for b in run)
        left, top, right, bottom = page.bbox
        lines = _page_lines(
            page.crop(
                (
                    max(left, x0 - 0.1),
                    max(top, y0 - 0.1),
                    min(right, x1 + 0.1),
                    min(bottom, y1 + 0.1),
                )
            )
        )
        if not lines or any(line.formulas for line in lines):
            continue
        raw = _BlockDraft(kind="text", lines=lines).raw_text().strip()
        value, mapping = normalize_text(raw)
        old = "".join(b.text for b in run)
        if Counter(c for c in value if c.isalnum()) != Counter(c for c in old if c.isalnum()):
            continue
        merged[run[0].block_id] = run[0].model_copy(
            update={
                "text": value,
                "raw_text": raw,
                "raw_to_normalized": mapping,
                "bbox": BBox(x0=x0, y0=y0, x1=x1, y1=y1),
            }
        )
        consumed.update(b.block_id for b in run[1:])
    if not merged:
        return blocks
    return [merged.get(b.block_id, b) for b in blocks if b.block_id not in consumed]

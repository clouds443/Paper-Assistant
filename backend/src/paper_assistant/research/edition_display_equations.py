"""Locate complete, independently numbered display equations in PDF coordinates."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from itertools import pairwise

from pdfplumber.page import Page

from paper_assistant.documents.layout_regions import within_region
from paper_assistant.schemas.documents import BBox, ParsedBlock, ParsedDocument

_TAG = re.compile(r"\(\s*\d+(?:\.\d+)*[a-z]?\s*\)")
_TAGS = re.compile(rf"(?:{_TAG.pattern}\s*)+")
DISPLAY_METADATA = "edition_adjacent_displays"


@dataclass
class DisplayEquation:
    id: str
    box: BBox
    members: list[ParsedBlock]


def _math_part(block: ParsedBlock) -> bool:
    if _TAG.fullmatch(block.text.strip()):
        return False
    if block.kind == "formula":
        return True
    if block.kind != "text":
        return False
    text = block.text
    for expr in sorted(block.formulas, key=lambda f: f.start_char, reverse=True):
        text = text[: expr.start_char] + " " + text[expr.end_char :]
    # Even a short sentence with embedded math must remain available for translation.
    words = re.findall(r"[A-Za-z]+|[\u3400-\u9fff]+", text)
    return all(
        (len(w) <= 2 and w.isascii())
        or (w.isupper() and len(w) <= 6)
        or w in {"max", "min", "log", "exp", "sin", "cos", "norm", "argmax", "argmin"}
        for w in words
    )


def _touches(a: BBox, b: BBox) -> bool:
    return min(a.x1, b.x1) - max(a.x0, b.x0) > 0.2 and min(a.y1, b.y1) - max(a.y0, b.y0) > 0.2


def _connected_parts(candidates: list[ParsedBlock], top: float, bottom: float) -> list[ParsedBlock]:
    while True:
        near = [b for b in candidates if b.bbox.y0 <= bottom + 5 and b.bbox.y1 >= top - 5]
        limits = (min([top, *(b.bbox.y0 for b in near)]), max([bottom, *(b.bbox.y1 for b in near)]))
        if limits == (top, bottom):
            return near
        top, bottom = limits


def _numbered_body(tag: ParsedBlock, parts: list[ParsedBlock]) -> bool:
    return any(
        (b.kind == "formula" or "=" in b.text)
        and b.bbox.y0 <= tag.bbox.y1
        and b.bbox.y1 >= tag.bbox.y0
        for b in parts
    )


def _physical_tags(page: Page, block: ParsedBlock) -> list[ParsedBlock]:
    """Split a parser-merged label only when every printed row matches its text."""
    expected = _TAG.findall(block.text.strip())
    if len(expected) < 2:
        return [block]
    box = block.bbox
    chars = [
        c
        for c in page.chars
        if c["text"].strip()
        and box.x0 - 0.1 <= c["x0"]
        and c["x1"] <= box.x1 + 0.1
        and box.y0 - 0.1 <= c["top"]
        and c["bottom"] <= box.y1 + 0.1
    ]
    rows: list[list[dict]] = []
    for c in sorted(chars, key=lambda c: (c["top"], c["x0"])):
        if not rows or c["top"] - rows[-1][0]["top"] > 1.5:
            rows.append([])
        rows[-1].append(c)
    if len(rows) != len(expected):
        return [block]
    result = []
    for i, (row, tag) in enumerate(zip(rows, expected, strict=True)):
        label = "".join(c["text"] for c in sorted(row, key=lambda c: c["x0"]))
        if label != re.sub(r"\s", "", tag):
            return [block]
        rect = BBox(
            x0=min(c["x0"] for c in row),
            x1=max(c["x1"] for c in row),
            y0=min(c["top"] for c in row),
            y1=max(c["bottom"] for c in row),
        )
        result.append(
            block.model_copy(
                update={
                    "block_id": block.block_id if i == 0 else f"{block.block_id}-tag{i + 1}",
                    "text": label,
                    "raw_text": label,
                    "formulas": [],
                    "raw_to_normalized": None,
                    "bbox": rect,
                }
            )
        )
    return result


def _row_groups(
    page: Page,
    tags: list[ParsedBlock],
    body: list[ParsedBlock],
    box: BBox,
) -> list[DisplayEquation]:
    """Cut only through unique whitespace between adjacent printed labels.

    Project both parser regions and source ink. A parser region, a spanning
    brace or even a thin rule can connect the rows into one indivisible crop.
    """
    members = [*tags, *body]
    combined = [DisplayEquation("display-" + tags[0].block_id, box, members)]
    if any(not _TAG.fullmatch(t.text.strip()) for t in tags):
        return combined
    intervals = [(b.bbox.y0, b.bbox.y1) for b in members]
    for obj in [*page.chars, *page.edges]:
        if (
            box.x0 <= obj["x1"]
            and obj["x0"] <= box.x1
            and box.y0 <= obj["bottom"]
            and obj["top"] <= box.y1
        ):
            intervals.append((obj["top"], obj["bottom"]))
    bands: list[tuple[float, float]] = []
    for top, bottom in sorted(intervals):
        if not bands or top > bands[-1][1] + 0.1:
            bands.append((top, bottom))
        else:
            bands[-1] = (bands[-1][0], max(bands[-1][1], bottom))
    cuts = [box.y0]
    for prev, following in pairwise(tags):
        gaps = [
            (a[1] + b[0]) / 2
            for a, b in pairwise(bands)
            if prev.bbox.y1 <= a[1] < b[0] <= following.bbox.y0
        ]
        if len(gaps) != 1:
            return combined
        cuts.append(gaps[0])
    cuts.append(box.y1)
    result = []
    for tag, (top, bottom) in zip(tags, pairwise(cuts), strict=True):
        parts = [b for b in body if top <= b.bbox.y0 and b.bbox.y1 <= bottom]
        if not _numbered_body(tag, parts):
            return combined
        # Preserve the full width: fractions and operators can include vector
        # marks without text boxes. The certified cut bounds the source ink.
        result.append(
            DisplayEquation(
                "display-" + tag.block_id,
                box.model_copy(update={"y0": top, "y1": bottom}),
                [tag, *parts],
            )
        )
    return result


def adjacent_displays(
    page: Page,
    blocks: list[ParsedBlock],
    graphics: list[BBox],
) -> tuple[list[ParsedBlock], list[DisplayEquation]]:
    """Find runs of numbered displays in one column between prose boundaries."""
    originals = [
        b for b in blocks if b.kind in {"formula", "text"} and _TAGS.fullmatch(b.text.strip())
    ]
    if sum(len(_TAG.findall(b.text)) for b in originals) < 2:
        return blocks, []
    split = {b.block_id: _physical_tags(page, b) for b in originals}
    all_tags = [tag for row in split.values() for tag in row]
    original_ids = {b.block_id for b in blocks}
    if any(
        t.block_id in original_ids or len(t.block_id) > 64
        for row in split.values()
        for t in row[1:]
    ):
        # Preserve the original anchor if a derived row identity is unavailable.
        split = {b.block_id: [b] for b in originals}
        all_tags = originals
    math = [b for b in blocks if b.block_id not in split and _math_part(b)]
    math_ids = {b.block_id for b in math}
    barriers = [b for b in blocks if b.block_id not in math_ids and b.block_id not in split]
    # Matching prose edges establish the column, including single-column papers.
    runs: list[tuple[float, float, float, float, list[ParsedBlock]]] = []
    for tag in sorted(all_tags, key=lambda b: b.bbox.y0):
        t = tag.bbox
        aligned = [
            b
            for b in barriers
            if b.kind in {"text", "heading", "caption"}
            and len(b.text.split()) >= 4
            and abs(b.bbox.x1 - t.x1) <= 16
            and b.bbox.x0 < t.x0 - 32
        ]
        if not aligned:
            continue
        col = min(aligned, key=lambda b: min(abs(b.bbox.y1 - t.y0), abs(b.bbox.y0 - t.y1))).bbox
        obstacles = [b.bbox for b in barriers if b.bbox.x1 > col.x0 and b.bbox.x0 < t.x1]
        obstacles.extend(g for g in graphics if g.x1 > col.x0 and g.x0 < t.x1)
        top = max([0, *(b.y1 for b in obstacles if b.y1 <= t.y0)])
        bottom = min([page.height, *(b.y0 for b in obstacles if b.y0 >= t.y1)])
        # Small column-margin variation is common for ragged paragraphs.
        for left, right, start, end, tags in reversed(runs):
            if (
                start == top
                and end == bottom
                and abs(left - col.x0) <= 4
                and abs(right - t.x1) <= 3
                and t.y0 - tags[-1].bbox.y1 <= 80
            ):
                tags.append(tag)
                break
        else:
            runs.append((col.x0, t.x1, top, bottom, [tag]))
    groups = []
    for left, _right, top, bottom, tags in runs:
        if sum(len(_TAG.findall(t.text)) for t in tags) < 2:
            continue
        tag_left = min(t.bbox.x0 for t in tags)
        candidates = [
            b
            for b in math
            if b.bbox.x0 >= left - 4
            and b.bbox.x1 <= tag_left + 1
            and top <= b.bbox.y0
            and b.bbox.y1 <= bottom
        ]
        parts = _connected_parts(candidates, tags[0].bbox.y0, tags[-1].bbox.y1)
        if not all(_numbered_body(tag, parts) for tag in tags):
            continue
        members = [*tags, *parts]
        ids = {b.block_id for b in members}
        rect = BBox(
            x0=max(0, min(b.bbox.x0 for b in parts) - 2),
            y0=max(top, min(b.bbox.y0 for b in members) - 2),
            x1=min(page.width, max(t.bbox.x1 for t in tags) + 2),
            y1=min(bottom, max(b.bbox.y1 for b in members) + 4),
        )
        others = [b.bbox for b in [*all_tags, *barriers, *math] if b.block_id not in ids]
        if any(_touches(rect, b) for b in [*others, *graphics]):
            continue
        groups.extend(_row_groups(page, tags, parts, rect))
    used = {b.block_id for g in groups for b in g.members}
    if not groups:
        return blocks, []
    # A merged tag can only be replaced if all its rows belong to a display.
    if any(
        len(row) > 1
        and any(t.block_id in used for t in row)
        and not all(t.block_id in used for t in row)
        for row in split.values()
    ):
        return blocks, []
    repaired = [
        part
        for b in blocks
        for part in (split[b.block_id] if b.block_id in used and b.block_id in split else [b])
    ]
    return repaired, groups


def display_equations(
    parsed: ParsedDocument, graphics: dict[int, list[BBox]]
) -> list[DisplayEquation]:
    by_id = {b.block_id: b for b in parsed.blocks}
    groups = [
        DisplayEquation(g["id"], BBox(**g["box"]), [by_id[k] for k in g["members"]])
        for g in json.loads(parsed.metadata.get(DISPLAY_METADATA, "[]"))
        if all(k in by_id for k in g["members"])
    ]
    assigned = {b.block_id for g in groups for b in g.members}
    for page in parsed.pages:
        blocks = parsed.blocks_for_page(page.page_index)
        tags = [
            b
            for b in blocks
            if b.block_id not in assigned
            and b.kind in {"text", "formula"}
            and _TAG.fullmatch(b.text.strip())
        ]
        if not tags:
            continue
        parts = {b.block_id for b in blocks if _math_part(b)}
        prose = [
            b
            for b in blocks
            if b.kind in {"text", "caption", "heading"}
            and b.block_id not in parts
            and len(b.text.split()) >= 4
        ]
        for tag in tags:
            t = tag.bbox
            # A right-aligned number and neighboring lines of prose establish
            # the column independently of the page's column count.
            aligned = [b for b in prose if abs(b.bbox.x1 - t.x1) <= 16 and b.bbox.x0 < t.x0 - 32]
            if not aligned or within_region(t, graphics.get(page.page_index, [])):
                continue
            column = min(
                aligned, key=lambda b: min(abs(b.bbox.y1 - t.y0), abs(b.bbox.y0 - t.y1))
            ).bbox
            column_blocks = [
                b for b in blocks if b.bbox.x0 >= column.x0 - 4 and b.bbox.x1 <= t.x1 + 2
            ]
            barriers = [b.bbox for b in column_blocks if b.block_id not in parts and b != tag]
            top = max([0.0, t.y0 - 80, *(b.y1 for b in barriers if b.y1 <= t.y0)])
            bottom = min([page.height, t.y1 + 80, *(b.y0 for b in barriers if b.y0 >= t.y1)])
            eligible = [
                b
                for b in column_blocks
                if b.block_id in parts
                and b.bbox.x1 <= t.x0 + 1
                and top <= b.bbox.y0
                and b.bbox.y1 <= bottom
            ]
            near = _connected_parts(eligible, t.y0, t.y1)
            if not any(b.kind == "formula" or "=" in b.text for b in near):
                continue
            members = sorted([tag, *near], key=lambda b: b.reading_order)
            box = BBox(
                x0=max(0, min(b.bbox.x0 for b in members) - 2),
                x1=min(page.width, t.x1 + 2),
                y0=max(top, min(b.bbox.y0 for b in members) - 2),
                y1=min(bottom, max(b.bbox.y1 for b in members) + 4),
            )
            # Keep ambiguous prose, graphics and competing displays untouched.
            member_ids = {b.block_id for b in members}
            other_boxes = [b.bbox for b in blocks if b.block_id not in member_ids]
            if any(_touches(box, b) for b in [*other_boxes, *graphics.get(page.page_index, [])]):
                continue
            if any(
                _touches(box, g.box) and g.members[0].page_index == page.page_index for g in groups
            ):
                continue
            groups.append(DisplayEquation("display-" + tag.block_id, box, members))
    return groups

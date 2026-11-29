"""Group numbered bibliography entries from their visible hanging indents."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from paper_assistant.documents.layout_regions import within_region
from paper_assistant.research.edition_numbered_lists import (
    REFERENCE_MARKER,
    bibliography_blocks,
    first_row,
    merge_numbered_parts,
)
from paper_assistant.schemas.documents import BBox, ParsedBlock, ParsedDocument


# Compact a typeset address only when the host, slash and path identify the
# whole run. A trailing publication sentence must remain outside the URL.
_WRAPPED_URL = re.compile(
    r"\b(?:www\.\s*|https?://)(?:[\w-]+\.\s*)+[A-Za-z]{2,}/"
    r"[\w/~%?#=&+-]+(?:\.(?:\s*(?:html?|pdf|php|aspx?)\b|[\w-]+))*",
    re.ASCII | re.IGNORECASE,
)


def repair_reference_wraps(
    merged: ParsedBlock, parts: list[ParsedBlock], source_words: set[str]
) -> ParsedBlock:
    if merged.formulas:
        return merged
    text = merged.text
    for left, right in zip(parts, parts[1:]):
        a = re.search(r"([A-Za-z]{2,})-$", left.text)
        b = re.match(r"([a-z]{2,})\b", right.text)
        if a and b and a[1] + b[1] in source_words and a[1] + "-" + b[1] not in source_words:
            text = re.sub(r"\b" + re.escape(a[1] + "-" + b[1]) + r"\b", a[1] + b[1], text)
    text = _WRAPPED_URL.sub(lambda m: re.sub(r"\s+", "", m[0]), text)
    if text == merged.text:
        return merged
    return merged.model_copy(update={"text": text, "raw_text": text, "raw_to_normalized": None})


def joined_reference_translation(
    original: list[ParsedBlock], merged: ParsedBlock, saved: dict[str, dict[str, Any]]
) -> str | None:
    """Reuse independently translated fields only when the input, punctuation and digits agree."""
    from paper_assistant.research.translation import guard_translation

    if (len(original) < 2 or any(p.formulas for p in original)
            or " ".join(p.text for p in original) != merged.text):
        return None
    targets = []
    for index, part in enumerate(original):
        value = saved.get(part.block_id, {})
        target = value.get("translated", "").strip()
        if not target or value.get("context_sha256") or guard_translation(part, target):
            return None
        if index < len(original) - 1:
            # An author list followed by its title or a title followed by its
            # subtitle is independent. Mid-sentence and split-word boundaries
            # can duplicate or omit a clause even with valid numeric guards.
            if not part.text.endswith((":","：")) or not target.endswith((":","：")):
                return None
        targets.append(target)
    joined = "".join(targets)
    return None if guard_translation(merged, joined) else joined


def reference_indents(page: Any, blocks: list[ParsedBlock], protected: list[BBox]) -> dict[str, tuple[float, float]]:
    """Measure the first content glyph independently of marker width and parser whitespace."""
    result = {}
    for block in blocks:
        match = REFERENCE_MARKER.match(block.text)
        if not match or within_region(block.bbox, protected):
            continue
        marker = match[1]
        row = first_row(page, block.bbox)
        printed = "".join(c["text"] for c in row)
        if printed.startswith(marker) and len(row) > len(marker):
            first = row[len(marker)]
            result[block.block_id] = first["x0"], first["size"]
    return result


def _column(block: ParsedBlock, width: float) -> int:
    return int(block.bbox.x0 >= width / 2)


def group_references(
    doc: ParsedDocument, indents: dict[str, tuple[float, float]], regions: dict[int, list[BBox]]
) -> tuple[list[ParsedBlock], dict[str, list[dict[str, Any]]]]:
    blocks = doc.blocks
    references = bibliography_blocks(blocks)
    heads = {key: value for key, value in indents.items() if key in references}
    if not heads:
        return blocks, {}
    source_words = {m[0] for b in blocks for m in re.finditer(r"[A-Za-z]+(?:-[A-Za-z]+)*", b.text)}
    pages = {p.page_index: p for p in doc.pages}

    def location(b: ParsedBlock) -> tuple[int, int]:
        return b.page_index, _column(b, pages[b.page_index].width)

    # An entry continued in a different column must match the indent of an
    # independently numbered entry there. Full-width pages use the same test.
    column_indents = defaultdict(list)
    margin_pages = defaultdict(set)
    for b in blocks:
        if b.block_id in heads:
            column_indents[location(b)].append(heads[b.block_id][0])
        if b.bbox.y1 < pages[b.page_index].height * .16 or b.bbox.y0 > pages[b.page_index].height * .84:
            margin_pages[re.sub(r"\d+", "#", b.text.strip())].add(b.page_index)

    def marginal(b: ParsedBlock) -> bool:
        height = pages[b.page_index].height
        if b.bbox.y1 >= height * .16 and b.bbox.y0 <= height * .84:
            return False
        key = re.sub(r"\d+", "#", b.text.strip())
        return key == "#" or len(margin_pages[key]) >= 2

    replacements = {}
    consumed = set()
    groups = {}
    for i, head in enumerate(blocks):
        if head.block_id not in heads:
            continue
        indent, size = heads[head.block_id]
        parts = [head]
        for tail in blocks[i + 1:]:
            if marginal(tail) and tail.block_id not in heads:
                continue
            if (tail.block_id not in references or tail.kind != "text"
                    or REFERENCE_MARKER.match(tail.text) or within_region(tail.bbox, regions.get(tail.page_index, []))):
                break
            last = parts[-1]
            current = location(tail)
            if current == location(last):
                if not (-2 <= tail.bbox.y0 - last.bbox.y1 <= size * .85
                        and abs(tail.bbox.x0 - indent) <= 2.5):
                    break
            else:
                # Require a move forward in reading order, back towards the
                # top of a page, and an independently observed hanging indent.
                if (current <= location(last) or tail.page_index > last.page_index + 1
                        or tail.bbox.y0 >= last.bbox.y0
                        or (tail.page_index != head.page_index and tail.formulas)):
                    break
                candidates = column_indents[current]
                if not candidates and current[1] == location(last)[1]:
                    candidates = [indent]
                if not any(abs(tail.bbox.x0 - x) <= 2.5 for x in candidates):
                    break
                indent = tail.bbox.x0
            parts.append(tail)
        merged = repair_reference_wraps(merge_numbered_parts(parts), parts, source_words)
        first_column = [part.bbox for part in parts if location(part) == location(head)]
        bounds = BBox(x0=min(b.x0 for b in first_column), y0=min(b.y0 for b in first_column),
                      x1=max(b.x1 for b in first_column), y1=max(b.y1 for b in first_column))
        replacements[head.block_id] = merged.model_copy(update={"bbox": bounds})
        consumed.update(p.block_id for p in parts[1:])
        groups[head.block_id] = [
            {"block_id": p.block_id, "page_index": p.page_index, "column_index": location(p)[1],
             "bbox": p.bbox.model_dump()} for p in parts
        ]
    return [replacements.get(b.block_id, b) for b in blocks if b.block_id not in consumed], groups

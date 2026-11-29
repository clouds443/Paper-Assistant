"""Reconstruct hanging numbered paragraphs from the source PDF's glyphs."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from paper_assistant.documents.layout_regions import within_region
from paper_assistant.documents.parser import _BlockDraft, _page_lines, normalize_text
from paper_assistant.schemas.documents import BBox, ParsedBlock

NUMBERED_MARKER = re.compile(r"^(\([0-9]+\)|[0-9]+[.)])\s+")
REFERENCE_MARKER = re.compile(r"^(\[\d+\]|\(\d+\)|\d+[.)])(?=\s|[A-Z])\s*")
_REFERENCES = re.compile(
    r"(?:[\d.]+\s+)?(?:references|bibliography|literature cited|works cited|参考文献)", re.I
)


def bibliography_blocks(blocks: list[ParsedBlock]) -> set[str]:
    """Reference entries can have exactly the same hanging geometry as body lists."""
    result = set()
    in_references = False
    for block in sorted(blocks, key=lambda b: (b.page_index, b.reading_order)):
        if _REFERENCES.fullmatch(block.text.strip().rstrip(":：")):
            in_references = True
        elif block.kind == "heading" and not REFERENCE_MARKER.match(block.text):
            in_references = False
        if in_references:
            result.add(block.block_id)
    return result


def first_row(page: Any, box: BBox) -> list[dict[str, Any]]:
    glyphs = [
        c
        for c in page.chars
        if c["upright"]
        and c["text"].strip()
        and box.x0 <= (c["x0"] + c["x1"]) / 2 <= box.x1
        and box.y0 <= (c["top"] + c["bottom"]) / 2 <= box.y1
    ]
    if not glyphs:
        return []
    top = min(c["top"] for c in glyphs)
    return sorted((c for c in glyphs if c["top"] <= top + c["size"] * 0.4), key=lambda c: c["x0"])


def _style(chars: list[dict[str, Any]]) -> tuple[str, float]:
    styles = Counter((c["fontname"], round(c["size"], 1)) for c in chars)
    return styles.most_common(1)[0][0]


def _split_outdented_tail(
    page: Any, block: ParsedBlock, indent: float
) -> tuple[ParsedBlock, ParsedBlock] | None:
    """Partition a parser block when its indented opening returns to the body margin."""
    box = block.bbox
    left, top, right, bottom = page.bbox
    crop = page.crop(
        (
            max(left, box.x0 - 0.1),
            max(top, box.y0 - 0.1),
            min(right, box.x1 + 0.1),
            min(bottom, box.y1 + 0.1),
        )
    )
    lines = _page_lines(crop)
    split = next((i for i, line in enumerate(lines) if line.x0 < indent - 1.5), 0)
    if not split or any(abs(line.x0 - indent) > 1.5 for line in lines[:split]):
        return None
    if max(line.bottom for line in lines[:split]) > min(line.top for line in lines[split:]):
        return None
    opening, body = (_BlockDraft(lines=group) for group in (lines[:split], lines[split:]))
    prefix, _ = normalize_text(opening.raw_text())
    if not block.text.startswith(prefix + " "):
        return None
    cut = len(prefix) + 1
    if any(f.start_char < cut and f.end_char > len(prefix) for f in block.formulas):
        return None

    def portion(draft: _BlockDraft, start: int, text: str) -> ParsedBlock:
        x0, y0, x1, y1 = draft.bbox()
        formulas = [f for f in block.formulas if start <= f.start_char < start + len(text)]
        return block.model_copy(
            update={
                "text": text,
                "raw_text": text,
                "raw_to_normalized": None,
                "bbox": BBox(x0=x0, y0=y0, x1=x1, y1=y1),
                "formulas": [
                    f.model_copy(
                        update={
                            "label": i,
                            "start_char": f.start_char - start,
                            "end_char": f.end_char - start,
                        }
                    )
                    for i, f in enumerate(formulas, 1)
                ],
            }
        )

    return portion(opening, 0, prefix), portion(body, cut, block.text[cut:])


def merge_numbered_parts(parts: list[ParsedBlock]) -> ParsedBlock:
    text = ""
    formulas = []
    for part in parts:
        if text:
            # Apply the parser's lexical wrap rules at this newly recovered
            # line boundary. Preserve any formula that owns the terminal glyph.
            left = re.search(r"[A-Za-z]{2,}-$", text)
            right = re.match(r"[a-z]{2,}", part.text)
            if left and right and not any(f.end_char == len(text) for f in formulas):
                word, _ = normalize_text(left[0] + "\n" + right[0])
                text = text[: left.start()] + word[: -len(right[0])]
            else:
                text += " "
        for formula in part.formulas:
            formulas.append(
                formula.model_copy(
                    update={
                        "label": len(formulas) + 1,
                        "start_char": len(text) + formula.start_char,
                        "end_char": len(text) + formula.end_char,
                    }
                )
            )
        text += part.text
    bounds = BBox(
        x0=min(p.bbox.x0 for p in parts),
        y0=min(p.bbox.y0 for p in parts),
        x1=max(p.bbox.x1 for p in parts),
        y1=max(p.bbox.y1 for p in parts),
    )
    return parts[0].model_copy(
        update={
            "kind": "list",
            "heading_level": None,
            "text": text,
            "raw_text": text,
            "raw_to_normalized": None,
            "bbox": bounds,
            "formulas": formulas,
        }
    )


def join_numbered_lists(
    page: Any,
    blocks: list[ParsedBlock],
    protected: list[BBox],
    references: set[str],
) -> tuple[list[ParsedBlock], dict[str, list[dict[str, Any]]]]:
    ordered = sorted(blocks, key=lambda b: b.reading_order)
    result = []
    groups = {}
    i = 0
    while i < len(ordered):
        head = ordered[i]
        i += 1
        result.append(head)
        marker = NUMBERED_MARKER.match(head.text)
        if (
            not marker
            or head.block_id in references
            or head.kind not in {"heading", "list", "text"}
            or within_region(head.bbox, protected)
        ):
            continue
        row = first_row(page, head.bbox)
        # Verify the visible ordinal and derive where the first word actually
        # starts, independently of any spaces that the parser inserted.
        prefix = marker[1]
        if "".join(c["text"] for c in row[: len(prefix)]) != prefix or len(row) <= len(prefix):
            continue
        content = row[len(prefix) :]
        indent = content[0]["x0"]
        style = _style(content)
        # A bold run-in label can occupy most of the first line. The phrase
        # beginning its explanation uses the same face as the continuation.
        last_letter = next((c for c in reversed(content) if c["text"].isalpha()), content[-1])
        styles = {style, _style([last_letter])}
        parts = [head]
        while i < len(ordered):
            tail = ordered[i]
            if (
                tail.kind != "text"
                or not tail.text
                or NUMBERED_MARKER.match(tail.text)
                or parts[-1].text.endswith((".", "!", "?", "。", "！", "？"))
                or not -1 <= tail.bbox.y0 - parts[-1].bbox.y1 <= style[1] * 0.6
                or within_region(tail.bbox, protected)
            ):
                break
            following = first_row(page, tail.bbox)
            if (
                not following
                or abs(following[0]["x0"] - indent) > 1.5
                or _style(following) not in styles
            ):
                break
            if tail.bbox.x0 < indent - 1.5:
                split = _split_outdented_tail(page, tail, indent)
                if split:
                    prefix, ordered[i] = split
                    parts.append(prefix)
                break
            parts.append(tail)
            i += 1
        if len(parts) > 1:
            result[-1] = merge_numbered_parts(parts)
            groups[head.block_id] = [
                {"block_id": b.block_id, "bbox": b.bbox.model_dump()} for b in parts
            ]
    return (result if groups else blocks), groups

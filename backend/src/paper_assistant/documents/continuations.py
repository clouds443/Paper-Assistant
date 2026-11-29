"""Source-local context for sentences split across columns and pages.

Blocks retain their original page and coordinates. Links provide read-only
context, never replace the text being translated or enlarge a requested scope.
"""
from __future__ import annotations

import re
from itertools import pairwise
from typing import Literal

from pydantic import Field

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.documents import ParsedBlock, ParsedDocument

CONTEXT_REVISION = "1"


class SourceFragment(Contract):
    block_id: str
    page_index: int = Field(ge=0)
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)


class ContinuationLink(Contract):
    left: SourceFragment
    right: SourceFragment
    boundary: Literal["block", "column", "page"]
    decision: Literal["accepted", "needs_review"] = "accepted"
    rule_revision: str = CONTEXT_REVISION


class ContextFragment(Contract):
    source: SourceFragment
    text: str


class TranslationContext(Contract):
    before: list[ContextFragment] = Field(default_factory=list)
    after: list[ContextFragment] = Field(default_factory=list)
    rule_revision: str = CONTEXT_REVISION


def continuation_links(parsed: ParsedDocument, *, selection: bool = False) -> list[ContinuationLink]:
    pages = {page.page_index: page for page in parsed.pages}
    # Preserve headings as barriers; graph labels, page numbers, and publisher
    # footers do not interrupt the main prose stream.
    stream = sorted((block for block in parsed.blocks if block.kind == "heading" or _prose(block)),
                    key=lambda block: (block.page_index, block.reading_order))
    links = []
    for left, right in pairwise(stream):
        if left.kind == "heading" or right.kind == "heading" or _finished(left.text):
            continue
        if re.match(r"^\s*\[\d+\]", right.text):
            continue  # Bibliography records are not sentence continuations.
        if selection and (left.page_index != right.page_index or right.reading_order != left.reading_order + 1):
            continue  # A disjoint selection must never jump over omitted material.
        page = pages[left.page_index]
        boundary: Literal["block", "column", "page"]
        if right.page_index == left.page_index + 1:
            height = pages[right.page_index].height
            below_caption = (right.bbox.y0 < height * .75 and re.match(r"^[a-z]", right.text)
                             and any(b.kind == "caption" and 0 <= right.bbox.y0 - b.bbox.y1 <= 36
                                     and b.bbox.x0 <= (right.bbox.x0 + right.bbox.x1) / 2 <= b.bbox.x1
                                     for b in parsed.blocks_for_page(right.page_index)))
            if left.bbox.y1 < page.height * .78 or (right.bbox.y0 > height * .52 and not below_caption):
                continue
            boundary = "page"
        elif right.page_index != left.page_index:
            continue
        elif left.bbox.x1 <= page.width * .52 and right.bbox.x0 >= page.width * .48:
            if left.bbox.y1 < page.height * .75 or right.bbox.y0 > page.height * .25:
                continue
            boundary = "column"
        else:
            same_column = abs(left.bbox.x0 - right.bbox.x0) < 24
            gap = right.bbox.y0 - left.bbox.y1
            if not same_column or not -1 <= gap <= 16 or not re.match(r"^[a-z0-9(]", right.text):
                continue
            boundary = "block"
        links.append(ContinuationLink(left=_fragment(left, tail=True), right=_fragment(right, tail=False),
                                      boundary=boundary))
    return links


def continuation_contexts(parsed: ParsedDocument, links: list[ContinuationLink], *,
                          selection: bool = False) -> dict[str, TranslationContext]:
    result: dict[str, TranslationContext] = {}
    authorized = continuation_links(parsed, selection=selection)
    seen_left: set[str] = set()
    seen_right: set[str] = set()
    for link in links:
        left = _validate_fragment(parsed, link.left)
        right = _validate_fragment(parsed, link.right)
        if (left.page_index, left.reading_order) >= (right.page_index, right.reading_order):
            raise ValueError("context source order is reversed")
        if link.decision != "accepted":
            continue
        if link not in authorized:
            raise ValueError("context link is not authorized by the selected source stream")
        if left.block_id in seen_left or right.block_id in seen_right:
            raise ValueError("context source has ambiguous continuations")
        seen_left.add(left.block_id)
        seen_right.add(right.block_id)
        result.setdefault(left.block_id, TranslationContext()).after.append(
            ContextFragment(source=link.right, text=_context_text(right, link.right)))
        result.setdefault(right.block_id, TranslationContext()).before.append(
            ContextFragment(source=link.left, text=_context_text(left, link.left)))
    return result


def validate_translation_context(parsed: ParsedDocument, context: TranslationContext) -> None:
    """Validate bounded canonical masked fragments against the actual scoped source.

    Pipeline batches retain scoped original blocks alongside temporary split units.
    Never trust persisted/supplied context text to stand in for these sources.
    """
    if context.rule_revision != CONTEXT_REVISION:
        raise ValueError("invalid context rule revision")
    for fragments, tail in ((context.before, True), (context.after, False)):
        if len(fragments) > 1:
            raise ValueError("context source has ambiguous continuations")
        for fragment in fragments:
            block = _validate_fragment(parsed, fragment.source)
            if fragment.source != _fragment(block, tail=tail):
                raise ValueError("context source is not the bounded canonical fragment")
            if fragment.text != _context_text(block, fragment.source).strip():
                raise ValueError("context text does not match the protected source fragment")


def _prose(block: ParsedBlock) -> bool:
    text = block.text.strip()
    return (block.kind == "text" and len(re.findall(r"[A-Za-z]{2,}", text)) >= 3
            and block.bbox.height < block.bbox.width * 3
            and not re.search(r"authorized licensed use|downloaded on|all rights reserved|IEEE International Conference", text, re.I)
            and not re.match(r"^\s*\[\d+\]", text))


def _finished(text: str) -> bool:
    return bool(re.search(r"[.!?;:\u3002\uff01\uff1f\uff1b\uff1a][\s\]\)\u2019\u201d]*$", text))


def _sentence_stops(text: str) -> list[int]:
    stops = []
    for match in re.finditer(r"[.!?\u3002\uff01\uff1f](?:\s+|$)", text):
        prefix = text[:match.start()]
        if re.search(r"\b(?:Fig|Figs|Eq|Eqs|Dr|Mr|Mrs|Prof|al|e\.g|i\.e)$", prefix, re.I):
            continue
        stops.append(match.start()+1)
    return stops


def _fragment(block: ParsedBlock, *, tail: bool) -> SourceFragment:
    stops = _sentence_stops(block.text)
    start, end = 0, len(block.text)
    if tail:
        start = stops[-1] if stops else 0
        start = max(start, end-500)
        while start < end and block.text[start].isspace():
            start += 1
    else:
        end = min(stops[0] if stops else len(block.text), 500)
    # Formula boundaries are indivisible. Context contains only an opaque label.
    for formula in block.formulas:
        if formula.start_char < start < formula.end_char:
            start = formula.start_char
        if formula.start_char < end < formula.end_char:
            end = formula.end_char
    return SourceFragment(block_id=block.block_id,page_index=block.page_index,start_char=start,end_char=end)


def _validate_fragment(parsed: ParsedDocument, source: SourceFragment) -> ParsedBlock:
    block = parsed.block(source.block_id)
    if (block is None or block.page_index != source.page_index or source.start_char < 0
            or source.start_char >= source.end_char
            or source.end_char > len(block.text)):
        raise ValueError("invalid context source range or page")
    try:
        # model_copy can bypass schema validation when constructing model units.
        # Never mask source content using a corrupt/overlapping formula map.
        ParsedBlock.model_validate(block.model_dump())
    except ValueError as exc:
        raise ValueError("invalid context source formula metadata") from exc
    for formula in block.formulas:
        if (formula.start_char < source.start_char < formula.end_char
                or formula.start_char < source.end_char < formula.end_char):
            raise ValueError("context source cuts a formula")
    return block


def _context_text(block: ParsedBlock, source: SourceFragment) -> str:
    pieces = []
    cursor = source.start_char
    for formula in sorted(block.formulas, key=lambda value: value.start_char):
        if source.start_char <= formula.start_char and formula.end_char <= source.end_char:
            pieces.extend([block.text[cursor:formula.start_char], "〈原公式〉"])
            cursor = formula.end_char
    pieces.append(block.text[cursor:source.end_char])
    value = "".join(pieces)
    if re.search(r"\(cid:\d+\)|\ufffd", value):
        raise ValueError("context source contains unprotected formula text")
    return value

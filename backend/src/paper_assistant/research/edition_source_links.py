"""Rejoin visible, line-wrapped addresses using overlapping PDF link annotations."""
from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable

from paper_assistant.research.edition_source_roles import ADDRESS
from paper_assistant.schemas.documents import ParsedBlock


def _join_links(block: ParsedBlock, addresses: set[str]) -> ParsedBlock:
    positions = [i for i, ch in enumerate(block.text) if not ch.isspace()]
    compact = "".join(block.text[i] for i in positions)
    drop = set()
    for address in addresses:
        pos = compact.find(address)
        while pos != -1:
            start, end = positions[pos], positions[pos + len(address) - 1] + 1
            visible = block.text[start:end]
            if (visible != address
                    and not any(f.start_char < end and start < f.end_char for f in block.formulas)
                    and ADDRESS.match(address + block.text[end:])[0] == address):
                drop.update(i for i in range(start, end) if block.text[i].isspace())
            pos = compact.find(address, pos + len(address))
    if not drop:
        return block
    removed = sorted(drop)
    formulas = [f.model_copy(update={
        "start_char": f.start_char - bisect_left(removed, f.start_char),
        "end_char": f.end_char - bisect_left(removed, f.end_char),
    }) for f in block.formulas]
    raw_map = block.raw_to_normalized or range(len(block.text))
    return block.model_copy(update={
        "text": "".join(ch for i, ch in enumerate(block.text) if i not in drop),
        "raw_text": block.raw_text or block.text,
        "raw_to_normalized": [index for i, index in enumerate(raw_map) if i not in drop],
        "formulas": formulas,
    })


def restore_link_wraps(blocks: list[ParsedBlock], annotations: Iterable[dict]) -> list[ParsedBlock]:
    links = []
    for annotation in annotations:
        uri = annotation.get("uri")
        if not isinstance(uri, str):
            continue
        address = uri.removeprefix("mailto:")
        if ADDRESS.fullmatch(address):
            links.append((address, annotation))
    if not links:
        return blocks
    corrected = []
    for block in blocks:
        box = block.bbox
        visible = {address for address, area in links if box.x0 < area["x1"] and area["x0"] < box.x1
                   and box.y0 < area["bottom"] and area["top"] < box.y1}
        corrected.append(_join_links(block, visible) if visible else block)
    return corrected if any(a is not b for a, b in zip(blocks, corrected, strict=True)) else blocks

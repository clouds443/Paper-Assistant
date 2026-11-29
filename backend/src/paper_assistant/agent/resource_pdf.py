"""Associate local PDF URI annotations with their printed labels and reading blocks."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pdfplumber
from pdfminer.pdfparser import PDFSyntaxError
from pdfplumber.utils.text import extract_text

from paper_assistant.external_resources.types import public_url
from paper_assistant.research.edition_source_text import join_title_lines
from paper_assistant.schemas.documents import BBox, ParsedBlock, ParsedDocument


def resource_paragraphs(
    parsed: ParsedDocument, annotated: dict[str, str],
) -> Iterator[tuple[ParsedBlock, str, str]]:
    """Restore slash-delimited wraps and proximity without joining the two columns."""
    blocks = sorted(parsed.blocks, key=lambda b: (b.page_index, b.reading_order))
    texts: dict[str, str] = {}
    previous: dict[str, str] = {}
    page_blocks: list[ParsedBlock] = []
    for block in blocks:
        box = block.bbox
        if page_blocks and page_blocks[-1].page_index != block.page_index:
            page_blocks.clear()
        above = max((b for b in page_blocks if -1 <= box.y0 - b.bbox.y1 <= 18
                     and min(b.bbox.x1, box.x1) > max(b.bbox.x0, box.x0)),
                    key=lambda b: (b.bbox.y1, -abs(b.bbox.x0 - box.x0)), default=None)
        value = annotated.get(block.block_id, block.raw_text or block.text).strip()
        if above:
            previous[block.block_id] = above.block_id
            last = texts[above.block_id]
            if re.search(r"https?://[^\s<>]+$", last, re.I):
                segment = re.match(r"[\w./%-]+" if last.endswith("/") else r"/[\w./%-]+", value)
                if segment:
                    texts[above.block_id] += segment.group()
                    value = value[segment.end():].lstrip()
        value = re.sub(r"(https?://[^\s<>]+)\n\s*(/[\w.-]+)", r"\1\2", value, flags=re.I)
        texts[block.block_id] = re.sub(r"(https?://[^\s<>]+/)\n\s*([\w.-]+)", r"\1\2", value, flags=re.I)
        page_blocks.append(block)
    for block in blocks:
        context = texts.get(previous.get(block.block_id, ""), "")
        yield block, " ".join(context.splitlines()[-2:])[-200:], texts[block.block_id]


def _inside(char: dict[str, Any], left: float, top: float, right: float, bottom: float) -> bool:
    x = (char["x0"] + char["x1"]) / 2
    y = (char["top"] + char["bottom"]) / 2
    return bool(left <= x < right and top <= y < bottom)


def _annotated_text(
    page: Any, box: BBox, links: list[dict[str, Any]],
) -> str | None:
    chars = [char for char in page.chars if _inside(char, box.x0, box.y0, box.x1, box.y1)]
    substitutions: dict[int, str] = {}
    for link in links:
        indices = [i for i, char in enumerate(chars)
                   if _inside(char, link["x0"], link["top"], link["x1"], link["bottom"])]
        if not indices:
            continue
        target = public_url(link["uri"])
        label = extract_text([chars[i] for i in indices]).strip()
        # Preserve descriptive labels (e.g. "our code") but never generate a
        # second outbound target from visible text underneath a URI annotation.
        if "://" in label or label.startswith("/") or (target and label in target):
            label = ""
        first = min(indices, key=lambda i: (round(chars[i]["top"], 1), chars[i]["x0"]))
        substitutions.update(dict.fromkeys(indices, ""))
        substitutions[first] = f" {label} {target or ''} "
    if not substitutions:
        return None
    glyphs = [{**char, "text": substitutions[i]} if i in substitutions else char
              for i, char in enumerate(chars) if substitutions.get(i) != ""]
    return str(extract_text(glyphs, x_tolerance_ratio=.1))


def pdf_resource_fields(
    path: Path, parsed: ParsedDocument, title: str,
) -> tuple[str, dict[str, str]]:
    paragraphs: dict[str, str] = {}
    try:
        with pdfplumber.open(path) as pdf:
            for index, page in enumerate(pdf.pages):
                blocks = parsed.blocks_for_page(index)
                if index == 0 and blocks:
                    merged = join_title_lines(page, blocks)
                    if len(merged) < len(blocks):
                        for block in merged:
                            # Only extend a title whose initial printed line the
                            # catalogue already identified. Keep manual titles.
                            if block.kind == "heading" and block.text.startswith(title + " "):
                                title = block.text
                                break
                annotations = page.hyperlinks
                for block in blocks if annotations else ():
                    box = block.bbox
                    links = [a for a in annotations if isinstance(a.get("uri"), str)
                             and box.x0 < a["x1"] and a["x0"] < box.x1
                             and box.y0 < a["bottom"] and a["top"] < box.y1]
                    if links and (text := _annotated_text(page, box, links)) is not None:
                        paragraphs[block.block_id] = text
                page.close()
    except (OSError, ValueError, PDFSyntaxError):
        # Historical/OCR parses can still supply printed links without usable annotations.
        pass
    return title, paragraphs

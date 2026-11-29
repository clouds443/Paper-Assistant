"""Inventory for a reflowed Chinese full-text edition, in source PDF points."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from itertools import pairwise
from pathlib import Path
from typing import Any

import pdfplumber
from pdfminer.layout import LTChar, LTCurve, LTFigure, LTImage

from paper_assistant.documents.layout_regions import (
    page_graphical_regions,
    page_table_regions,
    within_region,
)
from paper_assistant.exports.chinese_edition import EditionItem, InlineCrop, ItemKind
from paper_assistant.research.edition_arxiv import (
    arxiv_note,
    restore_arxiv_blocks,
    rotated_arxiv_imprints,
)
from paper_assistant.research.edition_bibliography import group_references, reference_indents
from paper_assistant.research.edition_columns import (
    repair_caption_columns,
    repair_fragmented_rows,
    repair_reference_columns,
)
from paper_assistant.research.edition_display_equations import (
    DISPLAY_METADATA,
    adjacent_displays,
    display_equations,
)
from paper_assistant.research.edition_footnotes import numbered_footnotes, protect_note_references
from paper_assistant.research.edition_grouped_tables import grouped_table_crops
from paper_assistant.research.edition_identifiers import SourceIdentifiers
from paper_assistant.research.edition_language import source_addresses, spell_identifier
from paper_assistant.research.edition_panel_labels import include_panel_labels
from paper_assistant.research.edition_source_links import restore_link_wraps
from paper_assistant.research.edition_source_roles import postal_mentions
from paper_assistant.research.edition_numbered_lists import (
    NUMBERED_MARKER,
    bibliography_blocks,
    join_numbered_lists,
    REFERENCE_MARKER,
)
from paper_assistant.research.edition_source_text import (
    complete_math_crops,
    join_title_lines,
    narrow_prose_formulas,
    protect_unit_powers,
    rejoin_superscript_rows,
)
from paper_assistant.research.publication_margins import publication_margins
from paper_assistant.schemas.documents import BBox, ParsedBlock, ParsedDocument


def _box(raw: dict[str, Any]) -> BBox:
    return BBox(x0=max(0, raw["x0"]), y0=max(0, raw["top"]), x1=raw["x1"], y1=raw["bottom"])


def _tuple(box: BBox) -> tuple[float, float, float, float]:
    return box.x0, box.y0, box.x1, box.y1


def _box_of(item: EditionItem) -> BBox:
    a, b, c, d = item.box
    return BBox(x0=a, y0=b, x1=c, y1=d)


def _contains(outer: BBox, inner: BBox) -> bool:
    return (
        outer.x0 <= inner.x0 + 0.1
        and outer.y0 <= inner.y0 + 0.1
        and outer.x1 >= inner.x1 - 0.1
        and outer.y1 >= inner.y1 - 0.1
    )


_CAPTION_START = re.compile(
    r"^(table|fig(?:ure)?\.?|表|图)\s*(?:\d+(?:[.-]\d+)*|[ivxlcdm]+|[一二三四五六七八九十百]+)"
    r"(?=$|[\s.:：。])",
    re.I,
)
_TABLE_NOTE = re.compile(
    r"^(?:[†‡*]+\s*\S|footnotes?\b|notes?\s*[:.]|(?:脚注|表注|注)\s*[：:])", re.I
)
_ISBN = re.compile(r"\b97[89](?:[- ]?\d){10}\b")
_DOI = re.compile(r"\bDOI\s*:\s*10\.\d{4,9}/", re.I)


def _is_imprint(kind: str, text: str, box: BBox, size: tuple[float, float]) -> bool:
    if kind not in {"text", "paragraph", "footnote"}:
        return False
    width, height = size
    if not (
        box.x1 < width * 0.08
        or box.x0 > width * 0.92
        or box.y0 > height * 0.88
        or box.y1 < height * 0.12
    ):
        return False
    return bool(
        re.match(r"^(?:原刊标识\s*[:：]|出版编号\s*[:：]?\s*97[89])", text)
        or (_ISBN.match(text) and re.search(r"©|copyright", text, re.I))
        or (_DOI.search(text) and _ISBN.search(text) and "©" in text)
    )


def _join_vertical_imprints(blocks: list[ParsedBlock], width: float) -> list[ParsedBlock]:
    """Recover the reading direction of a publisher's narrow, rotated margin strip."""
    strips: list[list[ParsedBlock]] = []
    for b in sorted(blocks, key=lambda r: (round(r.bbox.x0, 1), r.bbox.y0)):
        box = b.bbox
        if box.width > 16 or not (box.x1 < width * 0.08 or box.x0 > width * 0.92):
            continue
        if (
            not strips
            or abs(box.x0 - strips[-1][-1].bbox.x0) > 1
            or not -1 <= box.y0 - strips[-1][-1].bbox.y1 <= 12
        ):
            strips.append([])
        strips[-1].append(b)
    joined = {}
    removed: set[str] = set()
    for strip in strips:
        text = " ".join(b.text for b in strip)
        for candidate in (text, text[::-1]):
            if not (_DOI.search(candidate) and _ISBN.search(candidate) and "©" in candidate):
                continue
            bounds = BBox(
                x0=min(b.bbox.x0 for b in strip),
                y0=min(b.bbox.y0 for b in strip),
                x1=max(b.bbox.x1 for b in strip),
                y1=max(b.bbox.y1 for b in strip),
            )
            first = strip[0]
            joined[first.block_id] = first.model_copy(
                update={
                    "block_id": first.block_id + "-imprint",
                    "bbox": bounds,
                    "text": candidate,
                    "raw_text": candidate,
                }
            )
            removed.update(b.block_id for b in strip[1:])
            break
    return [joined.get(b.block_id, b) for b in blocks if b.block_id not in removed]


def _recover_lines(
    page: Any, blocks: list[ParsedBlock], covered: list[BBox], page_index: int
) -> list[ParsedBlock]:
    """Recover words in the rendered source that the paragraph parser did not assign."""
    found = []
    lines: list[list[dict[str, Any]]] = []
    for word in sorted(page.extract_words(), key=lambda w: (round(w["top"]), w["x0"])):
        bounds = _box(word)
        if within_region(bounds, covered):
            continue
        if (
            not lines
            or abs(word["top"] - lines[-1][-1]["top"]) > 2.5
            or word["x0"] - lines[-1][-1]["x1"] > 24
        ):
            lines.append([])
        lines[-1].append(word)
    for index, words in enumerate(lines):
        bounds = BBox(
            x0=min(w["x0"] for w in words),
            y0=min(w["top"] for w in words),
            x1=max(w["x1"] for w in words),
            y1=max(w["bottom"] for w in words),
        )
        text = " ".join(w["text"] for w in words)
        found.append(
            ParsedBlock(
                block_id=f"source-p{page_index}-l{index}",
                page_index=page_index,
                reading_order=len(blocks) + index,
                kind="text",
                bbox=bounds,
                text=text,
                raw_text=text,
            )
        )
    return _join_vertical_imprints(found, page.width)


def _reading_order(original: list[ParsedBlock], recovered: list[ParsedBlock]) -> list[ParsedBlock]:
    """Place supplemental lines beside their nearest original block in the same column."""
    original = sorted(original, key=lambda b: b.reading_order)
    pending: dict[int, list[ParsedBlock]] = defaultdict(list)
    for new in recovered:
        rect = new.bbox
        candidates = [
            (i, b) for i, b in enumerate(original) if b.bbox.x0 < rect.x1 and rect.x0 < b.bbox.x1
        ]
        if candidates:
            i, block = min(
                candidates,
                key=lambda pair: min(
                    abs(pair[1].bbox.y0 - rect.y1), abs(pair[1].bbox.y1 - rect.y0)
                ),
            )
            insertion = i + int(rect.y0 >= block.bbox.y0)
        else:
            insertion = len(original)
        pending[insertion].append(new)
    ordered = []
    for i in range(len(original) + 1):
        ordered.extend(sorted(pending[i], key=lambda b: (b.bbox.y0, b.bbox.x0)))
        ordered.extend(original[i : i + 1])
    return [b.model_copy(update={"reading_order": i}) for i, b in enumerate(ordered)]


def _prose_boundary(block: ParsedBlock) -> bool:
    if block.kind in {"caption", "heading"}:
        return True
    return (
        block.kind == "text" and len(re.findall(r"[A-Za-z]{2,}|[\u4e00-\u9fff]", block.text)) >= 5
    )


def _column_overlap(a: BBox, b: BBox) -> float:
    return max(0.0, min(a.x1, b.x1) - max(a.x0, b.x0)) / max(0.01, min(a.width, b.width))


def _source_figure_forms(
    page: Any, blocks: list[ParsedBlock], regions: list[tuple[ItemKind, BBox]]
) -> list[tuple[ItemKind, BBox]]:
    """Recover a clipped diagram from the source PDF's own grouped, painted objects."""
    captions = [b for b in blocks if re.match(r"^(?:Fig(?:ure)?\.?|图)\s*\d+\b", b.text, re.I)]
    if not captions:
        return regions
    children = list(page.layout)
    external_text = [
        node for node in children if isinstance(node, LTChar) and node.get_text().strip()
    ]
    for form in (node for node in children if isinstance(node, LTFigure)):
        # Separate raster images already carry their placement. This recovery is
        # for a vector illustration with several drawn objects in a single Form.
        marks = [obj for obj in form if isinstance(obj, (LTCurve, LTChar, LTImage, LTFigure))]
        if sum(isinstance(obj, LTCurve) for obj in marks) < 3:
            continue
        x0 = max(0, form.x0, min(obj.x0 for obj in marks) - 1)
        y0 = max(0, page.height - form.y1, page.height - max(obj.y1 for obj in marks) - 1)
        x1 = min(page.width, form.x1, max(obj.x1 for obj in marks) + 1)
        y1 = min(page.height, page.height - form.y0, page.height - min(obj.y0 for obj in marks) + 1)
        if x1 - x0 < 40 or y1 - y0 < 25 or (x1 - x0) * (y1 - y0) > 0.85 * page.width * page.height:
            continue
        box = BBox(x0=x0, y0=y0, x1=x1, y1=y1)
        # The source form is already present in full. Keeping the enclosing
        # drawing also preserves surrounding labels and nested bitmap pieces.
        if any(_contains(old, box) for kind, old in regions if kind == 'figure'):
            continue
        if not any(
            -1 <= b.bbox.y0 - y1 <= 35 and _column_overlap(box, b.bbox) >= 0.65 for b in captions
        ):
            continue
        # A Form may have a loose bounding box that includes surrounding page
        # text. Glyphs from the figure itself are children, not page-level text.
        if any(
            x0 < (c.x0 + c.x1) / 2 < x1 and y0 < page.height - (c.y0 + c.y1) / 2 < y1
            for c in external_text
        ):
            continue
        matched = []
        for kind, old in regions:
            overlap = max(0, min(x1, old.x1) - max(x0, old.x0)) * max(
                0, min(y1, old.y1) - max(y0, old.y0)
            )
            if (
                overlap >= 0.68 * old.width * old.height
                and overlap >= 0.055 * box.width * box.height
            ):
                matched.append((kind, old))
        if matched and any(k == "figure" for k, _ in matched):
            regions = [pair for pair in regions if pair not in matched] + [("figure", box)]
    return regions


def _combine_plot_detections(
    regions: list[tuple[ItemKind, BBox]], blocks: list[ParsedBlock]
) -> list[tuple[ItemKind, BBox]]:
    """Axes, subpanels and an inferred table can be detections of the same plot."""
    regions = list(regions)
    captions = [b for b in blocks if _CAPTION_START.match(b.text)]
    for caption in captions:
        label = _CAPTION_START.match(caption.text)
        if label[1].casefold() in {"table", "表"}:
            continue
        candidates = [
            (k, b)
            for k, b in regions
            if -1 <= caption.bbox.y0 - b.y1 <= 18 and _column_overlap(b, caption.bbox) >= 0.75
        ]
        if len(candidates) < 2 or not any(k == "figure" for k, _ in candidates):
            continue
        # Merge only detections joined by strong overlaps. Adjacent independent
        # panels, or multiple unrelated drawings near one caption, stay separate.
        component = [candidates[0][1]]
        for _ in candidates:
            for _, b in candidates:
                if b in component:
                    continue
                if any(
                    max(0, min(a.x1, b.x1) - max(a.x0, b.x0))
                    * max(0, min(a.y1, b.y1) - max(a.y0, b.y0))
                    >= 0.65 * min(a.width * a.height, b.width * b.height)
                    for a in component
                ):
                    component.append(b)
        if any(b not in component for _, b in candidates):
            continue
        union = BBox(
            x0=min(b.x0 for b in component),
            y0=min(b.y0 for b in component),
            x1=max(b.x1 for b in component),
            y1=max(b.y1 for b in component),
        )
        if any(_contains(union, b.bbox) for b in captions if b is not caption):
            continue
        regions = [(k, b) for k, b in regions if b not in component] + [("figure", union)]
    return regions


def _ruled_caption_tables(
    page: Any, blocks: list[ParsedBlock], regions: list[tuple[ItemKind, BBox]]
) -> tuple[list[ParsedBlock], list[tuple[ItemKind, BBox]]]:
    """Separate a centered, multiline table title from a ruled body on the source page."""
    labels = [
        b for b in blocks if re.fullmatch(r"TABLE\s+(?:\d+|[IVXLCDM]+)", b.text.strip(), re.I)
    ]
    titles = set()
    crops = []
    for label in labels:
        center = (label.bbox.x0 + label.bbox.x1) / 2
        bounds = [
            r
            for _, r in regions
            if r.x0 < center < r.x1
            and r.height >= 22
            and label.bbox.y1 - 1 <= r.y0 <= label.bbox.y1 + 95
            and abs((r.x0 + r.x1) / 2 - center) <= max(15, r.width * 0.12)
        ]
        if not bounds:
            continue
        candidate = min(bounds, key=lambda r: r.y0)
        # A line detector may falsely connect two stacked tables. Stop at the
        # next centered label in this column when choosing the bottom rule.
        bottom = min(
            [
                candidate.y1 + 3,
                *(
                    b.bbox.y0 - 1
                    for b in labels
                    if b.bbox.y0 > label.bbox.y1 and abs((b.bbox.x0 + b.bbox.x1) / 2 - center) < 15
                ),
            ]
        )
        rules = sorted(
            (
                e
                for e in page.lines
                if abs(e["top"] - e["bottom"]) < 1
                and label.bbox.y1 + 3 <= e["top"] <= bottom
                and e["x0"] < center < e["x1"]
                and abs((e["x0"] + e["x1"]) / 2 - center) <= 12
                and e["x1"] - e["x0"] >= candidate.width * 0.65
            ),
            key=lambda e: e["top"],
        )
        if len(rules) < 2 or rules[-1]["top"] - rules[0]["top"] < 15:
            continue
        top = rules[0]["top"]
        parts = sorted(
            (
                b
                for b in blocks
                if b != label
                and b.text.strip()
                and label.bbox.y1 - 1 <= b.bbox.y0
                and b.bbox.y1 <= top + 1
                and abs((b.bbox.x0 + b.bbox.x1) / 2 - center) <= 15
            ),
            key=lambda b: b.bbox.y0,
        )
        if not parts or any(b.bbox.y0 - a.bbox.y1 > 7 for a, b in pairwise([label, *parts])):
            continue
        if top - parts[-1].bbox.y1 > 15:
            continue
        x0 = min(e["x0"] for e in rules) - 1
        x1 = max(e["x1"] for e in rules) + 1
        crop = BBox(x0=max(0, x0), y0=top - 1, x1=x1, y1=rules[-1]["top"] + 1)
        # Keep only confirmed ruled tables with actual content between the rules.
        if not any(b.kind in {"table", "figure"} and _contains(crop, b.bbox) for b in blocks):
            continue
        crops.append((crop, [label, *parts]))
        titles.update(b.block_id for b in [label, *parts])
    if not crops:
        return blocks, regions

    def replaced(box: BBox) -> bool:
        for crop, parts in crops:
            if any(_contains(b.bbox, box) for b in parts) or _contains(crop, box):
                return True
            overlap = max(0, min(box.x1, crop.x1) - max(box.x0, crop.x0)) * max(
                0, min(box.y1, crop.y1) - max(box.y0, crop.y0)
            )
            if (
                overlap >= 0.60 * box.width * box.height
                and overlap >= 0.65 * crop.width * crop.height
            ):
                return True
        return False

    return (
        [b.model_copy(update={"kind": "caption"}) if b.block_id in titles else b for b in blocks],
        [(k, b) for k, b in regions if not replaced(b)] + [("table", crop) for crop, _ in crops],
    )


def _captioned_vector_region(
    region: BBox, page: Any, blocks: list[ParsedBlock], words: list[BBox]
) -> tuple[ItemKind, BBox]:
    """Include independent axis/legend text up to a numbered source caption.

    A plotted line, a text label and a raster legend may be three unrelated PDF
    objects. Use the caption and neighboring prose to bound the search. For a
    table identified as a vector cluster, require page ruling as corroboration.
    """
    ruling = {
        round(rule["top"])
        for rule in page.lines
        if region.y0 <= rule["top"] <= region.y1
        and abs(rule["top"] - rule["bottom"]) <= 1
        and min(rule["x1"], region.x1) - max(rule["x0"], region.x0) >= region.width * 0.65
    }
    candidates = []
    for block in blocks:
        label = _CAPTION_START.match(block.text)
        if block.kind != "caption" or not label or _column_overlap(region, block.bbox) < 0.75:
            continue
        box = block.bbox
        below = box.y0 > region.y0 and box.y1 > region.y1
        gap = box.y0 - region.y1 if below else region.y0 - box.y1
        table = label[1].lower() in {"table", "表"}
        if -12 <= gap <= 36 and (not table or len(ruling) >= 3):
            candidates.append((not table, below == table, abs(gap), below, block))
    if not candidates:
        return "figure", region
    figure, _, _, below, caption = min(candidates, key=lambda c: c[:3])
    kind: ItemKind = "figure" if figure else "table"

    # Direction matters where a caption sits between two neighboring charts.
    # Keep other-column prose and nearby section headings outside the crop.
    top = max(0, region.y0 - 6) if below else caption.bbox.y1
    bottom = caption.bbox.y0 if below else min(page.height, region.y1 + 6)
    for block in blocks:
        b = block.bbox
        if block == caption or not _prose_boundary(block) or _column_overlap(region, b) < 0.25:
            continue
        if b.y1 <= region.y0 + 4:
            top = max(top, b.y1)
        elif b.y0 >= region.y1 - 4:
            bottom = min(bottom, b.y0)
    if bottom <= top:
        return kind, region
    left, right = max(0, region.x0 - 32), min(page.width, region.x1 + 32)
    mid = page.width / 2
    # page_graphical_regions pads vector artwork horizontally by ten points.
    # A padding strip may straddle the gutter even when the drawing ends before it.
    if region.x1 - 10 <= mid and caption.bbox.x1 <= mid:
        right = min(right, mid)
    if region.x0 + 10 >= mid and caption.bbox.x0 >= mid:
        left = max(left, mid)
    labels = [b for b in words if b.x0 >= left and b.x1 <= right and b.y0 >= top and b.y1 <= bottom]
    return kind, BBox(
        x0=max(0, min([region.x0, *(b.x0 - 1.5 for b in labels)])),
        y0=max(top, min([region.y0, *(b.y0 - 1 for b in labels)])),
        x1=min(page.width, max([region.x1, *(b.x1 + 1.5 for b in labels)])),
        y1=min(bottom, max([region.y1, *(b.y1 + 1 for b in labels)])),
    )


def edition_inventory(
    source: Path, parsed: ParsedDocument, *, recover_text: bool
) -> tuple[ParsedDocument, list[EditionItem]]:
    items: list[EditionItem] = []
    repaired_pages: dict[int, list[ParsedBlock]] = {}
    arxiv_stamps: dict[int, list[tuple[str, BBox]]] = {}
    footnotes: set[str] = set()
    numbered_parts: dict[str, list[dict[str, Any]]] = {}
    adjacent_groups = []
    ref_indents: dict[str, tuple[float, float]] = {}
    references = bibliography_blocks(parsed.blocks)
    scan_pages: list[int] = []
    with pdfplumber.open(source) as pdf:
        if recover_text and {p.page_index for p in parsed.pages} != set(range(len(pdf.pages))):
            raise ValueError("源 PDF 的实际页码与全文解析结果不符")
        for p in parsed.pages:
            if p.page_index >= len(pdf.pages):
                raise ValueError(f"解析清单中的第 {p.page_index + 1} 页在源 PDF 中不存在")
            page = pdf.pages[p.page_index]
            original = parsed.blocks_for_page(p.page_index)
            blocks, gutter = repair_caption_columns(page, original, recover_text=recover_text)
            if recover_text:
                blocks = repair_reference_columns(page, blocks)
                blocks = repair_fragmented_rows(page, blocks)
                blocks, note_ids = numbered_footnotes(page, blocks)
                footnotes.update(note_ids)
            blocks = restore_link_wraps(blocks, page.hyperlinks)
            if blocks is not original:
                repaired_pages[p.page_index] = blocks
            regions: list[tuple[ItemKind, BBox]] = []
            for r in page_table_regions(page):
                # The rule detector rounds x positions. Include the painted line ends.
                regions.append(
                    (
                        "table",
                        r.model_copy(
                            update={"x0": max(0, r.x0 - 1), "x1": min(page.width, r.x1 + 1)}
                        ),
                    )
                )
            images = [
                _box(im) for im in page.images if im["x1"] > im["x0"] and im["bottom"] > im["top"]
            ]
            if any(im.width * im.height >= page.width * page.height * 0.88 for im in images):
                scan_pages.append(p.page_index)
            vectors = page_graphical_regions(page, column_gutter=gutter)
            words = [_box(w) for w in page.extract_words()] if vectors or len(images) > 1 else []
            for r in vectors:
                # A bitmap underneath a page of selectable prose is a scan layer:
                # copying it would put the English text back into the Chinese PDF.
                if r.width * r.height >= page.width * page.height * 0.88:
                    continue
                regions.append(_captioned_vector_region(r, page, blocks, words))
            for image in images:
                if image.width * image.height < page.width * page.height * 0.88:
                    regions.append(("figure", image))
            for block in blocks:
                if block.kind in {"figure", "table"}:
                    regions.append((block.kind, block.bbox))
            regions = _source_figure_forms(page, blocks, regions)
            regions = _combine_plot_detections(regions, blocks)
            annotated, regions = _ruled_caption_tables(page, blocks, regions)
            if annotated is not blocks:
                blocks = annotated
                repaired_pages[p.page_index] = blocks
            table_titles = [
                b
                for b in blocks
                if b.kind == "caption"
                and (label := _CAPTION_START.match(b.text))
                and label[1].casefold() in {"table", "表"}
            ]
            for caption, crop in grouped_table_crops(page, table_titles):
                # A short run of rules can straddle a second table title. The
                # source-confirmed body replaces that run and any nested crops.
                regions = [
                    (kind, box)
                    for kind, box in regions
                    if not (
                        kind == "table"
                        and box.y0 < caption.bbox.y0 < crop.y0 < box.y1
                        and abs(box.x0 - crop.x0) <= 2
                        and abs(box.x1 - crop.x1) <= 2
                    )
                ]
                if not any(
                    kind == "table"
                    and all(abs(a - b) <= 2 for a, b in zip(_tuple(box), _tuple(crop), strict=True))
                    for kind, box in regions
                ):
                    regions.append(("table", crop))
            kept: list[BBox] = []
            for kind, region in sorted(regions, key=lambda kv: -kv[1].width * kv[1].height):
                x0, y0, x1, y1 = _tuple(region)
                if x0 >= page.width or y0 >= page.height:
                    continue
                # Clamp detection padding at the media edge and adjacent prose.
                x1, y1 = min(x1, page.width), min(y1, page.height)
                for block in blocks:
                    b = block.bbox
                    if _prose_boundary(block) and b.x1 > x0 and b.x0 < x1:
                        if y0 < b.y0 < y1 < b.y1:
                            y1 = b.y0
                        elif b.y0 < y0 < b.y1 < y1:
                            y0 = b.y1
                if y1 <= y0 or x1 <= x0:
                    continue
                r = BBox(x0=x0, y0=y0, x1=x1, y1=y1)
                if any(_contains(k, r) for k in kept):
                    continue
                if kind == "figure":
                    r = include_panel_labels(r, images, words, blocks)
                kept.append(r)
                items.append(
                    EditionItem(
                        id=f"graphic-p{p.page_index}-{len(kept)}",
                        kind=kind,
                        page=p.page_index,
                        box=_tuple(r),
                    )
                )
            extra = []
            if recover_text:
                if stamps := rotated_arxiv_imprints(page, kept):
                    arxiv_stamps[p.page_index] = stamps
                extra = _recover_lines(page, blocks, [*kept, *(b.bbox for b in blocks)], p.page_index)
                repaired = narrow_prose_formulas(
                    page, protect_unit_powers(page, rejoin_superscript_rows(page, blocks))
                )
                repaired = complete_math_crops(page, repaired)
                repaired = protect_note_references(page, repaired, note_ids)
                if p.page_index == 0:
                    repaired = join_title_lines(page, repaired)
                if repaired is not blocks:
                    repaired_pages[p.page_index] = repaired
            repaired, groups = join_numbered_lists(
                page, repaired_pages.get(p.page_index, blocks), kept, references
            )
            if references:
                ref_indents.update(reference_indents(page, repaired, kept))
            if groups:
                repaired_pages[p.page_index] = repaired
                numbered_parts.update(groups)
            if extra:
                repaired = _reading_order(repaired, extra)
                repaired_pages[p.page_index] = repaired
            repaired, displays = adjacent_displays(page, repaired, kept)
            if displays:
                repaired_pages[p.page_index] = [
                    b.model_copy(update={"reading_order": i}) for i, b in enumerate(repaired)
                ]
                adjacent_groups.extend(
                    {"id": g.id, "box": g.box.model_dump(), "members": [b.block_id for b in g.members]}
                    for g in displays
                )
    if not (
        scan_pages or repaired_pages or arxiv_stamps or ref_indents or DISPLAY_METADATA in parsed.metadata
    ):
        return parsed, items
    pages = []
    ordered = []
    for p in parsed.pages:
        blocks = repaired_pages.get(p.page_index, parsed.blocks_for_page(p.page_index))
        if p.page_index in arxiv_stamps:
            blocks = restore_arxiv_blocks(blocks, arxiv_stamps[p.page_index])
        ordered.extend(blocks)
        pages.append(p.model_copy(update={"block_ids": [b.block_id for b in blocks]}))
    metadata = dict(parsed.metadata)
    if ref_indents:
        regions: dict[int, list[BBox]] = defaultdict(list)
        for item in items:
            regions[item.page].append(_box_of(item))
        ordered, refs = group_references(parsed.model_copy(update={"blocks": ordered}), ref_indents, regions)
        if refs:
            metadata["edition_reference_parts"] = json.dumps(refs)
            retained = {b.block_id for b in ordered}
            pages = [p.model_copy(update={"block_ids": [k for k in p.block_ids if k in retained]}) for p in pages]
    metadata.pop(DISPLAY_METADATA, None)
    if adjacent_groups:
        metadata[DISPLAY_METADATA] = json.dumps(adjacent_groups)
    if numbered_parts:
        existing = json.loads(metadata.get("edition_numbered_list_parts", "{}"))
        metadata["edition_numbered_list_parts"] = json.dumps({**existing, **numbered_parts})
    if footnotes:
        metadata["edition_numbered_footnotes"] = ",".join(sorted(footnotes))
    if scan_pages:
        metadata["edition_unsegmented_scan_pages"] = ",".join(map(str, scan_pages))
    return parsed.model_copy(
        update={"blocks": ordered, "pages": pages, "metadata": metadata}
    ), items


def _split_table_title(label: ParsedBlock, title: ParsedBlock) -> bool:
    # IEEE small caps often parse into two text blocks: "TABLE II", then a
    # centered, uppercase description. Preserve the two original anchors.
    a, b = label.bbox, title.bbox
    return (
        title.kind == "text"
        and not title.formulas
        and title.text.isupper()
        and re.match(r"[A-Z]", title.text) is not None
        and len(title.text.split()) >= 2
        and not re.match(r"^(?:NOTES?|SOURCE|TABLE|FIGURE)\b", title.text)
        and -1 <= b.y0 - a.y1 <= 8
        and b.height <= 3 * a.height
        and abs((a.x0 + a.x1 - b.x0 - b.x1) / 2) <= 12
    )


def _near_graphic(
    parts: list[ParsedBlock], graphic: EditionItem, blocks: list[ParsedBlock]
) -> bool:
    x0, top, x1, bottom = graphic.box
    # Compare the substantive title's width, including for split IEEE labels.
    box = parts[-1].bbox
    left, right = max(x0, box.x0), min(x1, box.x1)
    if right - left < 0.75 * min(x1 - x0, box.width):
        return False
    if top >= box.y1 - 1:
        start, end = box.y1, top
    else:
        start, end = bottom, parts[0].bbox.y0
    if not -1 <= end - start <= 18:
        return False
    # A source note or paragraph between the crop and title breaks the link.
    return not any(
        b.kind not in {"table", "figure"}
        and start - 1 <= b.bbox.y0
        and b.bbox.y1 <= end + 1
        and b.bbox.x0 < right
        and left < b.bbox.x1
        for b in blocks
    )


def _caption_targets(parsed: ParsedDocument, graphics: list[EditionItem]) -> dict[str, str]:
    targets: dict[str, str] = {}
    for page in parsed.pages:
        crops = [g for g in graphics if g.page == page.page_index]
        blocks = sorted(parsed.blocks_for_page(page.page_index), key=lambda b: b.reading_order)
        candidates: list[tuple[list[ParsedBlock], list[EditionItem]]] = []
        for index, block in enumerate(blocks):
            if block.kind not in {"text", "caption"}:
                continue
            label = _CAPTION_START.match(block.text)
            if not label:
                continue
            rest = block.text[label.end() :].strip()
            if block.kind != "caption" and rest and rest[0] not in ".:：。":
                continue  # A prose reference such as "Table 2 shows ...".
            kind = "table" if label[1].lower() in {"table", "表"} else "figure"
            parts = [block]
            if kind == "table" and not rest.strip(".:：。") and index + 1 < len(blocks):
                title = blocks[index + 1]
                if _split_table_title(block, title):
                    parts.append(title)
                if block.kind == "caption":
                    for b in blocks[index + len(parts) :]:
                        prior = parts[-1].bbox
                        if (
                            b.kind != "caption"
                            or _CAPTION_START.match(b.text)
                            or abs((b.bbox.x0 + b.bbox.x1 - prior.x0 - prior.x1) / 2) > 18
                            or not -1 <= b.bbox.y0 - prior.y1 <= 7
                        ):
                            break
                        parts.append(b)
            # A bare label parsed as prose at the foot of one table may introduce
            # the next table. Require its conventional side unless we have a title.
            bare = len(parts) == 1 and block.kind == "text" and not rest.strip(".:：。")
            matches = [
                g
                for g in crops
                if g.kind == kind
                and _near_graphic(parts, g, blocks)
                and (not bare or (block.bbox.y0 < g.box[1]) == (kind == "table"))
            ]
            if matches:
                candidates.append((parts, matches))
        # A run of consecutive tables can put every caption below its table.
        # Resolve unique endpoints first, then propagate through adjacent pairs.
        while candidates:
            singles: dict[str, list[list[ParsedBlock]]] = defaultdict(list)
            for parts, matches in candidates:
                if len(matches) == 1:
                    singles[matches[0].id].append(parts)
            resolved = {g: groups[0] for g, groups in singles.items() if len(groups) == 1}
            if not resolved:
                break
            for graphic_id, parts in resolved.items():
                targets.update((b.block_id, graphic_id) for b in parts)
            candidates = [
                (parts, remaining)
                for parts, matches in candidates
                if (remaining := [g for g in matches if g.id not in resolved])
            ]
    return targets


def _table_note(block: ParsedBlock, tables: list[EditionItem], parsed: ParsedDocument) -> bool:
    if block.kind != "text" or not tables or not _TABLE_NOTE.match(block.text):
        return False
    center = (block.bbox.x0 + block.bbox.x1) / 2
    blocks = parsed.blocks_for_page(block.page_index)
    return (
        sum(
            -1 <= block.bbox.y0 - table.box[3] <= 18
            and table.box[0] <= center <= table.box[2]
            and _near_graphic([block], table, blocks)
            for table in tables
        )
        == 1
    )


def edition_manifest(parsed: ParsedDocument, graphics: list[EditionItem]) -> list[dict[str, Any]]:
    from paper_assistant.research.translation import translation_manifest

    regions: dict[int, list[BBox]] = defaultdict(list)
    for item in graphics:
        regions[item.page].append(_box_of(item))
    manifest = translation_manifest(parsed, protected_regions=regions)
    displays = {b.block_id: eq for eq in display_equations(parsed, regions) for b in eq.members}
    sizes = {p.page_index: (p.width, p.height) for p in parsed.pages}
    margins = publication_margins(manifest, sizes, regions)
    footnotes = set(parsed.metadata.get("edition_numbered_footnotes", "").split(","))
    numbered_parts = json.loads(parsed.metadata.get("edition_numbered_list_parts", "{}"))
    reference_parts = json.loads(parsed.metadata.get("edition_reference_parts", "{}"))
    captions = _caption_targets(parsed, graphics)
    confirmed = set(captions.values())
    tables: dict[int, list[EditionItem]] = defaultdict(list)
    for g in graphics:
        if g.kind == "table" and g.id in confirmed:
            tables[g.page].append(g)
    for r in manifest:
        b = parsed.block(r["block_id"])
        assert b is not None
        if b.block_id in reference_parts:
            r.update(action="translate", kind="reference", reason="text", source_parts=reference_parts[b.block_id],
                     review_required=False)
            continue
        if b.block_id in numbered_parts:
            r["source_parts"] = numbered_parts[b.block_id]
        if eq := displays.get(b.block_id):
            r.update(
                action="preserve",
                reason="display_formula",
                display_group=eq.id,
                display_bbox=eq.box.model_dump(),
                review_required=False,
            )
        elif b.block_id in captions and r["reason"] != "original_formula":
            r.update(
                action="translate", kind="caption", reason="text", caption_for=captions[b.block_id]
            )
        elif b.block_id in footnotes or (
            r["reason"] != "original_formula" and _table_note(b, tables[b.page_index], parsed)
        ):
            r.update(action="translate", kind="footnote", reason="text")
        elif b.block_id.endswith("-arxiv") and (imprint := arxiv_note(b.text)):
            r.update(action="preserve", reason="arxiv_imprint", review_required=False, **imprint)
        elif b.block_id in margins:
            r.update(**margins[b.block_id], review_required=False)
        elif (
            not b.formulas
            and not within_region(b.bbox, regions[b.page_index])
            and _is_imprint(b.kind, b.text, b.bbox, sizes[b.page_index])
        ):
            r.update(action="translate", reason="publication_imprint", review_required=False)
        elif b.kind in {"formula", "table", "figure"}:
            r.update(action="preserve", reason=b.kind)
        elif r["reason"] == "original_formula" or r["reason"] == "figure_label":
            continue
        elif b.text.strip():
            r.update(action="translate", reason="text")
    return manifest


def reviewed_edition_items(
    items: list[EditionItem], sizes: dict[int, tuple[float, float]]
) -> tuple[list[EditionItem], list[dict[str, Any]]]:
    """Apply the same margin rules to an editorial manuscript before publication."""
    rows = [
        {
            "block_id": i.id,
            "kind": i.kind,
            "source_text": i.text,
            "page_index": i.page,
            "bbox": _box_of(i).model_dump(),
            "formulas": i.inline,
        }
        for i in items
    ]
    margins = publication_margins(rows, sizes)
    local_notes: dict[int, list[BBox]] = defaultdict(list)
    for item in items:
        if item.kind in {"caption", "table", "figure"}:
            local_notes[item.page].append(_box_of(item))
    visible, omitted = [], []
    for item in items:
        decision = margins.get(item.id, {})
        if decision.get("action") == "omit":
            omitted.append(
                {
                    "block_id": item.id,
                    "page_index": item.page,
                    "bbox": _box_of(item).model_dump(),
                    **decision,
                }
            )
        elif decision.get("action") == "footer":
            visible.append(
                item.model_copy(
                    update={"kind": "publication_page", "text": decision["source_page_label"]}
                )
            )
        elif decision.get("reason") == "publication_notice" or (
            not item.inline
            and _is_imprint(item.kind, item.text, _box_of(item), sizes[item.page])
            and not within_region(_box_of(item), local_notes[item.page])
        ):
            visible.append(item.model_copy(update={"kind": "publication_note"}))
        else:
            visible.append(item)
    return visible, omitted


def scoped_margin_regions(
    parsed: ParsedDocument, whole: ParsedDocument, graphics: dict[int, list[BBox]]
) -> list[dict[str, Any]]:
    if parsed.document_version_id != whole.document_version_id:
        raise ValueError("出版页边来源与所选版本不符")
    rows = [
        {
            "block_id": b.block_id,
            "source_text": b.text,
            "kind": b.kind,
            "page_index": b.page_index,
            "bbox": b.bbox.model_dump(),
            "formulas": b.formulas,
        }
        for b in whole.blocks
    ]
    chosen = {b.block_id for b in parsed.blocks}
    decisions = publication_margins(
        rows,
        {p.page_index: (p.width, p.height) for p in whole.pages},
        graphics,
        visible_pages={p.page_index for p in parsed.pages},
    )
    return [
        {
            "block_id": r["block_id"],
            "page_index": r["page_index"],
            "bbox": r["bbox"],
            "source_only": r["block_id"] not in chosen,
            **decisions[r["block_id"]],
        }
        for r in rows
        if r["block_id"] in decisions
    ]


def edition_items(
    parsed: ParsedDocument, graphics: list[EditionItem], translated: dict[str, str]
) -> list[EditionItem]:
    manifest = edition_manifest(parsed, graphics)
    names = SourceIdentifiers("\n".join(b.text for b in parsed.blocks))
    ordered: list[EditionItem] = []
    title = " ".join(parsed.metadata.get("Title", "").lower().split())
    first_page = sorted(parsed.blocks_for_page(0), key=lambda b: b.reading_order)
    title_block = next(
        (b for b in first_page if title and " ".join(b.text.lower().split()) == title), None
    )
    if title_block is None:
        title_block = next(
            (
                b
                for b in first_page
                if b.kind == "heading"
                and not re.match(
                    r"^(?:abstract|introduction|references|[ivx]+\.|\d+[. ]|摘要|引言)",
                    b.text,
                    re.I,
                )
            ),
            None,
        )
    for p in parsed.pages:
        blocks = sorted(parsed.blocks_for_page(p.page_index), key=lambda b: b.reading_order)
        page_graphics = [i for i in graphics if i.page == p.page_index]
        # Graphics belong by the closest source block in the same column. Keep
        # the parser's reading order for the remaining paragraphs and footnotes.
        before: dict[int, list[EditionItem]] = defaultdict(list)
        for g in page_graphics:
            gx, gy, gr, gb = g.box
            near = [(j, b) for j, b in enumerate(blocks) if b.bbox.x0 < gr and b.bbox.x1 > gx]
            if near:
                j, b = min(
                    near, key=lambda pair: min(abs(pair[1].bbox.y0 - gb), abs(pair[1].bbox.y1 - gy))
                )
                index = j + (b.bbox.y1 <= gy)
            else:
                index = len(blocks)
            before[index].append(g)
        actions = {r["block_id"]: r for r in manifest if r["page_index"] == p.page_index}
        display_parts: dict[str, dict[str, tuple[float, float, float, float]]] = defaultdict(dict)
        for b in blocks:
            group = actions[b.block_id].get("display_group")
            if group:
                display_parts[group][b.block_id] = _tuple(b.bbox)
        for j, b in enumerate(blocks):
            ordered.extend(before[j])
            action = actions[b.block_id]
            if group := action.get("display_group"):
                parts = display_parts[group]
                if b.block_id == next(iter(parts)):
                    ordered.append(
                        EditionItem(
                            id=group,
                            kind="formula",
                            page=b.page_index,
                            box=_tuple(BBox(**action["display_bbox"])),
                            display_parts=parts,
                        )
                    )
                continue
            if action["action"] == "omit":
                continue
            if action["reason"] == "arxiv_imprint":
                ordered.append(
                    EditionItem(
                        id=b.block_id,
                        kind="publication_note",
                        page=b.page_index,
                        box=_tuple(b.bbox),
                        text=action["publication_text"],
                        address_links=action["address_links"],
                    )
                )
                continue
            if action["action"] == "footer":
                ordered.append(
                    EditionItem(
                        id=b.block_id,
                        kind="publication_page",
                        page=b.page_index,
                        box=_tuple(b.bbox),
                        text=action["source_page_label"],
                    )
                )
                continue
            if action["action"] == "preserve":
                if action["reason"] in {"formula", "original_formula"} and not any(
                    _contains(_box_of(g), b.bbox) for g in page_graphics
                ):
                    if (
                        re.search(r"[A-Za-z]*[a-z]{3,}", re.sub(r"\(cid:\d+\)", "", b.text))
                        and not b.formulas
                    ):
                        raise ValueError(
                            f"{b.block_id} 的数学区域含待核对的原文，需确认裁图与中文说明"
                        )
                    ordered.append(
                        EditionItem(
                            id=b.block_id, kind="formula", page=b.page_index, box=_tuple(b.bbox)
                        )
                    )
                continue
            if b.block_id not in translated:
                raise ValueError(f"{b.block_id} 缺少译文")
            kind: ItemKind = "paragraph"
            marker = NUMBERED_MARKER.match(b.text) if b.kind == "list" else None
            if action["kind"] == "reference":
                marker = REFERENCE_MARKER.match(b.text)
                kind = "reference"
            elif marker:
                kind = "list"
            elif title_block is not None and b.block_id == title_block.block_id:
                kind = "title"
            elif b.kind == "heading":
                kind = "heading" if (b.heading_level or 1) <= 1 else "subheading"
            elif action["kind"] == "caption":
                kind = "caption"
            elif action["kind"] == "footnote":
                kind = "footnote"
            elif action["reason"] in {"publication_notice", "publication_imprint"}:
                kind = "publication_note"
            display_text = translated[b.block_id]
            links: dict[str, str] = {}
            for address in sorted(set(source_addresses(b.text)), key=len, reverse=True):
                display_text = display_text.replace(spell_identifier(address), address)
                if address not in display_text:
                    continue
                url = "https://" + address if address.lower().startswith("www.") else address
                links[address] = url if url.lower().startswith(("http://", "https://")) else "mailto:" + address
            ordered.append(
                EditionItem(
                    id=b.block_id,
                    kind=kind,
                    page=b.page_index,
                    box=_tuple(b.bbox),
                    text=display_text,
                    list_marker=marker[1] if marker else None,
                    source_parts=action.get("source_parts", ()),
                    source_identifiers=names.in_source(b.text) + tuple(entry[0] for entry in postal_mentions(b.text)) + tuple(links),
                    address_links=links,
                    caption_for=action.get("caption_for"),
                    inline=[
                        InlineCrop(label=f.label, formula_id=f.formula_id, box=_tuple(f.bbox))
                        for f in b.formulas
                    ],
                )
            )
        ordered.extend(before[len(blocks)])
    # Anchor each confirmed crop at its title, retaining the parser's order
    # among all prose blocks and all original IDs of a split table title.
    captions: dict[str, list[EditionItem]] = defaultdict(list)
    for item in ordered:
        if item.caption_for:
            captions[item.caption_for].append(item)
    by_id = {g.id: g for g in graphics}
    flow = []
    for item in ordered:
        if item.caption_for:
            parts = captions[item.caption_for]
            if item.id == parts[0].id:
                crop = by_id[item.caption_for]
                flow.extend([*parts, crop] if crop.kind == "table" else [crop, *parts])
        elif item.id not in captions:
            flow.append(item)
    return flow

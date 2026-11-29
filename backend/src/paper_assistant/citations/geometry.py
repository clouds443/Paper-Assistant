"""Align PDF glyphs to saved text and reconstruct columns without rewriting it."""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any, Literal, cast

import pdfplumber

from paper_assistant.documents.parser import _heading_level, _Line, normalize_text
from paper_assistant.schemas.citations import (
    CitationMentionView,
    CitationPageGeometry,
    CitationRect,
    CitationSpan,
)
from paper_assistant.schemas.documents import BBox, ParsedBlock, ParsedDocument

if TYPE_CHECKING:
    from paper_assistant.citations.extraction import ExtractionResult

Glyph = tuple[float, float, float, float]


def _rows(words: list[dict[str, Any]], *, vertical: bool = False) -> list[list[dict[str, Any]]]:
    major, minor = ("x0", "top") if vertical else ("top", "x0")
    result: list[list[dict[str, Any]]] = []
    for word in sorted(words, key=lambda w: (float(w[major]), float(w[minor]))):
        if not result or abs(float(word[major])-float(result[-1][0][major])) > 2.5:
            result.append([])
        result[-1].append(word)
    return [sorted(row, key=lambda w: float(w[minor])) for row in result]


def _column_cut(words: list[dict[str, Any]], width: float, *, confirmed_page: bool = False) -> float | None:
    middle = width/2
    two_sided = 0
    gutters = 0
    for row in _rows(words):
        left = [w for w in row if float(w["x1"]) < middle]
        right = [w for w in row if float(w["x0"]) > middle]
        crossing = [w for w in row if float(w["x0"]) <= middle <= float(w["x1"])]
        if left and right:
            two_sided += 1
            right_edge = min(right, key=lambda w: float(w["x0"]))
            left_edge = max(left, key=lambda w: float(w["x1"]))
            gap = float(right_edge["x0"])-float(left_edge["x1"])
            # Small-print references may indent less than the main text on
            # the same page. A confirmed gutter can narrow to 1.25 em here.
            min_gap = 18.
            if confirmed_page:
                font_size = max(float(left_edge["size"]), float(right_edge["size"]))
                min_gap = min(min_gap, 1.25*font_size)
            if not crossing and gap >= min_gap:
                gutters += 1
    return middle if gutters >= (1 if confirmed_page else 2) and gutters/max(two_sided, 1) >= .35 else None


def _word_boxes(word: dict[str, Any]) -> list[Glyph | None]:
    glyph_text = ""
    boxes: list[Glyph] = []
    for char in word.get("chars", []):
        text = unicodedata.normalize("NFKC", str(char["text"]))
        glyph_text += text
        boxes.extend([(float(char["x0"]), float(char["top"]),
                       float(char["x1"]), float(char["bottom"]))]*len(text))
    result: list[Glyph | None] = [None]*len(str(word["text"]))
    for raw, target, size in SequenceMatcher(None, glyph_text, str(word["text"]),
                                            autojunk=False).get_matching_blocks():
        for offset in range(size):
            result[target+offset] = boxes[raw+offset]
    return result


def _words_in(block: ParsedBlock, words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    box = block.bbox
    return [w for w in words if box.x0-.5 <= (float(w["x0"])+float(w["x1"]))/2 <= box.x1+.5
            and box.y0-.5 <= (float(w["top"])+float(w["bottom"]))/2 <= box.y1+.5]


def _align(block: ParsedBlock, selected: list[dict[str, Any]], *,
           vertical: bool = False) -> dict[int, Glyph]:
    stream = ""
    boxes: list[Glyph | None] = []
    for row in _rows(selected, vertical=vertical):
        for word in row:
            if stream:
                stream += " "
                boxes.append(None)
            stream += str(word["text"])
            boxes.extend(_word_boxes(word))
    result: dict[int, Glyph] = {}
    for raw, target, size in SequenceMatcher(None, stream, block.text,
                                            autojunk=False).get_matching_blocks():
        for offset in range(size):
            glyph = boxes[raw+offset]
            if glyph is not None:
                result[target+offset] = glyph
    return result


def _canonical_block(block: ParsedBlock, words: list[dict[str, Any]], rotation: int,
                     body_size: float | None = None,
                   ) -> tuple[ParsedBlock, list[int | None], dict[int, Glyph]] | None:
    """Recover words while retaining every original Unicode source coordinate.

    Word advances can be absent from saved text, and rotated glyph ``size`` can
    split proportional-font words. Only accept a reconstruction whose nonblank
    glyph sequence exactly equals the immutable block in its physical direction.
    """
    box = block.bbox
    selected = _words_in(block, words)
    chars: list[str] = []
    boxes: list[Glyph | None] = []
    vertical = rotation in {90,270}
    rows = _rows(selected, vertical=vertical)
    if rotation == 180:
        rows.reverse()
    for row in rows:
        if chars:
            chars.append("\n")
            boxes.append(None)
        for index, word in enumerate(sorted(row, key=lambda w: float(w["top" if vertical else "x0"]),
                                            reverse=rotation in {180, 270})):
            if index:
                chars.append(" ")
                boxes.append(None)
            chars.extend(str(word["text"]))
            boxes.extend(_word_boxes(word))
    raw = "".join(chars)
    original_positions = [i for i, c in enumerate(block.text) if not c.isspace()]
    if rotation in {180, 270}:
        original_positions.reverse()
    canonical_positions = [i for i, c in enumerate(raw) if not c.isspace()]
    if (not canonical_positions or "".join(raw[i] for i in canonical_positions)
            != "".join(block.text[i] for i in original_positions)):
        return None
    raw_map: list[int | None] = [None]*len(raw)
    glyphs: dict[int, Glyph] = {}
    for canonical, original in zip(canonical_positions, original_positions, strict=True):
        raw_map[canonical] = original
        glyph = boxes[canonical]
        if glyph is not None:
            glyphs[original] = glyph
    text, normalized_map = normalize_text(raw)
    char_map = [raw_map[i] for i in normalized_map] if normalized_map is not None else raw_map
    virtual = block.model_copy(update={
        "block_id": f"{block.block_id}-r{rotation}", "text": text, "raw_text": raw,
        "raw_to_normalized": normalized_map,
    })
    if rotation in {90, 270} and block.kind in {"text", "heading"}:
        # pdfplumber's vertical character size is its advance, not font height.
        # Reuse the parser's actual heading rules on the logical glyph height;
        # never erase a genuine named/numbered heading to join a citation.
        # Exact named/numbered headings can have lost their kind when the base
        # parser saw vertical/reversed text. Restore these semantic barriers.
        level = _heading_level(_Line(text, box.x0, box.x1, box.y0, box.y1, 0), 0)
        if level is None and block.kind == "heading" and body_size:
            sizes = [float(char["width"]) for word in selected for char in word.get("chars", [])
                     if str(char["text"]).strip() and float(char["width"]) > 0]
            if sizes:
                level = _heading_level(_Line(text, box.x0, box.x1, box.y0, box.y1, median(sizes)), body_size)
        if level is not None or block.kind == "heading":
            virtual = virtual.model_copy(update={"kind": "heading" if level else "text", "heading_level": level})
    return virtual, char_map, glyphs


@dataclass
class SourceLayout:
    parsed: ParsedDocument
    original: ParsedDocument
    char_maps: dict[str, list[int | None]] = field(default_factory=dict)
    original_ids: dict[str, str] = field(default_factory=dict)
    glyphs: dict[tuple[str, int], Glyph] = field(default_factory=dict)
    page_boxes: dict[int, tuple[Glyph, int]] = field(default_factory=dict)

    def remap(self, part: CitationSpan) -> list[CitationSpan]:
        if part.block_id not in self.char_maps:
            return [part]
        original_id = self.original_ids[part.block_id]
        original = self.original.block(original_id)
        assert original is not None
        positions = sorted({p for p in self.char_maps[part.block_id][part.start_char:part.end_char]
                            if p is not None})
        ranges: list[tuple[int, int]] = []
        for position in positions:
            if ranges and not original.text[ranges[-1][1]:position].strip():
                ranges[-1] = ranges[-1][0], position+1
            else:
                ranges.append((position, position+1))
        return [CitationSpan(page_index=original.page_index, block_id=original_id,
                             start_char=start, end_char=end, quote=original.text[start:end])
                for start, end in ranges]

    def apply(self, result: ExtractionResult) -> ExtractionResult:
        for reference in result.references:
            reference.source_spans = [item for part in reference.source_spans
                                      for item in self.remap(part)]
            reference.raw_text = "\n".join(part.quote for part in reference.source_spans)
        # Recognition windows can cover the same ink through different virtual
        # blocks, including a marker split at a different point. Identify the
        # occurrence only after translation to immutable source characters.
        occurrences: dict[tuple[tuple[str, int], ...], CitationMentionView] = {}
        for mention in result.mentions:
            mention.source_spans = [item for part in mention.source_spans for item in self.remap(part)]
            mention.context_spans = [item for part in mention.context_spans for item in self.remap(part)]
            key = tuple(sorted({(s.block_id, s.start_char+i) for s in mention.source_spans
                                for i, char in enumerate(s.quote) if not char.isspace()}))
            if not key:
                continue
            previous = occurrences.get(key)
            if previous is None or _context_quality(mention) > _context_quality(previous):
                occurrences[key] = mention
        result.mentions = list(occurrences.values())
        keep = {m.id for m in result.mentions}
        result.links = [link for link in result.links if link.mention_id in keep]
        for mention in result.mentions:
            by_page: dict[int, list[Glyph]] = {}
            missing = False
            for part in mention.source_spans:
                original = self.original.block(part.block_id)
                assert original is not None
                for position in range(part.start_char, part.end_char):
                    glyph = self.glyphs.get((part.block_id, position))
                    if glyph is not None:
                        by_page.setdefault(part.page_index, []).append(glyph)
                    elif not original.text[position].isspace():
                        missing = True
            if missing:
                mention.diagnostics.append("marker_geometry_unavailable")
                continue
            for page_index, glyphs in by_page.items():
                crop, rotation = self.page_boxes[page_index]
                width, height = crop[2]-crop[0], crop[3]-crop[1]
                groups: list[list[Glyph]] = []
                row_axis, advance_axis, advance_end = (0, 1, 3) if rotation in {90, 270} else (1, 0, 2)
                for glyph in sorted(glyphs, key=lambda g: (g[row_axis], g[advance_axis])):
                    if (not groups or abs(glyph[row_axis]-groups[-1][0][row_axis]) > 3
                            or glyph[advance_axis]-max(g[advance_end] for g in groups[-1]) > 14):
                        groups.append([])
                    groups[-1].append(glyph)
                rects = []
                for group in groups:
                    x0 = max(0., (min(g[0] for g in group)-crop[0])/width)
                    y0 = max(0., (min(g[1] for g in group)-crop[1])/height)
                    x1 = min(1., (max(g[2] for g in group)-crop[0])/width)
                    y1 = min(1., (max(g[3] for g in group)-crop[1])/height)
                    if x1 > x0 and y1 > y0:
                        rects.append(CitationRect(x0=x0, y0=y0, x1=x1, y1=y1))
                if rects:
                    mention.page_rects.append(CitationPageGeometry(
                        page_index=page_index, rects=rects,
                        coordinate_space="normalized_top_left", width=width, height=height,
                        rotation=cast("Literal[0, 90, 180, 270]", rotation), crop_box=CitationRect(
                            x0=crop[0], y0=crop[1], x1=crop[2], y1=crop[3]),
                    ))
        return result


def _context_quality(mention: CitationMentionView) -> tuple[int, int]:
    """Prefer a continuous original sentence over fragments from a column projection."""
    lengths = [len(part.quote) for part in mention.context_spans]
    return max(lengths, default=0), sum(lengths)


def source_layout(parsed: ParsedDocument, path: Path) -> SourceLayout:
    layout = SourceLayout(parsed=parsed, original=parsed)
    virtual_blocks: list[ParsedBlock] = []
    pages = []
    with pdfplumber.open(path) as pdf:
        for page_index, page in enumerate(pdf.pages):
            words = page.extract_words(extra_attrs=["size", "upright"], return_chars=True)
            vertical = bool(words) and sum(bool(w.get("upright", True)) for w in words)*2 < len(words)
            rotation = int(page.rotation) % 360
            logical_sizes = [float(char["width"]) for char in page.chars
                             if str(char["text"]).strip() and float(char["width"]) > 0] if vertical else []
            logical_body_size = median(logical_sizes) if logical_sizes else None
            rotated_words = page.extract_words(
                extra_attrs=["upright"], return_chars=True,
                line_dir_rotated="ltr" if rotation == 270 else "rtl",
                char_dir_rotated="btt" if rotation == 270 else "ttb",
            ) if vertical and rotation in {90, 270} else []
            if rotation == 180:
                rotated_words = page.extract_words(extra_attrs=["upright"], return_chars=True,
                    char_dir="rtl", line_dir="btt")
            canonical_words = page.extract_words(extra_attrs=["upright"], return_chars=True,
                x_tolerance_ratio=.15) if rotation == 0 else []
            cut = None if vertical else _column_cut(words, float(page.width))
            crop = page.cropbox
            layout.page_boxes[page_index] = ((float(crop[0]), float(crop[1]),
                                              float(crop[2]), float(crop[3])),
                                             int(page.rotation) % 360)
            source_page = next((p for p in parsed.pages if p.page_index == page_index), None)
            if source_page:
                pages.append(source_page.model_copy(update={
                    "diagnostics": source_page.diagnostics.model_copy(update={
                        "column_count": 2 if cut is not None else source_page.diagnostics.column_count,
                    }),
                }))
            for block in parsed.blocks_for_page(page_index):
                if block.kind in {"figure", "table", "formula"} or not block.text:
                    virtual_blocks.append(block)
                    continue
                rotated = _canonical_block(block, rotated_words, rotation, logical_body_size) if rotated_words else None
                if rotated is not None:
                    virtual, rotated_char_map, glyphs = rotated
                    virtual_blocks.append(virtual)
                    layout.char_maps[virtual.block_id] = rotated_char_map
                    layout.original_ids[virtual.block_id] = block.block_id
                    layout.glyphs.update({(block.block_id, i): box for i, box in glyphs.items()})
                    continue
                block_words = _words_in(block, words)
                aligned = _align(block, block_words, vertical=vertical)
                layout.glyphs.update({(block.block_id, i): box for i, box in aligned.items()})
                nonblank = sum(not c.isspace() for c in block.text)
                if len(aligned)/max(1, nonblank) < .88:
                    virtual_blocks.append(block)
                    continue
                columns: dict[int, list[int]] = {}
                for position, glyph in aligned.items():
                    column = int(cut is not None and (glyph[0]+glyph[2])/2 >= cut)
                    columns.setdefault(column, []).append(position)
                # A figure or table can establish columns above full-width prose.
                # Require a gutter in this block before splitting its sentences.
                if len(columns) == 1 or _column_cut(block_words, float(page.width), confirmed_page=True) is None:
                    # Already a single-column block: its saved raw newlines are
                    # needed to separate dense author-year bibliography entries.
                    # Replacing raw_text by normalized text would erase them.
                    canonical = _canonical_block(block, canonical_words, rotation) if canonical_words else None
                    if canonical is None:
                        virtual_blocks.append(block)
                    else:
                        virtual, canonical_map, canonical_glyphs = canonical
                        virtual_blocks.append(virtual)
                        layout.char_maps[virtual.block_id] = canonical_map
                        layout.original_ids[virtual.block_id] = block.block_id
                        layout.glyphs.update({(block.block_id, i): g for i, g in canonical_glyphs.items()})
                    continue
                for column, positions in sorted(columns.items()):
                    runs: list[tuple[int, int]] = []
                    for position in sorted(positions):
                        if runs and not block.text[runs[-1][1]:position].strip():
                            runs[-1] = runs[-1][0], position+1
                        else:
                            runs.append((position, position+1))
                    raw = "\n".join(block.text[a:b] for a, b in runs)
                    normalized, raw_mapping = normalize_text(raw)
                    char_map: list[int | None] = []
                    for start, end in runs:
                        if char_map:
                            char_map.append(None)
                        char_map.extend(range(start, end))
                    if raw_mapping is not None:
                        char_map = [char_map[i] for i in raw_mapping]
                    identity = f"{block.block_id}-c{column}"
                    selected_glyphs = [aligned[p] for p in positions]
                    geometry = BBox(
                        x0=max(0., min(g[0] for g in selected_glyphs)),
                        y0=max(0., min(g[1] for g in selected_glyphs)),
                        x1=max(g[2] for g in selected_glyphs),
                        y1=max(g[3] for g in selected_glyphs),
                    )
                    virtual_blocks.append(block.model_copy(update={
                        "block_id": identity, "text": normalized, "raw_text": raw,
                        "raw_to_normalized": raw_mapping, "bbox": geometry,
                    }))
                    layout.char_maps[identity] = char_map
                    layout.original_ids[identity] = block.block_id
    layout.parsed = parsed.model_copy(update={"blocks": virtual_blocks, "pages": pages})
    return layout

"""Page-by-page PDF parsing into blocks with coordinates and reading order.

Design constraints (design section 7):

* text and coordinates come from pdfplumber; rendering (pypdfium2) is a separate
  concern and is not needed here;
* reading order is detected from layout (single column vs. two columns) and the
  risk of getting it wrong is reported instead of hidden;
* every block keeps the extracted raw text *and* the normalised text plus the
  index mapping, so character offsets stay valid after whitespace collapsing;
* pages without extractable text are reported as such, never marked complete.
"""

from __future__ import annotations

import hashlib
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

from paper_assistant.core.logging import get_logger
from paper_assistant.documents.layout_regions import (
    formula_fragment,
    page_graphical_regions,
    page_math_regions,
    page_table_regions,
    within_region,
)
from paper_assistant.documents.quality import (
    COLUMN_GUTTER_POINTS,
    build_quality,
    reading_order_risk,
    text_coverage,
)
from paper_assistant.documents.text_normalization import lexicon_sha256, normalization_omissions
from paper_assistant.schemas.documents import (
    BBox,
    InlineFormula,
    PageDiagnostics,
    ParsedBlock,
    ParsedDocument,
    ParsedPage,
    SectionNode,
)

logger = get_logger(__name__)

_WHITESPACE = re.compile(r"\s+")
_NUMBERED_HEADING = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+\S")
_CAPTION = re.compile(r"^(figure|fig\.?|table)\s*(?:\d+|[IVX]+)\s*[.:](?:\s|$)", re.IGNORECASE)
_NAMED_HEADINGS = {
    "abstract",
    "introduction",
    "background",
    "related work",
    "motivation",
    "method",
    "methods",
    "approach",
    "architecture",
    "experiments",
    "experimental setup",
    "evaluation",
    "results",
    "discussion",
    "limitations",
    "conclusion",
    "conclusions",
    "references",
    "acknowledgements",
    "appendix",
}
_LINE_HEIGHT_FACTOR = 1.8
_HEADING_SIZE_FACTOR = 1.25
_MAX_HEADING_CHARS = 120
# Words whose baselines differ by less than this belong to the same visual row.
_ROW_TOLERANCE_POINTS = 2.5
# Glyph families that only exist for mathematical typesetting. Computer Modern
# Roman (``CMR``) is deliberately absent: LaTeX sets body prose in it as well, so
# the family alone cannot tell the ``3`` of "3 trials" from the ``3`` of "x = 3".
_MATH_FONT = re.compile(
    r"CMMI|CMMIB|CMSY|CMBSY|CMEX|MSAM|MSBM|CambriaMath|STIX|XITS|LatinModernMath|"
    r"AsanaMath|LibertinusMath|TeXGyre\w*Math",
    re.I,
)
# Tokens that may belong to an inline math expression: ASCII digits/operators,
# dashes, arrows, mathematical operators, spacing accents, combining accents and
# Greek variables, plus the usual function names. Every alternative closes its
# own character class: an unescaped ``]`` used to close the first class early
# and silently disable every digit or operator after it (parser 1.1.5 defect).
_MATH_ATOM = re.compile(
    r"(?:"
    r"[0-9.,+\-=<>()\[\]{}|/%^_*#!?'&~]"
    r"|[\u2010-\u2015\u2212\u00b1\u00d7\u00b7\u00f7\u2213\u2044]"
    r"|[\u2190-\u21ff]"
    r"|[\u2200-\u22ff]"
    r"|[\u00ac\u00b0\u00b4\u02c6\u02dc\u02d9\u02da\u2032-\u203e]"
    r"|[\u0300-\u036f]"
    r"|[\u0370-\u03ff]"
    r"|min|max|log|exp|sin|cos|tan|sec|csc|cot|sinh|cosh|tanh|arg|det|dim|lim|sup|inf|clip|relu"
    r")+"
)
# A comma or full stop typed in the prose font ends a sentence, it does not
# belong to the expression: absorbing it would delete it from the translation.
_PROSE_PUNCTUATION = re.compile(r"[,.;:!?]+")
_CITATION_MARKER = re.compile(r"\[\d+(?:\s*[,\u2013-]\s*\d+)*\]")
# A number that directly follows one of these is an operand, not prose, even
# when the typesetter put a real space in front of it.
_OPERATOR_TOKENS = re.compile(
    r"[=+\-<>^/~*\u00b1\u00d7\u00b7\u00f7\u2212\u2213\u2264\u2265\u2260\u2248\u223c]"
    r"|[\u2190-\u21ff]"
)
# Operators and bracketed groups can sit a thin space away from the expression.
_ATTACH_GAP_POINTS = 9.0
# A bare integer only joins when it is kerned against the expression; a prose
# number such as "3 trials" keeps a real word space and stays translatable.
_TIGHT_ATTACH_GAP_POINTS = 2.5


def normalize_text(raw: str) -> tuple[str, list[int] | None]:
    """Collapse whitespace runs and return ``(normalized, raw_index_per_char)``.

    The mapping array has one entry per character of the normalised string; each
    entry is the index of the character in ``raw`` it came from. ``None`` is
    returned when normalisation did not change the string.
    """
    if not raw:
        return "", None

    characters: list[str] = []
    mapping: list[int] = []
    pending_space = False
    started = False
    last_whitespace_index = 0

    omitted = normalization_omissions(raw)
    for index, character in enumerate(raw):
        if index in omitted:
            continue
        if character.isspace():
            if started:
                pending_space = True
                last_whitespace_index = index
            continue
        if pending_space:
            characters.append(" ")
            mapping.append(last_whitespace_index)
            pending_space = False
        characters.append(character)
        mapping.append(index)
        started = True

    normalized = "".join(characters)
    if not normalized:
        return "", None
    if normalized == raw:
        return normalized, None
    return normalized, mapping


@dataclass
class _Line:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    size: float
    column: int = 0
    vertical: bool = False
    formulas: list[tuple[int, int, tuple[float, float, float, float]]] = field(default_factory=list)
    protected_kind: str | None = None


@dataclass
class _BlockDraft:
    kind: str = "text"
    lines: list[_Line] = field(default_factory=list)
    heading_level: int | None = None
    box: tuple[float, float, float, float] | None = None

    def raw_text(self) -> str:
        if self.box is not None and not self.lines:
            return ""
        return "\n".join(line.text for line in self.lines)

    def bbox(self) -> tuple[float, float, float, float]:
        if self.box is not None:
            return self.box
        return (
            min(line.x0 for line in self.lines),
            min(line.top for line in self.lines),
            max(line.x1 for line in self.lines),
            max(line.bottom for line in self.lines),
        )


class PdfParser:
    # 1.1.6: whole-expression formula protection (digits, operators, brackets,
    # hats and combining accents stay in the original crop) and a fixed point for
    # the adjacency walk. 1.1.5 froze the broken character class.
    parser_version = "1.1.6"

    def parse(self, path: Path, document_version_id: str) -> ParsedDocument:
        blocks: list[ParsedBlock] = []
        pages: list[ParsedPage] = []
        page_char_counts: list[int] = []
        metadata: dict[str, str] = {}

        with pdfplumber.open(str(path)) as pdf:
            metadata = _metadata(pdf)
            total_pages = len(pdf.pages)
            body_size = _document_body_size(pdf)

            for page_index, page in enumerate(pdf.pages):
                page_blocks, diagnostics, char_count = self._parse_page(
                    page,
                    page_index=page_index,
                    document_version_id=document_version_id,
                    body_size=body_size,
                    reading_order_offset=len(blocks),
                )
                blocks.extend(page_blocks)
                page_char_counts.append(char_count)
                pages.append(
                    ParsedPage(
                        page_index=page_index,
                        width=float(page.width),
                        height=float(page.height),
                        rotation=int(page.rotation or 0),
                        cropped=_is_cropped(page),
                        block_ids=[block.block_id for block in page_blocks],
                        diagnostics=diagnostics,
                    )
                )

        _assign_sections(blocks)
        quality = build_quality(page_char_counts, page_count=len(pages))
        sections = _build_sections(blocks)

        logger.info(
            "pdf_parsed",
            extra={
                "event_type": "document.parsed",
                "status_code": len(blocks),
            },
        )
        return ParsedDocument(
            document_version_id=document_version_id,
            parser_version=self.parser_version,
            pages=pages,
            blocks=blocks,
            sections=sections,
            quality=quality,
            metadata={**metadata, "total_pages_reported": str(total_pages),
                      "line_wrap_lexicon_sha256": lexicon_sha256()},
        )

    # --- one page -----------------------------------------------------------
    def _parse_page(
        self,
        page: pdfplumber.page.Page,
        *,
        page_index: int,
        document_version_id: str,
        body_size: float,
        reading_order_offset: int,
    ) -> tuple[list[ParsedBlock], PageDiagnostics, int]:
        lines = _page_lines(page)
        gutter = _central_gutter(lines, float(page.width))
        column_count = _assign_columns(lines) if gutter is None else 2
        if gutter is not None:
            for line in lines:
                line.column = -1 if line.x0 < gutter < line.x1 else int(line.x0 >= gutter)
        _mark_caption_lines(lines)
        column_overlap = _column_overlap(lines, column_count)
        spans = sorted(line.top for line in lines if line.column == -1)
        def layout_order(x0: float, top: float, column: int) -> tuple[int, int, float, float]:
            band = sum(y < top - _ROW_TOLERANCE_POINTS for y in spans)
            return (2 * band + int(column == -1), column, top, x0)
        lines.sort(key=lambda line: layout_order(line.x0, line.top, line.column))

        regions = page_graphical_regions(page)
        tables = page_table_regions(page)
        maths = page_math_regions(page)
        # Classify individual lines before grouping: a table/graphic line must
        # never pull adjacent body prose into its protected bounding box.
        for line in lines:
            box = BBox(x0=max(0, line.x0), y0=max(0, line.top),
                       x1=line.x1, y1=line.bottom)
            if line.protected_kind != "caption":
                if within_region(box, tables):
                    line.protected_kind = "table"
                elif within_region(box, regions):
                    line.protected_kind = "figure"
        drafts = _group_blocks(lines, body_size)
        for draft in drafts:
            if draft.kind == "caption":
                continue
            x0, top, x1, bottom = draft.bbox()
            box = BBox(x0=max(0, x0), y0=max(0, top), x1=x1, y1=bottom)
            if within_region(box, tables):
                draft.kind = "table"
                draft.heading_level = None
            elif within_region(box, regions):
                draft.kind = "figure"
                draft.heading_level = None
            elif ((formula_fragment(draft.raw_text()) or within_region(box, maths))
                  and len(re.findall(r"[A-Za-z]{3,}", re.sub(r"\(cid:\d+\)", "", draft.raw_text()))) < 5):
                draft.kind = "formula"
                draft.heading_level = None
        drafts.extend(_table_drafts(page))
        drafts.extend(_figure_drafts(page, lines))
        if gutter is None:
            drafts.sort(key=lambda draft: (draft.bbox()[1], draft.bbox()[0]))
        else:
            drafts.sort(key=lambda draft: layout_order(
                draft.bbox()[0], draft.bbox()[1],
                -1 if draft.bbox()[0] < gutter < draft.bbox()[2] else int(draft.bbox()[0] >= gutter),
            ))

        blocks: list[ParsedBlock] = []
        for order, draft in enumerate(drafts):
            # ContractModel trims strings. Build the map against exactly the
            # raw string that will be persisted, including empty table rows.
            raw_text = draft.raw_text().strip()
            normalized, mapping = normalize_text(raw_text)
            x0, top, x1, bottom = draft.bbox()
            blocks.append(
                ParsedBlock(
                    block_id=f"p{page_index:04d}-b{order:03d}",
                    page_index=page_index,
                    kind=draft.kind,  # type: ignore[arg-type]
                    text=normalized,
                    raw_text=raw_text,
                    bbox=BBox(
                        x0=round(max(0.0, x0), 2),
                        y0=round(max(0.0, top), 2),
                        x1=round(max(x1, x0 + 0.5), 2),
                        y1=round(max(bottom, top + 0.5), 2),
                    ),
                    reading_order=reading_order_offset + order,
                    heading_level=draft.heading_level,
                    raw_to_normalized=mapping,
                    formulas=_block_formulas(draft, normalized, mapping, f"p{page_index:04d}-b{order:03d}"),
                )
            )

        char_count = sum(len(line.text) for line in lines)
        box_area = sum(
            (line.x1 - line.x0) * max(line.bottom - line.top, 1.0) for line in lines
        )
        diagnostics = PageDiagnostics(
            page_index=page_index,
            char_count=char_count,
            text_coverage=round(
                text_coverage(box_area, float(page.width) * float(page.height)), 4
            ),
            reading_order_risk=reading_order_risk(
                column_count, int(page.rotation or 0), column_overlap
            ),
            column_count=column_count,
            table_parse_status="detected" if _has_tables(page) else "none",
            has_images=bool(page.images),
            notes=_page_notes(page, char_count, column_count),
        )
        # Block ids are deterministic per page; the document-level prefix is added
        # by the caller when assembling evidence ids.
        _ = document_version_id
        return blocks, diagnostics, char_count


def _metadata(pdf: pdfplumber.pdf.PDF) -> dict[str, str]:
    try:
        info = pdf.metadata or {}
    except Exception:
        info = {}
    allowed = {"Title", "Author", "Subject", "Keywords", "Producer", "Creator"}
    return {
        str(key): str(value)
        for key, value in info.items()
        if key in allowed and value not in (None, "")
    }


def _document_body_size(pdf: pdfplumber.pdf.PDF) -> float:
    sizes: list[float] = []
    for page in pdf.pages[:3]:
        for line in _page_lines(page):
            sizes.extend([line.size] * max(len(line.text), 1))
    if not sizes:
        return 12.0
    return statistics.median(sizes)


def _page_lines(page: pdfplumber.page.Page) -> list[_Line]:
    """Build text lines from words, splitting rows at large horizontal gaps.

    ``extract_text_lines`` merges different columns that share a baseline, which
    destroys reading order. Grouping words by baseline and then splitting them on
    a wide gap keeps each column's lines separate.

    Rotated pages are handled separately: their glyphs are not upright, so a
    "line" runs vertically and is grouped by ``x0`` instead of ``top``.
    """
    try:
        words = page.extract_words(
            keep_blank_chars=False,
            use_text_flow=False,
            extra_attrs=["size", "upright", "fontname"],
            x_tolerance_ratio=0.1,
        )
    except Exception:
        return []
    if not words:
        return []

    upright_words = sum(1 for word in words if word.get("upright", True))
    if upright_words * 2 < len(words):
        return _vertical_lines(words)
    upright = [word for word in words if word.get("upright", True)]
    lines = _horizontal_lines(upright)
    gutter = _central_gutter(lines, float(page.width))
    if gutter is None:
        gutter = _aligned_gutter(upright, float(page.width))
    return _horizontal_lines(upright, gutter=gutter) if gutter is not None else lines


def _word_size(word: dict) -> float:  # type: ignore[type-arg]
    return float(word.get("size") or word.get("height") or 12.0)


def _roman_math_scripts(words: list[dict]) -> set[int]:  # type: ignore[type-arg]
    """Recognize Roman labels directly attached to a larger math variable.

    Page-wide median font size is unreliable around dense figure labels. Require
    an almost touching right edge and a real vertical script shift instead.
    """
    bases = [word for word in words
             if _MATH_FONT.search(str(word.get("fontname", "")))
             and str(word["text"]).isalpha() and len(str(word["text"])) <= 2]
    scripts: set[int] = set()
    for word in words:
        if (not re.fullmatch(r"[A-Za-z]+", str(word["text"]))
                or _MATH_FONT.search(str(word.get("fontname", "")))):
            continue
        for base in bases:
            height = float(base["bottom"])-float(base["top"])
            shift = ((float(word["top"])+float(word["bottom"])) -
                     (float(base["top"])+float(base["bottom"]))) / 2
            if (_word_size(word) <= _word_size(base)*.8
                    and abs(float(word["x0"])-float(base["x1"])) <= 1.5
                    and height*.2 <= abs(shift) <= height*.85):
                scripts.add(id(word))
                break
    return scripts


def _aligned_gutter(words: list[dict], width: float) -> float | None:  # type: ignore[type-arg]
    """Recover a narrow center gap when both columns share every baseline.

    A natural space in one fullwidth sentence is insufficient: at least four
    rows must repeat both inner edges to within one PDF point.
    """
    provisional = _horizontal_lines(words, gutter=width / 2)
    left = [line for line in provisional if line.x0 < width * .4
            and width * .4 < line.x1 <= width / 2 and len(line.text) > 35]
    right = [line for line in provisional if width / 2 <= line.x0 < width * .6
             and line.x1 - line.x0 > width * .2 and len(line.text) > 35]
    pairs: dict[tuple[int, int], list[tuple[float, float]]] = {}
    for a in left:
        for b in right:
            if abs(a.top-b.top) <= _ROW_TOLERANCE_POINTS and 2 <= b.x0-a.x1 <= 12:
                pairs.setdefault((round(a.x1), round(b.x0)), []).append((a.x1, b.x0))
    sustained = [values for values in pairs.values() if len(values) >= 4]
    if not sustained:
        return None
    edges = max(sustained, key=len)
    return statistics.median((end+start)/2 for end, start in edges)


def _horizontal_lines(words: list[dict], gutter: float | None = None) -> list[_Line]:  # type: ignore[type-arg]
    # Text-top clustering splits subscripts/superscripts away from their prose.
    # Build visual rows from ordinary-size glyphs, then attach small glyphs to
    # the nearest row center. Centers stay fixed as scripts are attached.
    weighted_sizes = [_word_size(w) for w in words for _ in range(max(1, len(str(w["text"]))))]
    body_size = statistics.median(weighted_sizes) if weighted_sizes else 10.
    roman_scripts = _roman_math_scripts(words)
    main = [w for w in words if _word_size(w) >= body_size * .85 and id(w) not in roman_scripts]
    small = [w for w in words if _word_size(w) < body_size * .85 or id(w) in roman_scripts]
    rows: list[list[dict]] = []  # type: ignore[type-arg]
    centers: list[float] = []
    heights: list[float] = []
    for word in sorted(main, key=lambda w: ((float(w["top"])+float(w["bottom"]))/2, float(w["x0"]))):
        center = (float(word["top"])+float(word["bottom"]))/2
        nearest = min(range(len(rows)), key=lambda i: abs(center-centers[i])) if rows else None
        if nearest is not None and abs(center-centers[nearest]) <= _ROW_TOLERANCE_POINTS:
            rows[nearest].append(word)
            centers[nearest] = statistics.median((float(w["top"])+float(w["bottom"]))/2 for w in rows[nearest])
            heights[nearest] = statistics.median(float(w["bottom"])-float(w["top"]) for w in rows[nearest])
        else:
            rows.append([word])
            centers.append(center)
            heights.append(float(word["bottom"])-float(word["top"]))
    for word in sorted(small, key=lambda w: ((float(w["top"])+float(w["bottom"]))/2, float(w["x0"]))):
        center = (float(word["top"])+float(word["bottom"]))/2
        is_script = id(word) in roman_scripts or bool(_MATH_FONT.search(str(word.get("fontname", "")))) \
            or bool(re.fullmatch(r"[0-9+\u2212.,]+", str(word["text"])))
        candidates = [i for i in range(len(rows))
                      if abs(center-centers[i]) <= max(2.5, heights[i]*(.85 if is_script else .58))]
        math_rows = {i for i in candidates if is_script and any(
            _MATH_FONT.search(str(w.get("fontname", "")))
            and float(w["x0"])-8 <= float(word["x1"]) and float(w["x1"])+8 >= float(word["x0"])
            for w in rows[i])}
        if candidates:
            nearest = min(candidates, key=lambda i: abs(center-centers[i])-(3 if i in math_rows else 0))
            rows[nearest].append(word)
        else:
            rows.append([word])
            centers.append(center)
            heights.append(float(word["bottom"])-float(word["top"]))
    rows = [row for _, row in sorted(zip(centers, rows, strict=True), key=lambda pair: pair[0])]

    lines: list[_Line] = []
    for row in rows:
        row_words = sorted(row, key=lambda word: float(word["x0"]))
        # Only an established gutter permits a small-gap split. Preserve
        # fullwidth structural lines, which intentionally interrupt both columns.
        row_text = " ".join(str(word["text"]) for word in row_words)
        structural = bool(_CAPTION.match(row_text.strip())) or (
            len(row_text) <= _MAX_HEADING_CHARS and
            _line_size(row_words, body_size) >= body_size * _HEADING_SIZE_FACTOR)
        segments: list[list[dict]] = [[row_words[0]]]  # type: ignore[type-arg]
        for word in row_words[1:]:
            gap = float(word["x0"]) - float(segments[-1][-1]["x1"])
            marker = bool(_CAPTION.fullmatch(" ".join(str(w["text"]) for w in segments[-1])))
            crosses_gutter = (gutter is not None and not structural
                              and float(segments[-1][-1]["x1"]) <= gutter <= float(word["x0"])
                              and gap >= max(2., body_size * .25))
            if (gap > 12.0 and not (marker and gap <= max(18., body_size*2))) or crosses_gutter:
                segments.append([word])
            else:
                segments[-1].append(word)

        for segment in segments:
            text = " ".join(str(word["text"]) for word in segment).strip()
            if not text:
                continue
            lines.append(
                _Line(
                    text=text,
                    x0=min(float(word["x0"]) for word in segment),
                    x1=max(float(word["x1"]) for word in segment),
                    top=min(float(word["top"]) for word in segment),
                    bottom=max(float(word["bottom"]) for word in segment),
                    size=_line_size(segment, body_size),
                    formulas=_line_formulas(segment),
                )
            )
    return lines



def _line_size(words: list[dict], body_size: float) -> float:  # type: ignore[type-arg]
    preferred = [w for w in words if _word_size(w) >= body_size*.85]
    effective = preferred or words
    weighted = [_word_size(w) for w in effective for _ in range(max(1, len(str(w["text"]))))]
    median = statistics.median(weighted)
    largest = max(_word_size(w) for w in words)
    return largest if largest <= median*1.3 else median


def _line_formulas(words: list[dict]) -> list[tuple[int, int, tuple[float, float, float, float]]]:  # type: ignore[type-arg]
    """Identify source math tokens by font/geometry, keeping their real glyph box."""
    if not words:
        return []
    roman_scripts = _roman_math_scripts(words)
    text = [str(word["text"]) for word in words]
    math_font = [bool(_MATH_FONT.search(str(word.get("fontname", "")))) for word in words]
    selected = [math_font[index] or "(cid:" in text[index] or id(word) in roman_scripts
                for index, word in enumerate(words)]
    # Roman digits/operators/functions next to mathematical glyphs belong to that
    # expression, while ordinary numeric prose stays translatable. Iterate to a
    # fixed point: a set literal such as "l t = { l t, 1 , ..., l t,N }" needs a
    # longer chain than three rounds, and stopping early dropped its tail.
    changed = True
    while changed:
        changed = False
        for index in range(len(words)):
            if selected[index] or not _MATH_ATOM.fullmatch(text[index]):
                continue
            if _CITATION_MARKER.fullmatch(text[index]):
                continue
            if _PROSE_PUNCTUATION.fullmatch(text[index]) and not math_font[index]:
                continue
            limit = (_TIGHT_ATTACH_GAP_POINTS
                     if (re.fullmatch(r"[0-9]+", text[index]) and not math_font[index]
                         and not (index > 0 and selected[index - 1]
                                  and _OPERATOR_TOKENS.fullmatch(text[index - 1])))
                     else _ATTACH_GAP_POINTS)
            for neighbour in (index - 1, index + 1):
                if not (0 <= neighbour < len(words)) or not selected[neighbour]:
                    continue
                if _horizontal_gap(words[index], words[neighbour]) <= limit:
                    selected[index] = True
                    changed = True
                    break
    spans: list[tuple[int, int, tuple[float, float, float, float]]] = []
    offset = 0
    for i, word in enumerate(words):
        value = str(word["text"])
        box = (float(word["x0"]),float(word["top"]),float(word["x1"]),float(word["bottom"]))
        if selected[i]:
            if spans and i > 0 and selected[i-1] and float(word["x0"])-float(words[i-1]["x1"]) <= _ATTACH_GAP_POINTS:
                previous = spans[-1]
                b = previous[2]
                spans[-1] = (previous[0],offset+len(value),
                             (min(b[0],box[0]),min(b[1],box[1]),max(b[2],box[2]),max(b[3],box[3])))
            else:
                spans.append((offset,offset+len(value),box))
        offset += len(value)+1
    return spans


def _horizontal_gap(left: dict, right: dict) -> float:  # type: ignore[type-arg]
    """Signed gap between two glyph boxes; negative means they overlap."""
    return (max(float(left["x0"]), float(right["x0"]))
            - min(float(left["x1"]), float(right["x1"])))


def _block_formulas(draft: _BlockDraft, normalized: str, mapping: list[int] | None,
                    block_id: str) -> list[InlineFormula]:
    raw = draft.raw_text()
    leading = len(raw) - len(raw.lstrip())
    normalized_map = [index+leading for index in (mapping or list(range(len(raw.strip()))))]
    result: list[InlineFormula] = []
    offset = 0
    for line in draft.lines:
        for start, end, coords in line.formulas:
            indices = [i for i, raw_index in enumerate(normalized_map) if offset+start <= raw_index < offset+end]
            if not indices:
                continue
            first, last = indices[0],indices[-1]+1
            x0,y0,x1,y1=coords
            result.append(InlineFormula(formula_id="f-"+hashlib.sha256(
                f"{block_id}:{first}:{last}".encode()).hexdigest()[:20],
                label=len(result)+1,start_char=first,end_char=last,
                source_text=normalized[first:last],
                bbox=BBox(x0=max(0,x0),y0=max(0,y0),x1=max(x1,x0+.5),y1=max(y1,y0+.5))))
        offset += len(line.text)+1
    return result


def _vertical_lines(words: list[dict]) -> list[_Line]:  # type: ignore[type-arg]
    ordered = sorted(words, key=lambda word: (float(word["x0"]), float(word["top"])))
    groups: list[list[dict]] = []  # type: ignore[type-arg]
    group_x: list[float] = []
    for word in ordered:
        x0 = float(word["x0"])
        if groups and abs(x0 - group_x[-1]) <= _ROW_TOLERANCE_POINTS:
            groups[-1].append(word)
        else:
            groups.append([word])
            group_x.append(x0)

    lines: list[_Line] = []
    for group in groups:
        column_words = sorted(group, key=lambda word: float(word["top"]))
        text = " ".join(str(word["text"]) for word in column_words).strip()
        if not text:
            continue
        lines.append(
            _Line(
                text=text,
                x0=min(float(word["x0"]) for word in column_words),
                x1=max(float(word["x1"]) for word in column_words),
                top=min(float(word["top"]) for word in column_words),
                bottom=max(float(word["bottom"]) for word in column_words),
                size=float(statistics.median([_word_size(word) for word in column_words])),
                vertical=True,
            )
        )
    return lines


def _central_gutter(lines: list[_Line], width: float) -> float | None:
    """Require sustained prose on each side of the central gap."""
    left = [line for line in lines if line.x0 < width * .4
            and width * .4 < line.x1 < width * .51 and len(line.text) > 35]
    right = [line for line in lines if width * .49 < line.x0 < width * .65
             and line.x1 - line.x0 > width * .2 and len(line.text) > 35]
    if len(left) < 4 or len(right) < 4:
        return None
    end = statistics.median(line.x1 for line in left)
    # A reference list may have many hanging-indent continuation lines. Their
    # median start lies inside the right column; use its sustained inner edge.
    starts = sorted(line.x0 for line in right)
    start = starts[max(0, len(starts) // 10)]
    return (end + start) / 2 if start - end >= max(2., width * .004) else None


def _assign_columns(lines: list[_Line]) -> int:
    """Cluster line start positions into columns; returns the column count."""
    if len(lines) < 2:
        for line in lines:
            line.column = 0
        return 1

    starts = sorted({round(line.x0, 1) for line in lines})
    clusters: list[list[float]] = []
    for start in starts:
        if not clusters or start - clusters[-1][-1] > COLUMN_GUTTER_POINTS:
            clusters.append([start])
        else:
            clusters[-1].append(start)

    if len(clusters) == 1:
        for line in lines:
            line.column = 0
        return 1

    # Require a meaningful number of lines in every cluster, otherwise treat the
    # page as single column (an indented paragraph is not a second column).
    minima = max(2, len(lines) // 10)
    counts = [0] * len(clusters)
    assignment: list[int] = []
    for line in lines:
        best = min(
            range(len(clusters)),
            key=lambda index: min(abs(line.x0 - start) for start in clusters[index]),
        )
        assignment.append(best)
        counts[best] += 1
    if any(count < minima for count in counts):
        for line in lines:
            line.column = 0
        return 1

    for line, column in zip(lines, assignment, strict=True):
        line.column = column
    return len(clusters)


def _column_overlap(lines: list[_Line], column_count: int) -> float:
    if column_count < 2:
        return 0.0
    spans: dict[int, list[float]] = {}
    for line in lines:
        spans.setdefault(line.column, []).extend([line.top, line.bottom])
    if len(spans) < 2:
        return 0.0
    ranges = [(min(values), max(values)) for values in spans.values()]
    shortest = min(high - low for low, high in ranges)
    if shortest <= 0:
        return 0.0
    overlap = max(0.0, min(high for _, high in ranges) - max(low for low, _ in ranges))
    return overlap / shortest


def _mark_caption_lines(lines: list[_Line]) -> None:
    """Keep a caption's nearby equal-size lines in its original column band."""
    for first in lines:
        if not _CAPTION.match(first.text.strip()):
            continue
        first.protected_kind = "caption"
        previous = first
        while True:
            candidates = [line for line in lines
                          if line.top > previous.top + _ROW_TOLERANCE_POINTS
                          and abs(line.x0-first.x0) <= 2
                          and line.x1 <= first.x1 + 2]
            if not candidates:
                break
            following = min(candidates, key=lambda line: line.top)
            gap = following.top - previous.bottom
            if (abs(following.size-first.size) > .5
                    or gap < -_ROW_TOLERANCE_POINTS
                    or gap > max(3., (previous.bottom-previous.top)*.6)
                    or _CAPTION.match(following.text.strip())):
                break
            following.protected_kind = "caption"
            following.column = first.column
            previous = following


def _group_blocks(lines: list[_Line], body_size: float) -> list[_BlockDraft]:
    drafts: list[_BlockDraft] = []
    current: _BlockDraft | None = None
    previous: _Line | None = None
    previous_column = -1

    for line in lines:
        heading_level = None if line.protected_kind else _heading_level(line, body_size)
        caption = not line.protected_kind and bool(_CAPTION.match(line.text.strip()))

        starts_new = (
            current is None
            or previous is None
            or line.column != previous_column
            or heading_level is not None
            or current.heading_level is not None
            or caption
            or (previous is not None and line.protected_kind != previous.protected_kind)
            # Vertical (rotated) text lines are never merged into one paragraph.
            or line.vertical
            or previous.vertical
            # Lines whose horizontal ranges do not overlap are never one paragraph
            # (rotated text, tables inside body text, side notes).
            or abs(line.x0 - previous.x0) > COLUMN_GUTTER_POINTS
            or (line.top - previous.bottom) > _LINE_HEIGHT_FACTOR * max(previous.bottom - previous.top, line.size)
            or abs(line.size - previous.size) > max(0.75, previous.size * 0.12)
        )

        if line.protected_kind and starts_new:
            current = _BlockDraft(kind=line.protected_kind, lines=[line])
            drafts.append(current)
        elif heading_level is not None:
            current = _BlockDraft(kind="heading", lines=[line], heading_level=heading_level)
            drafts.append(current)
        elif caption:
            current = _BlockDraft(kind="caption", lines=[line])
            drafts.append(current)
        elif starts_new:
            current = _BlockDraft(kind="text", lines=[line])
            drafts.append(current)
        else:
            # ``starts_new`` is False only when a block is already open.
            assert current is not None
            current.lines.append(line)

        previous = line
        previous_column = line.column

    return drafts


def _heading_level(line: _Line, body_size: float) -> int | None:
    text = line.text.strip()
    if (not text or len(text) > _MAX_HEADING_CHARS or line.vertical
            or re.search(r"IEEE International Conference|University|Laboratory|Institute|College of", text, re.I)):
        return None

    numbered = _NUMBERED_HEADING.match(text)
    if (numbered and not line.formulas and len(numbered.group(1).split(".")[0]) <= 2
            and len(re.findall(r"[A-Za-z\u4e00-\u9fff]", text[numbered.end(1):])) >= 5
            and not re.search(r"[=\u2208\u223c]|cid:|[0-9].*[%>]", text[numbered.end(1):])):
        depth = numbered.group(1).count(".") + 1
        return max(1, min(depth, 6))

    if re.match(r"^[IVX]+\.\s+[A-Z][A-Z ]{3,}$", text):
        return 1

    if text.lower().rstrip(":").strip() in _NAMED_HEADINGS:
        return 1

    if (not line.formulas and body_size > 0 and line.size >= body_size * _HEADING_SIZE_FACTOR
            and len(re.findall(r"[A-Za-z\u4e00-\u9fff]", text)) >= 4
            and not re.search(r"IEEE International Conference|University|Laboratory|Institute", text, re.I)):
        return 1
    return None


def _has_tables(page: pdfplumber.page.Page) -> bool:
    try:
        return bool(page.find_tables())
    except Exception:
        return False


def _table_drafts(page: pdfplumber.page.Page) -> list[_BlockDraft]:
    drafts: list[_BlockDraft] = []
    try:
        tables = page.find_tables()
    except Exception:
        return drafts
    for table in tables:
        try:
            rows = table.extract() or []
        except Exception:
            rows = []
        text = "\n".join(
            " | ".join((cell or "").strip() for cell in row) for row in rows if row
        )
        box = table.bbox  # (x0, top, x1, bottom) in pdfplumber coordinates
        drafts.append(
            _BlockDraft(
                kind="table",
                box=(float(box[0]), float(box[1]), float(box[2]), float(box[3])),
                lines=[_Line(text=text, x0=box[0], x1=box[2], top=box[1], bottom=box[3], size=10.0)]
                if text
                else [],
            )
        )
    return drafts


def _figure_drafts(page: pdfplumber.page.Page, lines: list[_Line]) -> list[_BlockDraft]:
    drafts: list[_BlockDraft] = []
    for image in page.images:
        box = (
            float(image.get("x0", 0.0)),
            float(image.get("top", 0.0)),
            float(image.get("x1", 0.0)),
            float(image.get("bottom", 0.0)),
        )
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        drafts.append(_BlockDraft(kind="figure", box=box))
    return drafts


def _page_notes(page: pdfplumber.page.Page, char_count: int, column_count: int) -> list[str]:
    notes: list[str] = []
    if char_count == 0:
        notes.append("no extractable text on this page")
    if column_count > 1:
        notes.append(f"{column_count} text columns detected")
    if int(page.rotation or 0) % 360 != 0:
        notes.append(f"page rotated {int(page.rotation)} degrees")
    if _is_cropped(page):
        notes.append("visible CropBox differs from MediaBox")
    return notes


def _is_cropped(page: pdfplumber.page.Page) -> bool:
    """True when the visible area is smaller than or offset from the media box.

    pdfplumber reports glyph boxes in media-box space but pdfium renders the crop
    box, so the translated-PDF renderer cannot place crops without a per-page
    transform. Recording it lets the pipeline refuse instead of misplacing them.
    """
    try:
        crop = tuple(round(float(value), 2) for value in page.cropbox)
        media = tuple(round(float(value), 2) for value in page.mediabox)
    except (AttributeError, TypeError, ValueError):
        return False
    return crop != media


def _assign_sections(blocks: list[ParsedBlock]) -> None:
    stack: list[ParsedBlock] = []
    for block in blocks:
        if block.kind == "heading" and block.heading_level is not None:
            while stack and (stack[-1].heading_level or 0) >= block.heading_level:
                stack.pop()
            stack.append(block)
            block.section_path = [item.text for item in stack]
        else:
            block.section_path = [item.text for item in stack]


def _build_sections(blocks: list[ParsedBlock]) -> list[SectionNode]:
    roots: list[SectionNode] = []
    stack: list[SectionNode] = []
    for block in blocks:
        if block.kind != "heading":
            continue
        node = SectionNode(
            title=block.text,
            level=block.heading_level or 1,
            page_index=block.page_index,
            block_id=block.block_id,
        )
        while stack and stack[-1].level >= node.level:
            stack.pop()
        if stack:
            stack[-1].children.append(node)
        else:
            roots.append(node)
        stack.append(node)
    return roots


def _collapse(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()

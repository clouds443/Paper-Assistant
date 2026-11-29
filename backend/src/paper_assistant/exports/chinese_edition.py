"""Flowing Chinese PDF with source-space and destination-space coordinates.

PDF backgrounds are blank. Only explicitly identified graphic and math regions
are copied from the source. All coordinates in the alignment use top-left points.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

import pypdfium2 as pdfium
from PIL import ImageFont
from pydantic import BaseModel, Field
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas

from paper_assistant.exports.fonts import font_receipt, register_primary_font
from paper_assistant.exports.translated_pdf import _draw_line, _glyph_font
from paper_assistant.research.edition_identifiers import unprotected_text
from paper_assistant.schemas.documents import BBox

EDITION_REVISION = "21"
Box = tuple[float, float, float, float]
ItemKind = Literal[
    "title",
    "heading",
    "subheading",
    "paragraph",
    "list",
    "caption",
    "reference",
    "footnote",
    "publication_page",
    "publication_note",
    "figure",
    "table",
    "formula",
]


class FormulaLabel(BaseModel):
    box: Box
    text: str
    source_identifiers: tuple[str, ...] = ()


class SourcePart(BaseModel):
    block_id: str
    bbox: BBox
    page_index: int | None = Field(default=None, ge=0)
    column_index: int | None = Field(default=None, ge=0)


class InlineCrop(BaseModel):
    label: int = Field(ge=1)
    box: Box
    formula_id: str = ""
    masks: list[Box] = Field(default_factory=list)


class EditionItem(BaseModel):
    id: str = Field(min_length=1)
    kind: ItemKind
    page: int = Field(ge=0)
    box: Box
    text: str = ""
    inline: list[InlineCrop] = Field(default_factory=list)
    display_parts: dict[str, Box] = Field(default_factory=dict)
    replacements: list[FormulaLabel] = Field(default_factory=list)
    masks: list[Box] = Field(default_factory=list)
    link: str | None = None
    address_links: dict[str, str] = Field(default_factory=dict)
    caption_for: str | None = None
    list_marker: str | None = None
    source_parts: tuple[SourcePart, ...] = ()
    source_identifiers: tuple[str, ...] = ()


class _BlockCrop(InlineCrop):
    """A separately parsed source block painted inline with its original alignment ID."""

    block_id: str


class _JoinedCrop(InlineCrop):
    orphan: EditionItem
    fragments: list[InlineCrop] = Field(default_factory=list)


def _inline_equalities(flow: list[EditionItem], source: pdfium.PdfDocument) -> list[EditionItem]:
    result: list[EditionItem] = []
    for index, item in enumerate(flow):
        if index < 2 or item.kind != "paragraph" or not item.text.lstrip().startswith(("[", "［")):
            result.append(item)
            continue
        lhs, op = flow[index - 2 : index]
        marker = re.search(r"〔式(\d+)〕\s*$", lhs.text)
        if not (
            lhs.kind == "paragraph"
            and op.kind == "formula"
            and marker
            and lhs.page == op.page == item.page
            and not (op.text or op.masks or op.display_parts or op.replacements)
        ):
            result.append(item)
            continue
        last = next((f for f in lhs.inline if f.label == int(marker[1])), None)
        x0, y0, x1, y1 = op.box
        h = y1 - y0
        if not (
            last
            and 0 < x1 - x0 <= 1.6 * h
            and -0.2 <= x0 - last.box[2] <= 2 * h
            and min(y1, last.box[3]) - max(y0, last.box[1])
            >= min(h, last.box[3] - last.box[1]) * 0.55
            and abs(y1 - lhs.box[3]) <= h * 0.5
            and -0.35 * h <= item.box[1] - y1 <= h
            and abs(item.box[0] - lhs.box[0]) <= h
        ):
            result.append(item)
            continue
        page = source[op.page]
        try:
            _bounds(op.box, *page.get_size())
            text_page = page.get_textpage()
            try:
                glyph = text_page.get_text_bounded(
                    x0, page.get_height() - y1, x1, page.get_height() - y0
                )
            finally:
                text_page.close()
        finally:
            page.close()
        if glyph.strip() != "=":
            result.append(item)
            continue
        label = max((f.label for f in item.inline), default=0) + 1
        equals = _BlockCrop(label=label, box=op.box, block_id=op.id)
        result[-1] = item.model_copy(
            update={
                "text": f"〔式{label}〕 " + item.text,
                "inline": [equals, *item.inline],
            }
        )
    return result


_UNITS = {
    "mm",
    "cm",
    "km",
    "ms",
    "kg",
    "mg",
    "kHz",
    "Hz",
    "GHz",
    "MHz",
    "kW",
    "Pa",
    "kPa",
    "MPa",
    "mV",
    "dB",
    "rad",
    "min",
    "mol",
    "mL",
    "nm",
    "ns",
    "µm",
}
_MATH = {
    "sin",
    "cos",
    "tan",
    "exp",
    "log",
    "ln",
    "max",
    "min",
    "argmax",
    "argmin",
    "lim",
    "det",
    "diag",
}


def english_words(text: str) -> list[str]:
    """Letters in math and standard units are meaningful. Prose and acronyms need Chinese."""
    return sorted(
        {
            s
            for s in re.findall(r"[A-Za-z]+", text)
            if len(s) > 1 and s not in _UNITS and s not in _MATH
        }
    )


def _bounds(box: Box, width: float, height: float) -> None:
    x0, y0, x1, y1 = box
    if not (
        all(math.isfinite(n) for n in box)
        and 0 <= x0 < x1 <= width + 0.02
        and 0 <= y0 < y1 <= height + 0.02
    ):
        raise ValueError(f"源区域超出页面或无效：{box}")


def _rect(box: Box) -> dict[str, float]:
    return dict(zip(("x0", "y0", "x1", "y1"), box, strict=True))


@lru_cache(maxsize=8)
def _outline_font(filename: str) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(filename, 256)


@lru_cache(maxsize=1024)
def _ink_edges(filename: str, char: str) -> tuple[float, float] | None:
    mask, offset = _outline_font(filename).getmask2(char, mode="L")
    box = mask.getbbox()
    if not box:
        return None
    return ((offset[0] + box[0]) / 256, (offset[0] + box[2]) / 256)


def render_edition(
    source: Path, items: list[EditionItem], *, pair_adjacent: bool = True
) -> tuple[bytes, dict[str, Any]]:
    identifiers = [key for item in items for key in (item.id, *item.display_parts)]
    if not items or len(set(identifiers)) != len(identifiers):
        raise ValueError("中文版面需要非空且唯一的来源标识")
    folios: dict[int, list[EditionItem]] = {}
    body_pages: set[int] = set()
    for item in items:
        if item.display_parts:
            x0, y0, x1, y1 = item.box
            if item.kind != "formula" or any(
                not (x0 <= a < c <= x1 and y0 <= b < d <= y1)
                for a, b, c, d in item.display_parts.values()
            ):
                raise ValueError(f"{item.id} 的公式导航区域与原公式裁图不符")
        if "\ufffd" in item.text or "(cid:" in item.text:
            raise ValueError(f"{item.id} 含乱码")
        if item.kind == "publication_page":
            label = item.text.strip()
            if not label or len(label.splitlines()) != 1:
                raise ValueError(f"{item.id} 原刊页码应为非空单行标签")
            entries = folios.setdefault(item.page, [])
            if entries and entries[0].text.strip() != label:
                raise ValueError(
                    f"源页 {item.page + 1} 原刊页码冲突：{entries[0].text.strip()} / {label}"
                )
            entries.append(item)
            continue
        if item.kind != "publication_note":
            body_pages.add(item.page)
        words = english_words(unprotected_text(item.text, item.source_identifiers))
        if words:
            raise ValueError(f"{item.id} 含未翻译英文：{'、'.join(words)}")
    # Keep one page-opening entry on folio-only pages. Elsewhere metadata must
    # neither consume a row nor separate a graphic from its adjacent caption.
    flow = [
        item
        for item in items
        if item.kind != "publication_note"
        and (
            item.kind != "publication_page"
            or (item.page not in body_pages and item is folios[item.page][0])
        )
    ]
    with pdfium.PdfDocument(source) as pdf:
        from paper_assistant.exports.edition_script_crops import join_script_crops

        flow = join_script_crops(source, flow)
        flow = _inline_equalities(flow, pdf)
        layout = _EditionLayout(
            pdf, next((i.text for i in items if i.kind == "title"), "论文中文译本"), folios
        )
        try:
            bound: dict[str, list[EditionItem]] = {}
            graphics = {i.id: i for i in flow if i.kind in {"figure", "table"}}
            for i in flow:
                if i.caption_for is not None:
                    target = graphics.get(i.caption_for)
                    if i.kind != "caption" or target is None or i.page != target.page:
                        raise ValueError(f"{i.id} 的图表题注与原图表不符")
                    bound.setdefault(i.caption_for, []).append(i)
            flow = [i for i in flow if i.caption_for is None]
            index = 0
            while index < len(flow):
                item = flow[index]
                if item.id in bound:
                    graphic, captions = item, bound[item.id]
                elif (
                    pair_adjacent
                    and index + 1 < len(flow)
                    and flow[index + 1].id not in bound
                    and layout.caption_pair(item, flow[index + 1])
                ):
                    second = flow[index + 1]
                    graphic, caption = (second, item) if item.kind == "caption" else (item, second)
                    captions = [caption]
                    index += 1
                else:
                    layout.add(item)
                    index += 1
                    continue
                notes = []
                if graphic.kind == "table":
                    previous_bottom = graphic.box[3]
                    for note in flow[index + 1 :]:
                        if (
                            note.kind != "footnote"
                            or note.page != graphic.page
                            or not -2 <= note.box[1] - previous_bottom <= 18
                            or not graphic.box[0]
                            <= (note.box[0] + note.box[2]) / 2
                            <= graphic.box[2]
                        ):
                            break
                        notes.append(note)
                        previous_bottom = note.box[3]
                layout.add_pair(graphic, captions, notes)
                index += 1
            layout.add_endnotes([i for i in items if i.kind == "publication_note"])
            return layout.finish()
        finally:
            if layout.bitmap is not None:
                layout.bitmap.close()


class _EditionLayout:
    width, height = float(A4[0]), float(A4[1])
    margin = 46.0
    bottom = 46.0
    usable = width - 2 * margin

    def __init__(
        self, source: pdfium.PdfDocument, title: str, folios: dict[int, list[EditionItem]]
    ):
        self.source = source
        self.folios = folios
        self.output = BytesIO()
        self.canvas = Canvas(self.output, pagesize=A4, pageCompression=1, invariant=1)
        self.canvas.setTitle(title)
        self.font = register_primary_font()
        self.pages: list[dict[str, Any]] = []
        self.anchors: list[dict[str, Any]] = []
        self.counts: Counter[int] = Counter()
        self.source_page = -1
        self.y = self.height - self.margin
        self.bitmap: Any = None
        self.source_size = (0.0, 0.0)
        self.outline_level = -1

    def new_page(self, source_page: int) -> None:
        if self.pages:
            self.canvas.showPage()
        if source_page != self.source_page:
            if source_page >= len(self.source):
                raise ValueError(f"源页不存在：{source_page + 1}")
            if self.bitmap is not None:
                self.bitmap.close()
                self.bitmap = None
            page = self.source[source_page]
            try:
                self.source_size = page.get_size()
                if page.get_rotation():
                    raise ValueError("当前源页旋转需要单独校准")
            finally:
                page.close()
        self.source_page = source_page
        index = len(self.pages)
        self.pages.append(
            {
                "source_page_index": source_page,
                "translated_page_index": index,
                "continuation": self.counts[source_page],
            }
        )
        self.counts[source_page] += 1
        self.y = self.height - self.margin
        c = self.canvas
        c.setFillColor(HexColor("#536779"))
        size, baseline = 8, 23
        c.setFont(self.font, size)
        footer = f"中文译本　·　原文第 {source_page + 1} 页"
        entries = self.folios.get(source_page, [])
        if entries:
            label = entries[0].text.strip()
            self.pages[-1]["source_page_label"] = label
            footer += "　·　原刊页 "
            left = self.margin + pdfmetrics.stringWidth(footer, self.font, size)
            width = pdfmetrics.stringWidth(label, self.font, size)
            number_width = pdfmetrics.stringWidth(str(index + 1), self.font, size)
            if left + width + size > self.width - self.margin - number_width:
                raise ValueError(f"原刊页码超出页脚宽度：{label}")
            top = baseline + pdfmetrics.getDescent(self.font, size) + size
            for item in entries:
                _bounds(item.box, *self.source_size)
                self.anchor(item, item.box, left, top, width, size)
            footer += label
        c.drawString(self.margin, baseline, footer)
        c.drawRightString(self.width - self.margin, baseline, str(index + 1))
        c.setStrokeColor(HexColor("#cbd4db"))
        c.line(self.margin, 35, self.width - self.margin, 35)

    def ensure_space(self, height: float) -> None:
        if self.y - height < self.bottom:
            self.new_page(self.source_page)

    def picture(
        self, box: Box, left: float, top: float, width: float, height: float, masks: list[Box]
    ) -> None:
        sw, sh = self.source_size
        _bounds(box, sw, sh)
        if self.bitmap is None:
            page = self.source[self.source_page]
            try:
                buffer = page.render(scale=min(4.2, 4500 / max(sw, sh)))
                try:
                    self.bitmap = buffer.to_pil().convert("RGB")
                finally:
                    buffer.close()
            finally:
                page.close()
        rx, ry = self.bitmap.width / sw, self.bitmap.height / sh
        x0, y0, x1, y1 = box
        with self.bitmap.crop(
            (math.floor(x0 * rx), math.floor(y0 * ry), math.ceil(x1 * rx), math.ceil(y1 * ry))
        ) as portion:
            for a, b, c, d in masks:
                a, b, c, d = max(a, x0), max(b, y0), min(c, x1), min(d, y1)
                if a >= c or b >= d:
                    raise ValueError("用于去除相邻墨迹的遮罩与公式无交集")
                portion.paste(
                    "white",
                    (
                        math.floor(a * rx) - math.floor(x0 * rx),
                        math.floor(b * ry) - math.floor(y0 * ry),
                        math.ceil(c * rx) - math.floor(x0 * rx),
                        math.ceil(d * ry) - math.floor(y0 * ry),
                    ),
                )
            self.canvas.drawImage(ImageReader(portion), left, top - height, width, height)

    def anchor(
        self,
        item: EditionItem,
        source: Box,
        left: float,
        top: float,
        width: float,
        height: float,
        formula_id: str | None = None,
    ) -> None:
        a = {
            "block_id": item.id,
            "source_page_index": item.page,
            "translated_page_index": len(self.pages) - 1,
            "source_bbox": _rect(source),
            "translated_bbox": _rect(
                (left, self.height - top, left + width, self.height - top + height)
            ),
        }
        if formula_id:
            a.update(role="formula", formula_id=formula_id)
        elif item.source_parts:
            a["source_parts"] = [part.model_dump(exclude_none=True) for part in item.source_parts]
        elif item.kind == "publication_note":
            a["role"] = "publication_note"
            if item.page != self.source_page:
                sources = self.pages[-1].setdefault("endnote_source_pages", [])
                if item.page not in sources:
                    sources.append(item.page)
        self.anchors.append(a)

    def add(self, item: EditionItem) -> None:
        if item.page != self.source_page:
            self.new_page(item.page)
        if item.kind == "publication_page":
            return
        _bounds(item.box, *self.source_size)
        if item.kind in {"figure", "table", "formula"} and not item.text:
            self.graphic(item)
        else:
            if not item.text.strip():
                raise ValueError(f"{item.id} 缺少译文")
            self.paragraph(item)

    @staticmethod
    def caption_pair(first: EditionItem, second: EditionItem) -> bool:
        return first.page == second.page and (
            (first.kind == "caption" and second.kind == "table")
            or (first.kind == "figure" and second.kind == "caption")
        )

    def add_pair(
        self, graphic: EditionItem, captions: list[EditionItem], notes: list[EditionItem]
    ) -> None:
        if graphic.page != self.source_page:
            self.new_page(graphic.page)
        for item in [graphic, *captions]:
            _bounds(item.box, *self.source_size)
        if any(not c.text.strip() for c in captions):
            raise ValueError(f"{graphic.id} 缺少题注文字")
        # The translator numbers formulas independently in each source block.
        # Use temporary layout tokens while preserving the owning block and crop IDs.
        chunks: dict[str, InlineCrop] = {}
        layout_captions = []
        for part in captions:
            keys = [f"〔式{f.label}〕" for f in part.inline]
            if Counter(re.findall(r"〔式\d+〕", part.text)) != Counter(keys):
                raise ValueError(f"{part.id} 的行内公式需逐一对应")
            aliases = {}
            for key, formula in zip(keys, part.inline, strict=True):
                alias = f"〔式{len(chunks) + 1}〕"
                aliases[key] = alias
                chunks[alias] = formula
            layout = re.sub(r"〔式\d+〕", lambda match: aliases[match[0]], part.text)
            layout_captions.append(part.model_copy(update={"text": layout}))
        captions = layout_captions
        text = "　".join(c.text.strip() for c in captions)
        caption = captions[0].model_copy(update={"text": text})
        sw, sh = graphic.box[2] - graphic.box[0], graphic.box[3] - graphic.box[1]
        page_height = self.height - self.margin - self.bottom
        note_height = 0.0
        for note in notes:
            formulas = {f"〔式{f.label}〕": f for f in note.inline}
            rows = self.wrap_lines(note, 9, 14, self.usable - 10, formulas)
            note_height += sum(h for _, h in rows) + 5
        # An exceptionally long note can flow to the next page. Its opening
        # line still belongs with the table; ordinary notes fit in full.
        if note_height > page_height / 2:
            note_height = 14.0
        max_height = page_height - note_height
        # Shrinking a tall graphic can narrow the caption and add another row.
        # Rewrap at each actual width until both fit on one fresh page.
        while max_height > 0:
            scale = self.graphic_scale(graphic, max_height)
            width, height = sw * scale, sh * scale
            lines = self.wrap_lines(caption, 9.5, 15, width, chunks)
            needed = height + sum(h for _, h in lines) + 18 + note_height
            if needed <= page_height + 1e-7:
                break
            max_height = page_height - sum(h for _, h in lines) - 18 - note_height
        else:
            raise ValueError(f"{graphic.id} 的图表与题注超过整页可用空间")
        self.ensure_space(min(needed, page_height))
        if graphic.kind == "figure":
            self.graphic(graphic, scale=scale)
        self.draw_caption(
            captions, text, lines, chunks, width, center=graphic.kind == "table" or len(lines) == 1
        )
        if graphic.kind == "table":
            self.graphic(graphic, scale=scale)

    def graphic_scale(self, item: EditionItem, max_height: float) -> float:
        x0, y0, x1, y1 = item.box
        return min(
            self.usable / (x1 - x0), max_height / (y1 - y0), 1.2 if item.kind == "formula" else 1.85
        )

    def caption_ink(
        self, text: str, chunks: dict[str, InlineCrop], width: float
    ) -> tuple[float, float]:
        """Exclude side bearings (notably the empty right half of a Chinese full stop)."""
        pen = 0.0
        xmin, xmax = math.inf, -math.inf
        for token in re.findall(r"〔式\d+〕|.", text):
            formula = chunks.get(token)
            edges: tuple[float, float] | None
            if formula:
                advance = (formula.box[2] - formula.box[0]) * self.math_scale(formula, width)
                edges = (0.0, advance)
            else:
                font = _glyph_font(token, self.font)
                advance = pdfmetrics.stringWidth(token, font, 9.5)
                em = _ink_edges(pdfmetrics.getFont(font).face.filename, token)
                edges = (9.5 * em[0], 9.5 * em[1]) if em else None
            if edges is not None:
                xmin, xmax = min(xmin, pen + edges[0]), max(xmax, pen + edges[1])
            pen += advance
        return (xmin, xmax) if xmin <= xmax else (0.0, pen)

    def draw_caption(
        self,
        captions: list[EditionItem],
        text: str,
        lines: list[tuple[list[str], float]],
        chunks: dict[str, InlineCrop],
        width: float,
        *,
        center: bool,
    ) -> None:
        # A parsed label and its title may have separate source IDs. Set both on the
        # same baseline, retaining independent target rectangles for navigation.
        parts = []
        index = 0
        for caption in captions:
            end = index + len(caption.text.strip())
            parts.append((index, end, caption))
            index = end + 1  # full-width space joining two source blocks
        bounds: dict[str, list[Box]] = {c.id: [] for c in captions}
        cursor = 0
        for words, rh in lines:
            row = "".join(words)
            start = text.index(row, cursor)
            cursor = start + len(row)
            left = (self.width - width) / 2
            if center:
                lo, hi = self.caption_ink(row, chunks, width)
                left += (width - lo - hi) / 2
            pen = left
            consumed = start
            for first, last, caption in parts:
                a, b = max(first, start), min(last, cursor)
                if a >= b:
                    continue
                if a > consumed:
                    pen += pdfmetrics.stringWidth(text[consumed:a], self.font, 9.5)
                right = self.draw_line_runs(caption, text[a:b], pen, rh, 9.5, width, chunks,
                                            source_offset=a-first + len(caption.text)-len(caption.text.lstrip()))
                bounds[caption.id].append((pen, self.y - rh, right, self.y))
                pen, consumed = right, b
            self.y -= rh
        for caption in captions:
            boxes = bounds[caption.id]
            left = min(box[0] for box in boxes)
            bottom = min(box[1] for box in boxes)
            right = max(box[2] for box in boxes)
            top = max(box[3] for box in boxes)
            self.anchor(caption, caption.box, left, top, right - left, top - bottom)
            if caption.link and caption.link.startswith(("https://", "http://")):
                self.canvas.linkURL(caption.link, (left, bottom, right, top), thickness=0)
        self.y -= 9

    def graphic(self, item: EditionItem, *, scale: float | None = None) -> None:
        x0, y0, x1, y1 = item.box
        sw, sh = x1 - x0, y1 - y0
        if scale is None:
            scale = self.graphic_scale(item, self.height - self.margin - self.bottom - 35)
            self.ensure_space(sh * scale + 28)
        w, h = sw * scale, sh * scale
        left = (self.width - w) / 2
        self.picture(item.box, left, self.y, w, h, item.masks)
        for replacement in item.replacements:
            a, b, c, d = replacement.box
            if not (x0 <= a < c <= x1 and y0 <= b < d <= y1) or english_words(
                unprotected_text(replacement.text, replacement.source_identifiers)
            ):
                raise ValueError(f"{item.id} 的公式说明替换范围或中文无效")
            rx, ry, rw, rh = (
                left + (a - x0) * scale,
                self.y - (d - y0) * scale,
                (c - a) * scale,
                (d - b) * scale,
            )
            self.canvas.setFillColorRGB(1, 1, 1)
            self.canvas.rect(rx, ry, rw, rh, stroke=0, fill=1)
            size = min(rh * 0.9, rw / max(1, len(replacement.text)))
            self.canvas.setFillColorRGB(0, 0, 0)
            _draw_line(self.canvas, replacement.text, rx, ry + rh * 0.17, size, self.font)
        self.anchor(item, item.box, left, self.y, w, h)
        if item.display_parts:
            self.anchors[-1]["role"] = "display_formula"
            for original_id, box in item.display_parts.items():
                a, b, c, d = box
                self.anchor(
                    item,
                    box,
                    left + (a - x0) * scale,
                    self.y - (b - y0) * scale,
                    (c - a) * scale,
                    (d - b) * scale,
                )
                self.anchors[-1].update(
                    block_id=original_id, role="display_part", display_group=item.id
                )
        self.y -= h + 9

    def add_endnotes(self, notes: list[EditionItem]) -> None:
        if not notes:
            return
        rows = []
        for item in notes:
            if not item.text.strip() or item.inline or item.page >= len(self.source):
                raise ValueError(f"{item.id} 的出版说明或来源页无效")
            page = self.source[item.page]
            try:
                _bounds(item.box, *page.get_size())
            finally:
                page.close()
            rows.append(self.wrap_lines(item, 8, 10.5, self.usable, {}))
        heading_height = 21
        gap = 2
        required = (
            heading_height + sum(h for lines in rows for _, h in lines) + gap * (len(rows) - 1)
        )
        if (
            not self.pages
            or self.y - min(required, self.height - self.margin - self.bottom) < self.bottom
        ):
            self.new_page(notes[0].page)
        c = self.canvas
        c.setStrokeColor(HexColor("#b5bec4"))
        c.setLineWidth(0.5)
        c.line(self.margin, self.y - 4, self.margin + 64, self.y - 4)
        c.setFont(self.font, 9)
        c.setFillColor(HexColor("#536779"))
        c.drawString(self.margin, self.y - 16, "出版与授权信息")
        self.y -= heading_height
        for item, lines in zip(notes, rows, strict=True):
            self.draw_paragraph(item, lines, {}, 8, gap, self.margin, self.usable)

    def paragraph(self, item: EditionItem) -> None:
        size, leading, gap = {
            "title": (21.0, 32.0, 14.0),
            "heading": (16.0, 25.0, 9.0),
            "subheading": (13.0, 21.0, 7.0),
            "caption": (9.5, 15.0, 9.0),
            "reference": (9.5, 15.0, 5.0),
            "footnote": (9.0, 14.0, 5.0),
        }.get(item.kind, (11.0, 18.0, 8.0))
        level = {"title": 0, "heading": 1, "subheading": 2}.get(item.kind)
        if level is not None:
            self.ensure_space(leading + 50)
            self.canvas.bookmarkHorizontalAbsolute(item.id, self.y)
            self.outline_level = min(level, self.outline_level + 1)
            self.canvas.addOutlineEntry(item.text, item.id, level=self.outline_level, closed=False)
        indent = 10 if item.kind in {"caption", "footnote", "reference"} else 0
        left = self.margin + indent
        available = self.usable - indent
        chunks = {f"〔式{f.label}〕": f for f in item.inline}
        if item.kind in {"list", "reference"} and item.list_marker:
            marker = item.list_marker
            number = re.search(r"[0-9]+", marker)
            if not number:
                raise ValueError(f"{item.id} 的列表编号无效")
            # Use the source ordinal and let the translator choose conventional
            # punctuation. Keep all other numbers, including decimal values.
            prefix = rf"^(?:[\[［【]\s*{number[0]}\s*[\]］】]|[（(]?{number[0]}[)）.．、。](?![0-9]))\s*"
            body = re.sub(prefix, "", item.text, count=1).lstrip()
            indent = max(2 * size, pdfmetrics.stringWidth(marker, self.font, size) + size / 2)
            lines = self.wrap_lines(item.model_copy(update={"text": body}), size, leading,
                                    available - indent, chunks)
            if not lines:
                raise ValueError(f"{item.id} 缺少列表正文")
            total = sum(height for _, height in lines)
            if total <= self.height - self.margin - self.bottom:
                self.ensure_space(total)
            self.draw_paragraph(item, lines, chunks, size, gap, left, available,
                                marker=marker, hanging_indent=indent)
            return
        lines = self.wrap_lines(item, size, leading, available, chunks)
        self.draw_paragraph(item, lines, chunks, size, gap, left, available)

    def wrap_lines(
        self,
        item: EditionItem,
        size: float,
        leading: float,
        available: float,
        chunks: dict[str, InlineCrop],
    ) -> list[tuple[list[str], float]]:
        # Keep a source-spelled name selectable as one word across reflow. An
        # unusually long identifier can still wrap inside a narrow caption.
        names = sorted(set(item.source_identifiers), key=lambda name: (-len(name), name))
        atomic_names = [re.escape(name) for name in names
                        if name and pdfmetrics.stringWidth(name, self.font, size) <= available]
        name_pattern = (r"(?<![A-Za-z0-9])(?:" + "|".join(atomic_names) + r")(?![A-Za-z0-9])|"
                        if atomic_names else "")
        # Typeset reference fields may contain spaces immediately before a
        # separator. Keep that separator with the preceding field on reflow.
        ref_separator = r"[ \t]*[,;:，；：]|" if item.kind == "reference" else ""
        tokens = re.findall(
            name_pattern + ref_separator +
            r"〔(?:式|邮箱|网址)\d+〕|［\d+(?:[，、－–—-]\d+)*］|[+＋−-]?\d+(?:[.．]\d+)?(?:[–—－-]\d+)?[%％]?|.",
            item.text,
            re.S,
        )
        if Counter(k for k in tokens if k.startswith("〔式")) != Counter(chunks.keys()):
            raise ValueError(f"{item.id} 的行内公式需逐一对应")
        lines: list[tuple[list[str], float]] = []
        row: list[str] = []
        used, row_height = 0.0, leading
        forbidden_at_start = "，。！？；：、）】〉》」』〕］…"
        if item.kind == "reference":
            forbidden_at_start += ",;:"
        forbidden_at_end = "（【〈《「『〔［"
        for index, token in enumerate(tokens):
            if token == "\n":
                lines.append((row, row_height))
                row, used, row_height = [], 0.0, leading
                continue
            f = chunks.get(token)
            advance = (
                min(available, (f.box[2] - f.box[0]) * self.math_scale(f, available))
                if f
                else sum(
                    pdfmetrics.stringWidth(ch, _glyph_font(ch, self.font), size) for ch in token
                )
            )
            following = 0.0
            for next_token in tokens[index + 1 : index + 5]:
                if not next_token.strip() or next_token.lstrip() not in forbidden_at_start:
                    break
                following += pdfmetrics.stringWidth(next_token, self.font, size)
            if token in forbidden_at_end and index + 1 < len(tokens):
                after = tokens[index + 1]
                following = max(
                    size, sum(pdfmetrics.stringWidth(ch, self.font, size) for ch in after)
                )
            if row and (not token.strip() or token.lstrip() not in forbidden_at_start) and used + advance + following > available:
                lines.append((row, row_height))
                row, used, row_height = [], 0.0, leading
            if item.kind == "reference" and not row and token.isspace():
                continue
            row.append(token)
            used += advance
            if f:
                row_height = max(
                    row_height, (f.box[3] - f.box[1]) * self.math_scale(f, available) + 4
                )
        if row:
            lines.append((row, row_height))
        return lines

    def draw_paragraph(
        self,
        item: EditionItem,
        lines: list[tuple[list[str], float]],
        chunks: dict[str, InlineCrop],
        size: float,
        gap: float,
        left: float,
        available: float,
        *,
        marker: str | None = None,
        hanging_indent: float = 0,
    ) -> None:
        segment_top: float | None = None
        cursor = 0
        for words, rh in lines:
            if self.y - rh < self.bottom:
                if segment_top is not None:
                    self.anchor(item, item.box, left, segment_top, available, segment_top - self.y)
                self.new_page(item.page)
                segment_top = None
            if segment_top is None:
                segment_top = self.y
            if marker:
                self.draw_line_runs(item, marker, left, rh, size, available, {})
                marker = None
            row = "".join(words)
            offset = item.text.find(row, cursor) if item.address_links else -1
            self.draw_line_runs(item, row, left + hanging_indent, rh, size,
                                available - hanging_indent, chunks, source_offset=offset)
            if offset >= 0:
                cursor = offset + len(row)
            self.y -= rh
        if segment_top is not None:
            self.anchor(item, item.box, left, segment_top, available, segment_top - self.y)
            if item.link and item.link.startswith(("https://", "http://")):
                self.canvas.linkURL(
                    item.link,
                    (left, self.y, left + available, segment_top),
                    relative=0,
                    thickness=0,
                )
        self.y -= gap

    def draw_line_runs(
        self,
        item: EditionItem,
        text: str,
        x: float,
        rh: float,
        size: float,
        available: float,
        chunks: dict[str, InlineCrop],
        *,
        source_offset: int = -1,
    ) -> float:
        baseline = self.y - rh + max(3.0, (rh - size) / 2)
        color = "#17384e" if item.kind in {"title", "heading", "subheading"} else "#172128"
        self.canvas.setFillColor(HexColor("#536779" if item.kind == "publication_note" else color))
        runs = []
        cursor = 0
        if item.address_links and source_offset >= 0:
            addresses = sorted(item.address_links, key=len, reverse=True)
            for m in re.finditer("|".join(map(re.escape, addresses)), item.text):
                start = max(0, m.start() - source_offset)
                end = min(len(text), m.end() - source_offset)
                if start < end:
                    runs.append((text[cursor:start], None))
                    runs.append((text[start:end], item.address_links[m[0]]))
                    cursor = end
        runs.append((text[cursor:], None))
        for match, url in ((part, link) for run, link in runs for part in re.split(r"(〔式\d+〕)", run)):
            if not match:
                continue
            formula = chunks.get(match)
            if formula:
                scale = self.math_scale(formula, available)
                a, b, c, d = formula.box
                w, h = (c - a) * scale, (d - b) * scale
                top = self.y - (rh - h) / 2
                if formula.formula_id.startswith("footnote-ref-"):
                    top = min(self.y, baseline + size * .45 + h)
                self.picture(formula.box, x, top, w, h, formula.masks)
                if isinstance(formula, _BlockCrop):
                    self.anchor(
                        item.model_copy(update={"id": formula.block_id}), formula.box, x, top, w, h
                    )
                elif isinstance(formula, _JoinedCrop):
                    components = [(item, f.box, f.formula_id or str(f.label)) for f in formula.fragments]
                    components.append((formula.orphan, formula.orphan.box, None))
                    for owner, part, identifier in components:
                        px, py, right, bottom = part
                        self.anchor(owner, part, x+(px-a)*scale, top-(py-b)*scale,
                                    (right-px)*scale, (bottom-py)*scale, identifier)
                        self.anchors[-1]["source_image_bbox"] = _rect(formula.box)
                        self.anchors[-1]["translated_image_bbox"] = _rect(
                            (x,self.height-top,x+w,self.height-top+h)
                        )
                else:
                    self.anchor(
                        item, formula.box, x, top, w, h, formula.formula_id or str(formula.label)
                    )
                x += w
            else:
                _draw_line(self.canvas, match, x, baseline, size, self.font)
                advance = sum(
                    pdfmetrics.stringWidth(c, _glyph_font(c, self.font), size) for c in match
                )
                if url and url.lower().startswith(("https://", "http://", "mailto:")):
                    self.canvas.linkURL(
                        url, (x, baseline - 2, x + advance, baseline + size), thickness=0
                    )
                x += advance
        return x

    @staticmethod
    def math_scale(crop: InlineCrop, available: float) -> float:
        x0, y0, x1, y1 = crop.box
        if x1 <= x0 or y1 <= y0:
            raise ValueError("无效的行内公式范围")
        return min(1.15, available / (x1 - x0), 42 / (y1 - y0))

    def finish(self) -> tuple[bytes, dict[str, Any]]:
        self.canvas.save()
        return self.output.getvalue(), {
            "pages": self.pages,
            "anchors": self.anchors,
            "renderer_revision": EDITION_REVISION,
            "font_receipt": font_receipt().as_dict(),
        }

"""Page-preserving bilingual print with linked overflow pages (PDF points, top-left)."""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from typing import Any

import pdfplumber
import pypdfium2 as pdfium
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from paper_assistant.documents.layout_regions import page_math_regions
from paper_assistant.exports.fonts import font_receipt, register_primary_font
from paper_assistant.schemas.documents import BBox, InlineFormula, ParsedBlock, ParsedDocument

# 9: one pinned bundled CJK font on every platform (exports/fonts.py). Paid text
# is reused; only the layout is reproduced, so a revision bump re-renders without
# spending model requests.
RENDERER_REVISION = "9"


@lru_cache(maxsize=1)
def _symbols_font() -> str:
    # Matplotlib ships the freely distributable DejaVu font on Windows and Linux.
    path = files("matplotlib").joinpath("mpl-data/fonts/ttf/DejaVuSans.ttf")
    pdfmetrics.registerFont(TTFont("TranslationSymbols", str(path)))
    return "TranslationSymbols"


@lru_cache(maxsize=4096)
def _glyph_font(char: str, primary: str) -> str:
    for name in (primary, _symbols_font()):
        if ord(char) in pdfmetrics.getFont(name).face.charToGlyph:
            return name
    raise ValueError("译文字体缺少字符：" + char)


def _draw_line(canvas: Any, text: str, x: float, y: float, size: float, primary: str) -> None:
    buffer = ""
    current = primary
    for char in text:
        chosen = _glyph_font(char, primary)
        if chosen != current and buffer:
            canvas.setFont(current, size)
            canvas.drawString(x, y, buffer)
            x += pdfmetrics.stringWidth(buffer, current, size)
            buffer = ""
        current = chosen
        buffer += char
    if buffer:
        canvas.setFont(current, size)
        canvas.drawString(x, y, buffer)


def _lines(text: str, width: float, size: float, font: str) -> list[str]:
    lines: list[str] = []
    current = ""
    used = 0.0
    for char in text:
        advance = pdfmetrics.stringWidth(char, _glyph_font(char, font), size) if char != "\n" else 0
        if char == "\n" or (current and used + advance > width):
            lines.append(current)
            current = ""
            used = 0
        if char != "\n":
            current += char
            used += advance
    if current:
        lines.append(current)
    return lines


def _is_white_background(shape: dict[str, Any]) -> bool:
    color = shape.get("non_stroking_color")
    white = color == 1 or (isinstance(color, (list, tuple)) and len(color) == 3
                          and all(channel >= .99 for channel in color))
    return bool(shape.get("fill") and not shape.get("stroke") and white)


_FORMULA_REFERENCE = re.compile(r"〔式[1-9][0-9]*〕")


def _validate_formula_references(block: ParsedBlock, text: str) -> None:
    expected = [f"〔式{formula.label}〕" for formula in block.formulas]
    references = _FORMULA_REFERENCE.findall(text)
    if (len(set(expected)) != len(expected)
            or Counter(references) != Counter(expected)
            or "〔式" in _FORMULA_REFERENCE.sub("", text)):
        raise ValueError("公式引用缺失、重复、未知或格式无效，不能生成译文 PDF。")


@dataclass
class _FlowRun:
    width: float
    height: float
    text: str = ""
    formula: InlineFormula | None = None
    ascent: float = 0
    descent: float = 0


def _inline_rows(block: ParsedBlock, text: str, width: float, max_height: float,
                 font: str, size: float = 10) -> list[list[_FlowRun]]:
    """Wrap ordered text/crop runs; a crop is indivisible and never enlarged."""
    formulas = {f"〔式{formula.label}〕": formula for formula in block.formulas}
    rows: list[list[_FlowRun]] = []
    row: list[_FlowRun] = []
    used = 0.0
    for token in re.split(r"(〔式[1-9][0-9]*〕)", text):
        formula = formulas.get(token)
        if formula is not None:
            scale = min(1, width / formula.bbox.width, max_height / formula.bbox.height)
            run = _FlowRun(formula.bbox.width*scale, formula.bbox.height*scale, formula=formula)
            gap = 1 if row else 0
            if row and used + gap + run.width > width + .000001:
                rows.append(row)
                row, used = [], 0
                gap = 0
            row.append(run)
            used += gap + run.width
            continue
        for char in token:
            if char == "\n":
                rows.append(row)
                row, used = [], 0
                continue
            chosen = _glyph_font(char, font)
            advance = pdfmetrics.stringWidth(char, chosen, size)
            ascent, descent = pdfmetrics.getAscentDescent(chosen, size)
            gap = 1 if row and row[-1].formula is not None else 0
            if row and used + gap + advance > width + .000001:
                rows.append(row)
                row, used = [], 0
                gap = 0
            if row and row[-1].formula is None:
                run = row[-1]
                run.text += char
                run.width += advance
                run.ascent = max(run.ascent, ascent)
                run.descent = min(run.descent, descent)
                run.height = run.ascent-run.descent
            else:
                row.append(_FlowRun(advance, ascent-descent, text=char, ascent=ascent, descent=descent))
            used += gap + advance
    if row:
        rows.append(row)
    return rows


class LayoutUnsupported(ValueError):
    """The page geometry cannot be reproduced without misaligned crops.

    Raised instead of publishing a PDF whose formula/prose crops would sit in the
    wrong place. The caller keeps the translated text and reports the limitation.
    """


def layout_problems(parsed: ParsedDocument) -> list[str]:
    """Pages whose geometry the renderer cannot reproduce faithfully.

    * ``/Rotate``: pdfplumber reports glyph boxes unrotated while pdfium renders the
      page as displayed, so every crop lands at the wrong place.
    * ``/CropBox`` smaller than ``/MediaBox``: glyph boxes are media-box based while
      pdfium renders only the visible crop box, so crops shift by the crop origin.
    """
    problems: list[str] = []
    for page in parsed.pages:
        reasons: list[str] = []
        if int(page.rotation or 0) % 360 != 0:
            reasons.append(f"页面旋转 /Rotate {int(page.rotation)}")
        if getattr(page, "cropped", False):
            reasons.append("可见区域 CropBox 与 MediaBox 不一致")
        if reasons:
            problems.append(f"第{page.page_index + 1}页（{'、'.join(reasons)}）")
    return problems


@dataclass(frozen=True)
class _PageLabel:
    block_id: str
    value: str

    def draw(
        self, canvas: Any, row: dict[str, Any], font: str, x: float, baseline: float, height: float
    ) -> None:
        text = "原刊页码 " + self.value
        canvas.saveState()
        canvas.setFillColorRGB(0.25, 0.25, 0.25)
        _draw_line(canvas, text, x, baseline, 7, font)
        canvas.restoreState()
        row.update(
            source_page_label=self.value,
            source_page_label_block_id=self.block_id,
            source_page_label_bbox={
                "x0": x,
                "y0": height - baseline - 7,
                "x1": x + pdfmetrics.stringWidth(text, font, 7),
                "y1": height - baseline + 2,
            },
        )


def _pixel_box(
    box: BBox, image: Image.Image, width: float, height: float
) -> tuple[int, int, int, int]:
    return (
        math.floor(box.x0 * image.width / width),
        math.floor(box.y0 * image.height / height),
        math.ceil(box.x1 * image.width / width),
        math.ceil(box.y1 * image.height / height),
    )


def _prepare_publication_margins(
    image: Image.Image,
    width: float,
    height: float,
    regions: dict[str, dict[str, Any]],
    blocks: list[ParsedBlock],
    translated: dict[str, str],
) -> _PageLabel | None:
    """Remove only inventoried furniture from the bitmap embedded in the translated PDF."""
    label = None
    by_id = {b.block_id: b for b in blocks}
    for block_id, region in regions.items():
        reason = region["reason"]
        if region.get("source_only") and reason == "publication_notice":
            continue
        box = BBox.model_validate(region["bbox"])
        block = by_id.get(block_id)
        if (
            box.x1 > width
            or box.y1 > height
            or (
                block
                and (block.bbox != box or block.kind in {"caption", "figure", "table", "formula"})
            )
        ):
            raise LayoutUnsupported("页边声明或原刊页码的原文坐标无法核对：" + block_id)
        if reason == "publication_page":
            value = str(region["source_page_label"]).strip()
            if not value or (label and label.value != value):
                raise LayoutUnsupported("同页原刊页码无法核对：" + block_id)
            label = _PageLabel(block_id, value)
        elif reason == "publication_notice" and (block is None or not translated.get(block_id)):
            raise ValueError("首份出版声明缺少对应的译文：" + block_id)
        # Some two-column parsers leave intersecting block rectangles. Preserve any
        # neighbouring text/table pixels rather than deleting the whole strip.
        saved = []
        for other in blocks:
            if other.block_id != block_id and (
                other.bbox.x0 < box.x1
                and box.x0 < other.bbox.x1
                and other.bbox.y0 < box.y1
                and box.y0 < other.bbox.y1
            ):
                overlap = BBox(
                    x0=max(other.bbox.x0, box.x0),
                    y0=max(other.bbox.y0, box.y0),
                    x1=min(other.bbox.x1, box.x1),
                    y1=min(other.bbox.y1, box.y1),
                )
                pixels = _pixel_box(overlap, image, width, height)
                saved.append((pixels, image.crop(pixels)))
        image.paste("white", _pixel_box(box, image, width, height))
        for pixels, crop in saved:
            image.paste(crop, pixels)
            crop.close()
    return label


def _footer_position(
    label: _PageLabel,
    font: str,
    image: Image.Image,
    width: float,
    height: float,
    occupied: list[BBox],
) -> tuple[float, float, float]:
    """Prefer clear existing margins; adding a bottom strip keeps all source coordinates intact."""
    size = pdfmetrics.stringWidth("原刊页码 " + label.value, font, 7)
    if size + 2 > width:
        raise LayoutUnsupported("原刊页码超出译文页宽。")
    for baseline in (7.0, 17.0, 27.0):
        if baseline + 8 > height * 0.12:
            continue
        for x in ((width - size) / 2, 8.0, width - size - 8):
            if x < 1 or x + size + 1 > width:
                continue
            area = BBox(
                x0=x - 1, y0=height - baseline - 8, x1=x + size + 1, y1=height - baseline + 3
            )
            if any(
                b.x0 < area.x1 and b.x1 > area.x0 and b.y0 < area.y1 and b.y1 > area.y0
                for b in occupied
            ):
                continue
            with image.crop(_pixel_box(area, image, width, height)) as patch:
                if not any(patch.convert("L").histogram()[:245]):
                    return x, baseline, 0.0
    return (width - size) / 2, 7.0, 17.0


def render_translation(
    source: Path,
    parsed: ParsedDocument,
    translated: dict[str, str],
    *,
    publication_margins: Sequence[dict[str, Any]] = (),
) -> tuple[bytes, dict[str, Any]]:
    for block in parsed.blocks:
        if block.block_id in translated:
            _validate_formula_references(block, translated[block.block_id])
    # Misaligned crops are worse than no PDF: refuse and keep the saved text.
    problems = layout_problems(parsed)
    if problems:
        listed = "、".join(problems[:8])
        raise LayoutUnsupported(
            f"这些页面几何无法与显示坐标对齐（{listed}{'…' if len(problems) > 8 else ''}），"
            "已拒绝生成排版 PDF。")
    font = register_primary_font()
    for value in translated.values():
        if re.search(r"\(cid:\d+\)|\ufffd", value):
            raise ValueError("译文含公式识别乱码，须保留原式并复核后再发布。")
        for char in value:
            if not char.isspace():
                _glyph_font(char, font)
    output = BytesIO()
    canvas = Canvas(output, pageCompression=1, invariant=1)
    page_map: list[dict[str, Any]] = []
    anchors: list[dict[str, Any]] = []
    with pdfium.PdfDocument(source) as pdf, pdfplumber.open(source) as layout:
        for page in parsed.pages:
            src = page.page_index
            pdf_page = pdf[src]
            try:
                w, h = pdf_page.get_size()
                if min(w, h) < 80 or max(w, h) > 10000:
                    raise ValueError("页幅超出译文渲染范围")
                has_formulas = any(block.formulas for block in parsed.blocks_for_page(src))
                bitmap = pdf_page.render(scale=min(3, 4096 / max(w, h)) if has_formulas else min(1.7, 2048 / max(w, h)))
                try:
                    background = bitmap.to_pil().convert("RGB")
                finally:
                    bitmap.close()
            finally:
                pdf_page.close()
            blocks = parsed.blocks_for_page(src)
            margins = {
                r["block_id"]: r
                for r in publication_margins
                if r["page_index"] == src
                and r.get("reason")
                in {"publication_notice", "repeated_publication_notice", "publication_page"}
            }
            raw = layout.pages[src]
            unsafe_geometry = (
                page.rotation != 0
                or abs(page.width - w) > 1
                or abs(page.height - h) > 1
                or raw.cropbox != raw.mediabox
            )
            if margins and unsafe_geometry:
                background.close()
                raise LayoutUnsupported("页边信息的页面尺寸或裁切范围与源 PDF 不符。")
            label = (
                _prepare_publication_margins(background, w, h, margins, blocks, translated)
                if margins
                else None
            )
            source_height = h
            footer_x = footer_baseline = extension = 0.0
            if label:
                occupied = [
                    b.bbox
                    for b in blocks
                    if b.block_id not in margins
                    or margins[b.block_id]["reason"] == "publication_notice"
                ]
                footer_x, footer_baseline, extension = _footer_position(
                    label, font, background, w, h, occupied
                )
                h += extension
            canvas.setPageSize((w, h))
            canvas.drawImage(ImageReader(background), 0, extension, width=w, height=source_height)
            index = len(page_map)
            page_map.append({"source_page_index": src, "translated_page_index": index, "continuation": 0})
            graphic_boxes = [(g["x0"], g["top"], g["x1"], g["bottom"]) for g in
                             [*raw.images, *raw.curves, *(r for r in raw.rects if not _is_white_background(r)), *raw.lines]]
            # Never white-out original math glyphs inside a mixed prose block.
            graphic_boxes.extend((b.x0, b.y0, b.x1, b.y1) for b in page_math_regions(raw))
            graphic_boxes.extend((f.bbox.x0, f.bbox.y0, f.bbox.x1, f.bbox.y1)
                                 for b in blocks for f in b.formulas)
            if has_formulas and unsafe_geometry:
                background.close()
                raise ValueError("含行内公式的页面坐标与原 PDF 不一致，不能安全生成公式裁图。")
            for block in blocks:
                for formula in block.formulas:
                    if formula.bbox.x1 > w or formula.bbox.y1 > source_height:
                        background.close()
                        raise ValueError("行内公式裁图超出原 PDF 页面，不能截断发布。")
            overflow: list[tuple[Any, str]] = []
            for block in blocks:
                if block.block_id not in translated:
                    continue
                region = margins.get(block.block_id)
                if region and (region["reason"] != "publication_notice" or region.get("source_only")):
                    continue
                text = translated[block.block_id]
                box = block.bbox
                obstacles = graphic_boxes + [(b.bbox.x0, b.bbox.y0, b.bbox.x1, b.bbox.y1)
                                             for b in blocks if b.block_id != block.block_id]
                overlaps = any(x0 < box.x1 and x1 > box.x0 and top < box.y1 and bottom > box.y0
                               for x0, top, x1, bottom in obstacles)
                size = min(18, max(9, box.height * .75)) if block.kind == "heading" else 9
                leading = size * 1.2
                if region:
                    size = max(6.0, min(8.0, (box.height - 0.4) / 1.1))
                    leading = size * 1.05
                lines = _lines(text, box.width - 2, size, font)
                padding = 0.3 if region else 2.0
                if block.formulas or unsafe_geometry or overlaps or box.x1 > w or box.y1 > source_height or box.width < 14 or len(lines)*leading + padding > box.height:
                    marker = len(overflow) + 1
                    source_destination = f"source-{src}-{block.block_id}"
                    target_destination = f"translation-{src}-{block.block_id}"
                    canvas.bookmarkHorizontalAbsolute(source_destination, h-box.y0, left=box.x0)
                    canvas.linkAbsolute("查看对应译文", target_destination,
                                        (box.x0, h-box.y1, box.x1, h-box.y0), thickness=0)
                    for formula in block.formulas:
                        fbox = formula.bbox
                        formula_key = f"{src}-{block.block_id}-{formula.formula_id}"
                        canvas.bookmarkHorizontalAbsolute(f"source-formula-{formula_key}", h-fbox.y0, left=fbox.x0)
                        canvas.linkAbsolute("查看本段公式裁图", f"translation-formula-{formula_key}",
                                            (fbox.x0, h-fbox.y1, fbox.x1, h-fbox.y0), thickness=0)
                    # Place a small marker only where the source margin is clear.
                    margin_x = 32 if (box.x0+box.x1)/2 < w/2 else w-32
                    if (margin_x == 32 and box.x0 >= 54) or (margin_x != 32 and box.x1 <= w-40):
                        canvas.setFillColorRGB(.15, .3, .55)
                        canvas.setFont(font, 7)
                        canvas.drawString(margin_x, h-box.y0-7, f"[{marker}]")
                    overflow.append((block, text))
                    continue
                if not region:
                    canvas.setFillColorRGB(1, 1, 1)
                    canvas.rect(box.x0, h-box.y1, box.width, box.height, stroke=0, fill=1)
                canvas.setFillColorRGB(0, 0, 0)
                canvas.setFont(font, 9)
                for i, line in enumerate(lines):
                    _draw_line(canvas, line, box.x0+1, h-box.y0-size-i*leading, size, font)
                anchors.append({"block_id": block.block_id, "source_page_index": src, "translated_page_index": index,
                                    "source_bbox": box.model_dump(), "translated_bbox": box.model_dump()})
            if label:
                label.draw(canvas, page_map[index], font, footer_x, footer_baseline, h)
            canvas.showPage()
            if extension:
                h = source_height
                canvas.setPageSize((w, h))
            continuation = 0
            y = 0.0

            def new_continuation(
                source_index: int = src,
                page_height: float = h,
                page_width: float = w,
                page_label: _PageLabel | None = label,
            ) -> None:
                nonlocal continuation, index, y
                if continuation:
                    canvas.showPage()
                continuation += 1
                index = len(page_map)
                page_map.append(
                    {
                        "source_page_index": source_index,
                        "translated_page_index": index,
                        "continuation": continuation,
                    }
                )
                if page_label:
                    label_width = pdfmetrics.stringWidth("原刊页码 " + page_label.value, font, 7)
                    page_label.draw(
                        canvas,
                        page_map[index],
                        font,
                        (page_width - label_width) / 2,
                        7.0,
                        page_height,
                    )
                canvas.setFillColorRGB(0, 0, 0)
                canvas.setFont(font, 10)
                canvas.drawString(
                    24, page_height - 18, f"原文第 {source_index + 1} 页 · 译文续 {continuation}"
                )
                y = page_height - 35

            for marker, (block, text) in enumerate(overflow, 1):
                if block.formulas:
                    # Keep Chinese searchable while substituting each reference at
                    # its exact position with the original mathematical pixels.
                    rows = _inline_rows(block, text, w-48, h-66, font)
                    label_needed = True
                    for row in rows:
                        row_height = max((run.height for run in row), default=10)
                        if y < row_height + (31 if label_needed else 16):
                            new_continuation()
                        if label_needed:
                            canvas.bookmarkHorizontalAbsolute(f"translation-{src}-{block.block_id}", y)
                            canvas.setFillColorRGB(.15, .3, .55)
                            _draw_line(canvas, f"[{marker}] 原文第 {src+1} 页 · 点击返回原文", 24, y, 8, font)
                            canvas.linkAbsolute("返回原文公式与段落", f"source-{src}-{block.block_id}",
                                                (24, y-2, w-24, y+9), thickness=0)
                            canvas.setFillColorRGB(0, 0, 0)
                            y -= 15
                            label_needed = False
                        x = 24.0
                        for run_index, run in enumerate(row):
                            # A physical gap also keeps inclusive PDF text-crop
                            # extraction from claiming adjacent image pixels.
                            if run_index and (run.formula is not None or row[run_index-1].formula is not None):
                                x += 1
                            top = y-(row_height-run.height)/2
                            bottom = top-run.height
                            target_box = {"x0": x, "y0": h-top, "x1": x+run.width, "y1": h-bottom}
                            anchor: dict[str, Any] = {
                                "block_id": block.block_id, "source_page_index": src,
                                "translated_page_index": index, "translated_bbox": target_box,
                            }
                            if run.formula is None:
                                _draw_line(canvas, run.text, x, top-run.ascent, 10, font)
                                anchor["source_bbox"] = block.bbox.model_dump()
                            else:
                                formula = run.formula
                                fbox = formula.bbox
                                key = f"{src}-{block.block_id}-{formula.formula_id}"
                                canvas.bookmarkHorizontalAbsolute(f"translation-formula-{key}", top, left=x)
                                pixels = (math.floor(fbox.x0*background.width/w), math.floor(fbox.y0*background.height/h),
                                          math.ceil(fbox.x1*background.width/w), math.ceil(fbox.y1*background.height/h))
                                crop = background.crop(pixels)
                                try:
                                    canvas.drawImage(ImageReader(crop), x, bottom, width=run.width, height=run.height)
                                finally:
                                    crop.close()
                                canvas.linkAbsolute("返回原文公式", f"source-formula-{key}",
                                                    (x, bottom, x+run.width, top), thickness=0)
                                anchor.update(role="formula", formula_id=formula.formula_id,
                                              source_bbox=fbox.model_dump())
                            anchors.append(anchor)
                            x += run.width
                        y -= row_height+3
                    # The next block's navigation uses an 8pt baseline; keep
                    # its ascenders below this row's image and text rectangles.
                    y -= 6
                    continue
                lines = _lines(text, w-48, 10, font)
                offset = 0
                label_needed = True
                while offset < len(lines):
                    if y < (68 if label_needed else 42):
                        new_continuation()
                    if label_needed:
                        canvas.bookmarkHorizontalAbsolute(f"translation-{src}-{block.block_id}", y)
                        canvas.setFillColorRGB(.15, .3, .55)
                        _draw_line(canvas, f"[{marker}] 原文第 {src+1} 页 · 点击返回原文", 24, y, 8, font)
                        canvas.linkAbsolute("返回原文公式与段落", f"source-{src}-{block.block_id}",
                                            (24, y-2, w-24, y+9), thickness=0)
                        canvas.setFillColorRGB(0, 0, 0)
                        y -= 15
                        label_needed = False
                    top = y
                    end = min(len(lines), offset + max(1, int((y-16)//13)))
                    for line in lines[offset:end]:
                        _draw_line(canvas, line, 24, y, 10, font)
                        y -= 13
                    anchors.append({"block_id": block.block_id, "source_page_index": src, "translated_page_index": index,
                                        "source_bbox": block.bbox.model_dump(), "translated_bbox": {
                                            "x0": 24, "y0": h-top-10, "x1": w-24, "y1": h-y-8}})
                    y -= 6
                    offset = end
            background.close()
            if continuation:
                canvas.showPage()
    canvas.save()
    return output.getvalue(), {"pages": page_map, "anchors": anchors,
                               "renderer_revision": RENDERER_REVISION,
                               "font_receipt": font_receipt().as_dict()}

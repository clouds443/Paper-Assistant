"""Conservative source geometry for figures; coordinates use top-left PDF points."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pdfplumber

from paper_assistant.schemas.documents import BBox


def white_background(shape: dict[str, Any]) -> bool:
    color = shape.get("non_stroking_color")
    white = color == 1 or (isinstance(color, (list, tuple)) and len(color) == 3
                          and all(channel >= .99 for channel in color))
    return bool(shape.get("fill") and not shape.get("stroke") and white)


def page_graphical_regions(page: Any, *, column_gutter: float | None = None) -> list[BBox]:
    """Join adjacent vector parts, excluding background rectangles and isolated rules.

    Text remains separate, so the parser retains every character and citation
    coordinate. Only high-density graphical clusters qualify as protected areas.
    """
    objects = [*page.images, *page.curves,
               *(r for r in page.rects if not white_background(r)), *page.lines]
    clusters: list[tuple[list[float], int]] = []
    for obj in objects:
        box = [float(obj[k]) for k in ("x0", "top", "x1", "bottom")]
        if box[2] < box[0] or box[3] < box[1]:
            continue
        clusters.append((box, 3 if obj in page.images else 1))
    changed = True
    while changed:
        changed = False
        for a in range(len(clusters)):
            if changed:
                break
            for b in range(a + 1, len(clusters)):
                x, n = clusters[a]
                y, m = clusters[b]
                if column_gutter is not None and (x[2] < column_gutter < y[0]
                                                   or y[2] < column_gutter < x[0]):
                    continue
                if (x[0] <= y[2] + 12 and x[2] >= y[0] - 12
                        and x[1] <= y[3] + 12 and x[3] >= y[1] - 12):
                    clusters[a] = ([min(x[0], y[0]), min(x[1], y[1]),
                                    max(x[2], y[2]), max(x[3], y[3])], n + m)
                    clusters.pop(b)
                    changed = True
                    break
    return [BBox(x0=max(0, b[0]-10), y0=max(0, b[1]-12), x1=b[2]+10, y1=b[3]+9)
            for b, n in clusters if n >= 3 and b[2] - b[0] > 50 and b[3] - b[1] > 25]


def within_region(box: BBox, regions: list[BBox]) -> bool:
    """Require the whole region center and 80% area; nearby prose stays prose."""
    for region in regions:
        width = max(0., min(box.x1, region.x1) - max(box.x0, region.x0))
        height = max(0., min(box.y1, region.y1) - max(box.y0, region.y0))
        if width * height >= box.width * box.height * .8:
            return True
    return False


def graphical_regions(path: Path) -> dict[int, list[BBox]]:
    with pdfplumber.open(path) as pdf:
        return {index: page_graphical_regions(page) + page_table_regions(page) + page_math_regions(page)
                for index, page in enumerate(pdf.pages)}


def formula_fragment(text: str) -> bool:
    """Keep undecodable glyphs and stand-alone math, never guess their LaTeX."""
    return "(cid:" in text or (
        bool(re.search(r"[=\u2208\u223c\u2211\u222b\u2264\u2265]", text))
        and len(re.findall(r"[A-Za-z]{3,}", text)) < 2
    )


def page_table_regions(page: Any) -> list[BBox]:
    """Recognize open academic tables by aligned horizontal ruling.

    At least three equally wide rules with nearby baselines are required, so a
    fraction bar or single paragraph divider cannot become a table.
    """
    groups: dict[tuple[int, int], list[float]] = {}
    for line in page.lines:
        if abs(line["bottom"] - line["top"]) <= 1 and line["x1"] - line["x0"] >= 80:
            groups.setdefault((round(line["x0"]), round(line["x1"])), []).append(float(line["top"]))
    boxes: list[BBox] = []
    for (x0, x1), rows in groups.items():
        runs: list[list[float]] = []
        for row in sorted(set(rows)):
            if not runs or row - runs[-1][-1] > 65 or row - runs[-1][0] > 180:
                runs.append([])
            runs[-1].append(row)
        boxes.extend(BBox(x0=x0, y0=run[0]-1, x1=x1, y1=run[-1]+1)
                     for run in runs if len(run) >= 3 and run[-1]-run[0] >= 24)
    return boxes


def page_math_regions(page: Any) -> list[BBox]:
    """Keep mathematical font glyphs as the original rendered PDF, including scripts.

    Roman body fonts are deliberately excluded: ordinary prose in TeX documents
    often uses CMR. Math italic/symbol/extension fonts and Cambria Math are reliable
    protection signals even when their extracted glyph text is undecodable.
    """
    glyphs = [BBox(x0=max(0., c["x0"]-1), y0=max(0., c["top"]-1),
                 x1=c["x1"]+1, y1=c["bottom"]+1)
            for c in page.chars
            if c.get("upright", True) and c.get("text", "").strip()
            and re.search(r"CMMI|CMSY|CMEX|MSAM|MSBM|CambriaMath|STIX", c.get("fontname", ""), re.I)
            and c["x1"] > c["x0"] and c["bottom"] > c["top"]]

    # Consecutive glyph boxes form one formula token (including subscripts).
    # Keep distant inline expressions separate so intervening prose is not lost.
    merged: list[BBox] = []
    for glyph in sorted(glyphs, key=lambda b: (b.y0, b.x0)):
        connected = [b for b in merged if b.x0 <= glyph.x1+1 and b.x1 >= glyph.x0-1
                     and b.y0 <= glyph.y1+1 and b.y1 >= glyph.y0-1]
        for box in connected:
            merged.remove(box)
        merged.append(BBox(x0=min([glyph.x0]+[b.x0 for b in connected]),
                           y0=min([glyph.y0]+[b.y0 for b in connected]),
                           x1=max([glyph.x1]+[b.x1 for b in connected]),
                           y1=max([glyph.y1]+[b.y1 for b in connected])))
    return merged

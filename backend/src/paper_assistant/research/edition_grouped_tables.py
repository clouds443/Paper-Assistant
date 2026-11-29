"""Recover a captioned table whose repeated numeric sections share horizontal rules."""

from __future__ import annotations

import re
from collections import defaultdict
from itertools import pairwise
from typing import Any

from pdfplumber.utils import cluster_objects

from paper_assistant.schemas.documents import BBox, ParsedBlock


def _numeric_columns(row: list[dict[str, Any]]) -> list[tuple[float, float]]:
    """A number in running prose has a word space rather than a cell gutter."""
    return [
        (word["x0"], word["x1"])
        for previous, word in pairwise(sorted(row, key=lambda w: w["x0"]))
        if re.fullmatch(r"[+−-]?\d+(?:[.,]\d+)*(?:%|[*†‡])?", word["text"])
        and word["x0"] - previous["x1"] >= (word["bottom"] - word["top"]) * 0.5
    ]


def _aligns(columns: list[tuple[float, float]], reference: list[tuple[float, float]]) -> bool:
    # Cell values can be left- or right-aligned and have different digit counts.
    return (
        sum(any(abs(a - x) <= 3 or abs(b - y) <= 3 for x, y in reference) for a, b in columns) >= 2
    )


def grouped_table_crops(page: Any, captions: list[ParsedBlock]) -> list[tuple[ParsedBlock, BBox]]:
    if not captions:
        return []
    rules: dict[tuple[int, int], set[float]] = defaultdict(set)
    for edge in page.lines:
        if abs(edge["bottom"] - edge["top"]) <= 1 and edge["x1"] - edge["x0"] >= 80:
            rules[round(edge["x0"]), round(edge["x1"])].add(edge["top"])

    crops = []
    for (x0, x1), heights in rules.items():
        if len(heights) < 5:  # Two header/body pairs share their middle rule.
            continue
        titles = [
            b
            for b in captions
            if min(x1, b.bbox.x1) - max(x0, b.bbox.x0) >= 0.75 * min(x1 - x0, b.bbox.width)
        ]
        for title in titles:
            next_title = min(
                (b.bbox.y0 for b in titles if b.bbox.y0 > title.bbox.y1), default=page.height
            )
            ys = sorted(y for y in heights if title.bbox.y1 <= y < next_title)
            if len(ys) < 5 or ys[0] - title.bbox.y1 > 18:
                continue
            words = [
                w for w in page.extract_words(x_tolerance=1) if x0 <= (w["x0"] + w["x1"]) / 2 <= x1
            ]
            rows = cluster_objects(words, lambda w: (w["top"] + w["bottom"]) / 2, tolerance=3)
            # Assign rows by glyph center. A TeX glyph's font box can extend a
            # little above the rule even though its painted ink is beneath it.
            bands = [
                [row for row in rows if top < (row[0]["top"] + row[0]["bottom"]) / 2 < bottom]
                for top, bottom in pairwise(ys)
            ]
            header = None
            columns: list[tuple[float, float]] = []
            extent: list[dict[str, Any]] = []
            sections = 0
            for labels, body in zip(bands[::2], bands[1::2], strict=False):
                if not 1 <= len(labels) <= 3 or len(body) < 2:
                    break
                # Each section repeats its metric headings and has multiple rows
                # sharing numeric column edges with the first section.
                signature = tuple(
                    w["text"].casefold() for w in sorted(labels[-1], key=lambda w: w["x0"])
                )
                if header is not None and signature != header:
                    break
                data = [_numeric_columns(row) for row in body]
                if not columns:
                    columns = data[0]
                if not all(_aligns(row, columns) for row in data):
                    break
                header = signature
                sections += 1
                extent.extend(w for row in [*labels, *body] for w in row)
            if sections >= 2:
                crops.append(
                    (
                        title,
                        BBox(
                            x0=max(0, min(x0, min(w["x0"] for w in extent)) - 1),
                            y0=max(0, min(ys[0], min(w["top"] for w in extent)) - 1),
                            x1=min(page.width, max(x1, max(w["x1"] for w in extent)) + 1),
                            y1=min(
                                page.height,
                                max(ys[sections * 2], max(w["bottom"] for w in extent)) + 1,
                            ),
                        ),
                    )
                )
    return crops

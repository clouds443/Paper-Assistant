"""Identify publisher boilerplate in the source, before any model translation."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from typing import Any

from paper_assistant.schemas.documents import BBox

_LABEL = r"(?:[A-Za-z]?\d{1,7}|[ivxlcdmIVXLCDM]{1,9})"
_EXPLICIT_PAGE = re.compile(
    rf"(?:原刊页码|原刊第|原刊页|page|p\.)\s*[:：]?\s*({_LABEL})\s*(?:页)?[.。]?\Z", re.I
)
_NUMBER = re.compile(r"([a-zA-Z]?)(\d{1,7})\Z")
_LICENSE = re.compile(
    r"^(?:authorized (?:licen[cs]ed )?use (?:is )?(?:limited|restricted) to\b\s*:?\s*(?=[\w])|"
    r"licen[cs]ed under (?:the |an? )?(?:creative commons|cc[- ])\b|"
    r"(?:this (?:article|work|paper|publication) is |this is an open access article )"
    r"(?:licen[cs]ed under|distributed under|published under)\b|all rights reserved[.。]?$|"
    r"(?:©|copyright\b).+?all rights reserved\b|"
    r"授权使用(?:仅限|限于)\s*[:：]?\s*(?=[\w])|仅(?:授权|许可).{1,24}使用|"
    r"(?:本(?:文|作品|论文)(?:依据|采用|按照|按|在).{0,65}(?:许可协议|授权许可|开放许可)|"
    r"本作品授权|版权所有.{0,80}保留所有权利))",
    re.I,
)
_DOWNLOAD = re.compile(
    r"^(?:(?:this (?:article|paper) was )?downloaded (?:on|from|by|via)\s+(?=\S)|accessed (?:on|from)\s+(?=\S)|"
    r"(?:本(?:文|论文|文件))?(?:于.{0,95}从.{1,100}下载|下载自|从.{1,100}下载))",
    re.I,
)
_RESTRICTION = re.compile(r"^(?:restrictions apply|使用受授权条款限制|保留所有权利)[.。]?\Z", re.I)
_LOCAL = re.compile(r"^(?:table|fig(?:ure)?|source|note)\b|^(?:图|表|注[：:]|来源|[†‡*])", re.I)


def _key(text: str) -> str:
    value = " ".join(unicodedata.normalize("NFKC", text).split())
    # PDF line wrapping inserts spaces between Chinese characters and alongside
    # punctuation. Keep word boundaries, organisations, URLs, dates and rights.
    value = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", value)
    return re.sub(r"\s+([.,;:。])|(?<=[。；])\s+", r"\1", value)


def publication_margins(
    regions: list[dict[str, Any]],
    sizes: dict[int, tuple[float, float]],
    graphics: dict[int, list[BBox]] | None = None,
    *,
    visible_pages: set[int] | None = None,
) -> dict[str, dict[str, str]]:
    """Return only proven omissions, printed labels, and retained notices."""
    by_page: dict[int, list[dict[str, Any]]] = defaultdict(list)
    protected: dict[int, list[BBox]] = defaultdict(list)
    for row in regions:
        page = row["page_index"]
        by_page[page].append(row)
        if row["kind"] in {"figure", "table", "caption"}:
            protected[page].append(BBox.model_validate(row["bbox"]))
    for page, boxes in (graphics or {}).items():
        protected[page].extend(boxes)

    result: dict[str, dict[str, str]] = {}
    seen: dict[str, list[str]] = {}
    running_numbers: dict[tuple[str, int], list[tuple[int, str, str, float, float]]] = defaultdict(
        list
    )
    for page, rows in sorted(by_page.items()):
        width, height = sizes[page]
        groups: list[list[tuple[str, str, BBox]]] = []
        for row in sorted(rows, key=lambda r: (r["bbox"]["y0"], r["bbox"]["x0"])):
            block = row["block_id"]
            text = _key(row["source_text"])
            box = BBox.model_validate(row["bbox"])
            if (
                row["kind"] not in {"text", "footnote", "paragraph", "publication_page"}
                or row.get("formulas")
                or not text
                or _LOCAL.match(text)
            ):
                continue
            explicit = _EXPLICIT_PAGE.fullmatch(text)
            trusted_label = row["kind"] == "publication_page" or bool(
                explicit and row["kind"] == "footnote"
            )
            if not trusted_label and not (box.y1 <= height * 0.11 or box.y0 >= height * 0.89):
                continue
            number = _NUMBER.fullmatch(text)
            note_gap = 0 if explicit or number else 12
            if row["kind"] != "publication_page" and any(
                b.x0 < box.x1 and box.x0 < b.x1 and box.y0 < b.y1 + note_gap and box.y1 > b.y0
                for b in protected[page]
            ):
                continue
            if explicit or row["kind"] == "publication_page":
                label = explicit[1] if explicit else text
                result[block] = {
                    "action": "footer",
                    "reason": "publication_page",
                    "source_page_label": label,
                }
            elif number and box.width < width * 0.19 and box.height < 24:
                # A bare integer is also a possible result cell. Require a matching
                # running position and a consistent page-number sequence.
                # Left and right folios may mirror across facing pages.
                from_center = abs((box.x0 + box.x1) / (2 * width) - 0.5)
                series = (number[1], int(number[2]) - page)
                running_numbers[series].append((page, block, text, from_center, box.y0 / height))
            elif _LICENSE.match(text) or _DOWNLOAD.match(text) or _RESTRICTION.fullmatch(text):
                attach = False
                if groups:
                    prev = groups[-1][-1][2]
                    attach = (
                        not _LICENSE.match(text)
                        and -2 <= box.y0 - prev.y1 <= 9
                        and abs(box.x0 - prev.x0) < 22
                    )
                if not attach:
                    groups.append([])
                groups[-1].append((block, text, box))
        if visible_pages is not None and page not in visible_pages:
            continue
        for group in groups:
            key = _key(" ".join(entry[1] for entry in group))
            ids = [entry[0] for entry in group]
            if key not in seen:
                seen[key] = ids
                for block in ids:
                    result[block] = {"action": "translate", "reason": "publication_notice"}
            else:
                first = seen[key]
                for index, block in enumerate(ids):
                    result[block] = {
                        "action": "omit",
                        "reason": "repeated_publication_notice",
                        "retained_id": first[index] if len(first) == len(ids) else first[0],
                    }

    per_page: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for series_candidates in running_numbers.values():
        for page, block, label, x, y in series_candidates:
            if any(
                p != page and abs(left - x) < 0.04 and abs(top - y) < 0.025
                for p, _, _, left, top in series_candidates
            ):
                per_page[page].append((block, label))
    for page, labels in per_page.items():
        if len(labels) == 1 and not any(
            result.get(r["block_id"], {}).get("reason") == "publication_page" for r in by_page[page]
        ):
            block, label = labels[0]
            result[block] = {
                "action": "footer",
                "reason": "publication_page",
                "source_page_label": label,
            }
    if visible_pages is not None:
        visible_ids = {r["block_id"] for p in visible_pages for r in by_page[p]}
        result = {b: d for b, d in result.items() if b in visible_ids}
    return result

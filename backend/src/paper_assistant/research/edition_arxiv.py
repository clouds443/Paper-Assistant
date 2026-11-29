"""Recover rotated, dated arXiv imprints from their PDF glyph baselines."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from typing import Any

from pdfplumber.utils import extract_words

from paper_assistant.documents.layout_regions import within_region
from paper_assistant.schemas.documents import BBox, ParsedBlock

_CATEGORY = r"[a-z]+(?:-[a-z]+)*(?:\.[a-zA-Z]+(?:-[a-zA-Z]+)*)?"
_YEAR_MONTH = r"[0-9]{2}(?:0[1-9]|1[0-2])"
_STAMP = re.compile(
    rf"arXiv:\s*(?P<id>(?P<archive>{_CATEGORY})/{_YEAR_MONTH}[0-9]{{3}}|{_YEAR_MONTH}\.[0-9]{{4,5}})"
    rf"(?:v(?P<version>[1-9][0-9]*))?\s+(?:\[(?P<category>{_CATEGORY})\]\s+)?"
    r"(?P<day>[0-9]{1,2})\s+(?P<month>[A-Za-z]{3})\s+(?P<year>[0-9]{4})"
)
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
# Selected Chinese names from the arXiv taxonomy. Other codes retain their
# exact category link, including archives and subcategories with hyphens.
_SUBJECTS = {
    "cs.AI": "计算机科学·人工智能",
    "cs.CL": "计算机科学·计算与语言",
    "cs.CV": "计算机科学·计算机视觉与模式识别",
    "cs.LG": "计算机科学·机器学习",
    "cs.RO": "计算机科学·机器人学",
    "hep-th": "高能物理理论",
    "math.NT": "数学·数论",
    "stat.ML": "统计学·机器学习",
}


def arxiv_note(text: str) -> dict[str, Any] | None:
    match = _STAMP.fullmatch(text)
    if not match:
        return None
    try:
        month = _MONTHS.index(match["month"]) + 1
        printed = date(int(match["year"]), month, int(match["day"]))
    except ValueError:
        return None
    identifier = match["id"]
    category = match["category"] or match["archive"]
    if not category:
        return None
    printed_number = identifier.split("/")[-1]
    version = match["version"]
    edition = f"（第{version}版）" if version else ""
    reference = identifier + (f"v{version}" if version else "")
    subject = _SUBJECTS.get(category, "见分类页")
    return {
        "publication_text": (
            f"预印本编号 {printed_number}{edition}〔网址1〕，学科分类：{subject}〔网址2〕，"
            f"{printed.year}年{printed.month}月{printed.day}日。"
        ),
        "address_links": {
            "〔网址1〕": f"https://arxiv.org/abs/{reference}",
            "〔网址2〕": f"https://arxiv.org/list/{category}/recent",
        },
    }


def rotated_arxiv_imprints(page: Any, graphics: list[BBox]) -> list[tuple[str, BBox]]:
    baselines: dict[tuple[float, str], list[dict[str, Any]]] = defaultdict(list)
    for char in page.chars:
        if char["upright"] or not (
            char["x1"] < page.width * 0.08 or char["x0"] > page.width * 0.92
        ):
            continue
        a, b, _, _, x, _ = char["matrix"]
        if b and abs(a) <= 0.01 * abs(b):
            baselines[(round(x, 1), "btt" if b > 0 else "ttb")].append(char)
    stamps = []
    for (_, direction), chars in baselines.items():
        words = extract_words(chars, line_dir_rotated="ltr", char_dir_rotated=direction)
        text = " ".join(w["text"] for w in words)
        if not arxiv_note(text):
            continue
        box = BBox(
            x0=min(w["x0"] for w in words),
            x1=max(w["x1"] for w in words),
            y0=min(w["top"] for w in words),
            y1=max(w["bottom"] for w in words),
        )
        if not within_region(box, graphics):
            stamps.append((text, box))
    return stamps


def restore_arxiv_blocks(
    blocks: list[ParsedBlock], stamps: list[tuple[str, BBox]]
) -> list[ParsedBlock]:
    for text, box in stamps:
        parts = sorted(
            (
                b
                for b in blocks
                if b.kind == "text" and not b.formulas and within_region(b.bbox, [box])
            ),
            key=lambda b: b.bbox.y0,
        )
        # Require that the replacement accounts for every source character.
        # The parser can insert spaces inside words when almost all text is rotated.
        printed = "".join(text.split())
        extracted = "".join("".join(b.text.split()) for b in parts)
        if extracted not in (printed, printed[::-1]):
            continue
        first = parts[0]
        note = first.model_copy(
            update={
                "block_id": first.block_id.removesuffix("-arxiv") + "-arxiv",
                "bbox": box,
                "text": text,
                "raw_text": text,
                "raw_to_normalized": None,
            }
        )
        ids = {b.block_id for b in parts}
        blocks = [note if b is first else b for b in blocks if b is first or b.block_id not in ids]
    return blocks

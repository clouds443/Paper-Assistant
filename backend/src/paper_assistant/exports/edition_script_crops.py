"""Compose native PDF math when its subscripts were extracted as a second block."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pdfplumber

from paper_assistant.exports.chinese_edition import Box, EditionItem, _JoinedCrop

_MARKER = re.compile(r"〔式(\d+)〕")


def _box(c: dict[str, Any]) -> Box:
    return c["x0"], c["top"], c["x1"], c["bottom"]


def _union(boxes: list[Box]) -> Box:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _inside(inner: Box, outer: Box) -> bool:
    return (
        outer[0] - 0.15 <= inner[0]
        and outer[1] - 0.15 <= inner[1]
        and outer[2] + 0.15 >= inner[2]
        and outer[3] + 0.15 >= inner[3]
    )


def _rejoin(
    host: EditionItem, orphan: EditionItem, chars: list[dict[str, Any]]
) -> EditionItem | None:
    scripts = [c for c in chars if _inside(_box(c), orphan.box)]
    if not scripts or any(not re.fullmatch(r"[a-zA-Z0-9α-ω]", c["text"]) for c in scripts):
        return None
    if any(
        abs(a - b) > 0.5
        for a, b in zip(_union([_box(c) for c in scripts]), orphan.box, strict=True)
    ):
        return None
    bases = []
    for c in scripts:
        adjacent = [
            b
            for b in chars
            if abs(b["x1"] - c["x0"]) <= 0.7
            and b["top"] < c["top"] < b["bottom"] < c["bottom"]
            and 0.45 < c["size"] / b["size"] < 0.87
            and re.fullmatch(r"[a-zA-Zα-ω]", b["text"])
        ]
        if len(adjacent) != 1:
            return None
        bases.append(adjacent[0])
    if len(scripts) == 1:
        # The adjacent source variable must have a single counterpart in the
        # unprotected suffix in both languages. Do not guess among repeated names.
        base = bases[0]
        suffix_y = max((f.box[3] for f in host.inline), default=host.box[1])
        source_matches = [
            c
            for c in chars
            if c["text"] == base["text"]
            and c["fontname"] == base["fontname"]
            and c["top"] >= suffix_y
            and _inside(_box(c), host.box)
        ]
        if source_matches != [base]:
            return None
        start = max((m.end() for m in _MARKER.finditer(host.text)), default=0)
        plain = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(base["text"]) + r"(?![A-Za-z0-9_])")
        matches = list(plain.finditer(host.text, start))
        if len(matches) != 1:
            return None
        label = max((f.label for f in host.inline), default=0) + 1
        joined = _JoinedCrop(label=label, box=_union([_box(base), orphan.box]), orphan=orphan)
        m = matches[0]
        return host.model_copy(
            update={
                "text": host.text[: m.start()] + f"〔式{label}〕" + host.text[m.end() :],
                "inline": [*host.inline, joined],
            }
        )
    # A separate row of scripts sometimes belongs to a whole displayed equation
    # at the end of a paragraph. Only replace a matching, math-only translated tail.
    fragments = sorted(
        (f for f in host.inline if f.box[1] < orphan.box[3] and f.box[3] > orphan.box[1]),
        key=lambda f: f.box[0],
    )
    if len(fragments) < 2 or any(f.masks for f in fragments):
        return None
    full = _union([orphan.box, *[f.box for f in fragments]])
    if not all(_inside(_box(c), full) for c in bases):
        return None
    for c in chars:
        mid = (c["top"] + c["bottom"]) / 2
        if (
            host.box[0] <= c["x0"] < host.box[2]
            and full[1] <= mid <= full[3]
            and not _inside(_box(c), full)
        ):
            return None
    markers = list(_MARKER.finditer(host.text))
    tail = markers[-len(fragments) :]
    if [m[1] for m in tail] != [str(f.label) for f in fragments]:
        return None
    residue = _MARKER.sub("", host.text[tail[0].start() :])
    if not re.fullmatch(r"[\sA-Za-zα-ω0-9,，.。;；:：+\-−=|()[\]{}]*", residue) or re.search(
        r"[A-Za-z]{2,}", residue
    ):
        return None
    label = fragments[0].label
    joined = _JoinedCrop(label=label, box=full, orphan=orphan, fragments=fragments)
    return host.model_copy(
        update={
            "text": host.text[: tail[0].start()].rstrip() + f"\n〔式{label}〕",
            "inline": [*[f for f in host.inline if f not in fragments], joined],
        }
    )


def join_script_crops(source: Path, items: list[EditionItem]) -> list[EditionItem]:
    result: list[EditionItem] = []
    pages: dict[int, list[dict[str, Any]]] = {}
    with pdfplumber.open(source) as pdf:
        for item in items:
            if (
                result
                and item.kind == "formula"
                and not (item.text or item.masks or item.replacements or item.display_parts)
                and result[-1].kind == "paragraph"
                and item.page == result[-1].page
                and 0 < item.box[3] - item.box[1] <= 14
                and result[-1].box[0] <= item.box[0] < item.box[2] <= result[-1].box[2]
                and result[-1].box[1] <= item.box[1]
                and item.box[3] <= result[-1].box[3] + 3
            ):
                if item.page not in pages:
                    pages[item.page] = [
                        c for c in pdf.pages[item.page].chars if c["upright"] and c["text"].strip()
                    ]
                if combined := _rejoin(result[-1], item, pages[item.page]):
                    result[-1] = combined
                    continue
            result.append(item)
    return result

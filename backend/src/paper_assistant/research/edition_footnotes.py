"""Restore the row order of small numbered footnotes using their local type size."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterable
from statistics import median
from typing import Any

from paper_assistant.documents.parser import (
    _block_formulas,
    _BlockDraft,
    _page_lines,
    normalize_text,
)
from paper_assistant.research.edition_source_text import _insert
from paper_assistant.schemas.documents import BBox, InlineFormula, ParsedBlock


def position_note_reference(
    block: ParsedBlock, translated: str, glossary: Iterable[tuple[str, str]]
) -> str:
    """Move a preposed note across its immediately adjacent, attested Chinese headword."""
    for note in block.formulas:
        if not note.formula_id.startswith("footnote-ref-"):
            continue
        word = re.search(r"\b([A-Za-z]{3,})\s*$", block.text[: note.start_char])
        marker = f"〔式{note.label}〕"
        if not word or translated.count(marker) != 1:
            continue
        key = word[1].casefold()
        targets = {
            target
            for source, target in glossary
            if key in {source.casefold(), source.casefold() + "s"}
            and re.fullmatch(r"[\u4e00-\u9fff]+", target)
        }
        if len(targets) != 1:
            continue
        target = targets.pop()
        match = re.search(r"[ \t]*" + re.escape(marker) + r"[ \t]*" + re.escape(target), translated)
        if match and not translated[: match.start()].rstrip().endswith(target):
            translated = translated[: match.start()] + target + marker + translated[match.end() :]
    return translated


def numbered_footnotes(page: Any, blocks: list[ParsedBlock]) -> tuple[list[ParsedBlock], set[str]]:
    marker = re.compile(r"^(\d{1,2})\s+[^\W\d_]")
    candidates = [
        b
        for b in blocks
        if b.kind in {"heading", "text"} and b.bbox.y0 > page.height * 0.65 and marker.match(b.text)
    ]
    if not candidates:
        return blocks, set()
    sizes = [c["size"] for c in page.chars if c["text"].strip()]
    if not sizes:
        return blocks, set()
    body = median(sizes)
    notes = {}
    consumed = set()
    for first in candidates:
        bounds = first.bbox
        chars = sorted(
            (
                c
                for c in page.chars
                if c["text"].strip()
                and bounds.x0 - 0.1 <= c["x0"]
                and c["x1"] <= bounds.x1 + 0.1
                and bounds.y0 - 0.1 <= c["top"]
                and c["bottom"] <= bounds.y1 + 0.1
            ),
            key=lambda c: (c["x0"], c["top"]),
        )
        if not chars:
            continue
        note_size = median(c["size"] for c in chars)
        if not (
            chars[0]["text"].isdigit()
            and chars[0]["size"] <= note_size * 0.85
            and note_size < body * 0.92
        ):
            continue
        parts = [first]
        for other in sorted(blocks, key=lambda b: b.bbox.y0):
            prev, box = parts[-1].bbox, other.bbox
            if (
                other is first
                or other in candidates
                or other.kind != "text"
                or not -0.5 <= box.y0 - prev.y1 <= note_size * 0.6
                or abs(box.x0 - bounds.x0) > 16
                or box.x1 > bounds.x1 + 12
            ):
                continue
            parts.append(other)
        region = BBox(
            x0=min(b.bbox.x0 for b in parts),
            y0=bounds.y0,
            x1=max(b.bbox.x1 for b in parts),
            y1=parts[-1].bbox.y1,
        )
        left, top, right, bottom = page.bbox
        local = (
            max(left, region.x0 - 0.1),
            max(top, region.y0 - 0.1),
            min(right, region.x1 + 0.1),
            min(bottom, region.y1 + 0.1),
        )
        if local[0] >= local[2] or local[1] >= local[3]:
            continue
        lines = _page_lines(page.crop(local))
        if not lines or any(abs(line.size - note_size) > 1 for line in lines):
            continue
        draft = _BlockDraft(kind="text", lines=lines)
        raw = draft.raw_text().strip()
        text, mapping = normalize_text(raw)

        # Only rearrange text whose non-whitespace source glyphs reconcile.
        def letters(s: str) -> Counter:
            return Counter(c for c in s if c.isalnum())

        if letters(text) != letters(" ".join(b.text for b in parts)) or not marker.match(text):
            continue
        notes[first.block_id] = first.model_copy(
            update={
                "kind": "text",
                "heading_level": None,
                "text": text,
                "raw_text": raw,
                "raw_to_normalized": mapping,
                "bbox": region,
                "formulas": _block_formulas(draft, text, mapping, first.block_id),
            }
        )
        consumed.update(b.block_id for b in parts[1:])
    if not notes:
        return blocks, set()
    return [notes.get(b.block_id, b) for b in blocks if b.block_id not in consumed], set(notes)


def protect_note_references(
    page: Any, blocks: list[ParsedBlock], note_ids: set[str]
) -> list[ParsedBlock]:
    if not note_ids:
        return blocks
    notes = [b for b in blocks if b.block_id in note_ids]
    numbers = {b.text.split()[0] for b in notes}
    words = page.extract_words(extra_attrs=["size", "fontname"], x_tolerance=1)
    hosts = [
        b
        for b in blocks
        if b.kind in {"text", "list", "caption"}
        and b.block_id not in note_ids
        and len(b.text.split()) >= 2
    ]
    fixed = {}
    removed = set()

    def inside(w, block):
        return (
            block.bbox.x0 - 0.1 <= w["x0"]
            and w["x1"] <= block.bbox.x1 + 0.1
            and block.bbox.y0 - 0.1 <= (w["top"] + w["bottom"]) / 2 <= block.bbox.y1 + 0.1
        )

    for digit in words:
        number = digit["text"]
        if number not in numbers or not digit.get("upright", True):
            continue
        bases = [
            w
            for w in words
            if re.fullmatch(r"[A-Za-z]{3,}", w["text"])
            and -0.35 <= digit["x0"] - w["x1"] <= 1.5
            and 0.45 * w["size"] <= digit["size"] <= 0.85 * w["size"]
            and w["size"] * 0.22 <= w["bottom"] - digit["bottom"] <= w["size"] * 0.9
        ]
        if len(bases) != 1:
            continue
        base = bases[0]
        matches = [
            b
            for b in hosts
            if inside(base, b)
            and any(
                note.text.startswith(number + " ") and note.bbox.y0 > b.bbox.y0 for note in notes
            )
        ]
        if len(matches) != 1:
            continue
        host = fixed.get(matches[0].block_id, matches[0])
        word = base["text"]
        pattern = re.compile(r"(?<!\w)" + re.escape(word) + r"(?![A-Za-z])")
        physical = sorted(
            (w for w in words if pattern.search(w["text"]) and inside(w, host)),
            key=lambda w: (round(w["top"]), w["x0"]),
        )
        spans = list(pattern.finditer(host.text))
        if len(spans) != len(physical):
            continue
        pos = spans[physical.index(base)].end()
        if any(f.start_char < pos <= f.end_char for f in host.formulas):
            continue
        loose = [b for b in blocks if b.text == number and inside(digit, b)]
        tail = re.match(r"\s*(" + number + r")(?!\w)", host.text[pos:])
        if tail:
            a, z = pos + tail.start(1), pos + tail.end(1)
            if any(f.start_char < z and f.end_char > a for f in host.formulas):
                continue
        elif len(loose) == 1:
            host = _insert(host, [(pos, digit)])
            a, z = pos, pos + len(number)
        else:
            continue
        box = BBox(x0=digit["x0"], y0=digit["top"], x1=digit["x1"], y1=digit["bottom"])
        key = f"{host.block_id}:{box.x0:.3f}:{box.y0:.3f}:{number}"
        marker = InlineFormula(
            formula_id="footnote-ref-" + hashlib.sha256(key.encode()).hexdigest()[:20],
            label=max((f.label for f in host.formulas), default=0) + 1,
            start_char=a,
            end_char=z,
            source_text=number,
            bbox=box,
        )
        fixed[host.block_id] = host.model_copy(
            update={"formulas": sorted([*host.formulas, marker], key=lambda f: f.start_char)}
        )
        removed.update(b.block_id for b in loose)
    return (
        [fixed.get(b.block_id, b) for b in blocks if b.block_id not in removed] if fixed else blocks
    )

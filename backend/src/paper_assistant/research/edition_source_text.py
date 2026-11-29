"""Restore the boundary between prose and mathematics using original PDF glyphs."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from itertools import pairwise
from statistics import median
from typing import Any

from paper_assistant.schemas.documents import BBox, InlineFormula, ParsedBlock

_SUFFIX_ROW = re.compile(r"(?:st|nd|rd|th)(?:\s+(?:st|nd|rd|th))*")
_EXPONENT = re.compile(r"[−+-]\s*[0-9]{1,3}")
_NUMBER_AND_PROSE_STOP = re.compile(r"[+\-−]?\d+(?:\s*\.\s*\d+)?\s*%?\s*\)[,.;:]?")
_LIST_OPENING = re.compile(r"\s+\(\s*\d+(?:st|nd|rd|th)?$")
_UNIT_RATIO = re.compile(r"(?:rad|m|km|cm|mm)/s\b")


def _union(*boxes: BBox) -> BBox:
    return BBox(
        x0=min(b.x0 for b in boxes),
        y0=min(b.y0 for b in boxes),
        x1=max(b.x1 for b in boxes),
        y1=max(b.y1 for b in boxes),
    )


def join_title_lines(page: Any, blocks: list[ParsedBlock]) -> list[ParsedBlock]:
    """Treat adjacent lines of a large centered title as a single translation unit."""
    glyphs = [c for c in page.chars if c.get("upright") and str(c["text"]).strip()]
    if not glyphs:
        return blocks
    body_size = median(c["size"] for c in glyphs)
    lines: list[ParsedBlock] = []
    first_style = None
    for block in sorted(blocks, key=lambda b: b.bbox.y0):
        b = block.bbox
        if b.y0 > page.height * .27:
            break
        if block.text.isdigit() or abs((b.x0 + b.x1) / 2 - page.width / 2) > page.width * .055:
            continue
        styles = Counter((c["fontname"], round(c["size"], 1)) for c in glyphs
                         if b.x0-.2 <= c["x0"] < b.x1 and b.y0-.2 <= c["top"] < b.y1-.5)
        if not styles:
            continue
        style = styles.most_common(1)[0][0]
        if block.kind not in {"text", "heading"} or style[1] < 1.5 * body_size:
            if lines:
                break
            continue
        if lines and (style != first_style or not -1 <= b.y0-lines[-1].bbox.y1 <= .65*style[1]):
            break
        lines.append(block)
        first_style = style
    if len(lines) < 2:
        return blocks
    consumed = {line.block_id for line in lines}
    formulas = []
    text = ""
    boxes = [line.bbox for line in lines]
    for line in lines:
        edits = []
        for formula in line.formulas:
            f = formula.bbox
            suffixes = [b for b in blocks if b.block_id not in consumed and not b.formulas
                        and b.text.isdigit() and abs(b.bbox.x0-f.x1) <= 1.5
                        and f.y0+.25*f.height < b.bbox.y0 < f.y1
                        and b.bbox.y1 > f.y1 and b.bbox.height < f.height*.85]
            if len(suffixes) == 1:
                sub = suffixes[0]
                consumed.add(sub.block_id)
                boxes.append(sub.bbox)
                edits.append((formula.end_char, {"text": sub.text, "x0": sub.bbox.x0, "x1": sub.bbox.x1,
                                                 "top": sub.bbox.y0, "bottom": sub.bbox.y1}))
        line = _insert(line, edits) if edits else line
        if text:
            text += " "
        for formula in line.formulas:
            formulas.append(formula.model_copy(update={"start_char": len(text)+formula.start_char,
                            "end_char": len(text)+formula.end_char, "label": len(formulas)+1}))
        text += line.text
    head = lines[0].model_copy(update={"text": text, "raw_text": text, "raw_to_normalized": None,
            "kind": "heading", "heading_level": 1, "bbox": _union(*boxes), "formulas": formulas})
    return [head if b.block_id == head.block_id else b for b in blocks
            if b.block_id not in consumed or b.block_id == head.block_id]


def _include_function(block: ParsedBlock, words: list[dict]) -> ParsedBlock:
    formulas = list(block.formulas)
    last = formulas[-1]
    if "=" not in last.source_text or not re.search(r"\(\s*\d+[a-z]?\s*\)\s*$", last.source_text):
        return block
    name = re.search(
        r"(?:^|[:.;!?])\s*([A-Za-z][A-Za-z0-9]{1,14})\s*$", block.text[: last.start_char]
    )
    if not name:
        return block
    box = last.bbox
    pieces = [
        w
        for w in words
        if w["text"] == name[1]
        and abs(w["x1"] - box.x0) < 2
        and box.y0 <= (w["top"] + w["bottom"]) / 2 <= box.y1
    ]
    if len(pieces) != 1:
        return block
    w = pieces[0]
    full = _union(box, BBox(x0=w["x0"], y0=w["top"], x1=w["x1"], y1=w["bottom"]))
    formulas[-1] = last.model_copy(
        update={
            "start_char": name.start(1),
            "bbox": full,
            "source_text": block.text[name.start(1) : last.end_char],
        }
    )
    return block.model_copy(update={"formulas": formulas})


def _attach_lower_limit(
    host: ParsedBlock,
    limit: ParsedBlock,
    upper: InlineFormula,
    summand: InlineFormula,
    words: list[dict],
) -> ParsedBlock:
    full = _union(upper.bbox, limit.bbox, summand.bbox)
    expression = upper.source_text + " " + limit.text + host.text[upper.end_char : summand.end_char]
    tail = host.text[summand.end_char :]
    # A tall opening bracket can be sorted to the end of the paragraph. Move
    # it back only when the actual glyph is inside the sum and accounts for
    # the unmatched closing bracket in precisely this expression.
    if (
        tail.endswith(" [")
        and expression.count("]") == expression.count("[") + 1
        and any(w["text"] == "[" and _inside(w, upper.bbox) for w in words)
    ):
        expression = re.sub(r"^(\S+)\s+", r"\1 [ ", expression, count=1)
        tail = tail[:-2]
    text = host.text[: upper.start_char] + expression + tail
    delta = len(expression) - (summand.end_char - upper.start_char)
    formulas = []
    for f in host.formulas:
        if f == upper:
            f = f.model_copy(
                update={
                    "end_char": f.start_char + len(expression),
                    "source_text": expression,
                    "bbox": full,
                }
            )
        elif f == summand:
            continue
        elif f.start_char >= summand.end_char:
            f = f.model_copy(
                update={"start_char": f.start_char + delta, "end_char": f.end_char + delta}
            )
        formulas.append(f)
    return host.model_copy(
        update={"text": text, "raw_text": text, "raw_to_normalized": None, "formulas": formulas}
    )


def complete_math_crops(page: Any, blocks: list[ParsedBlock]) -> list[ParsedBlock]:
    hosts = [b for b in blocks if b.kind in {"text", "list", "caption"} and b.formulas]
    if not hosts:
        return blocks
    words = page.extract_words(extra_attrs=["size", "fontname"], x_tolerance=1)
    replacements = {
        b.block_id: fixed for b in hosts if (fixed := _include_function(b, words)) is not b
    }
    removed = set()
    for op in (b for b in blocks if b.kind == "formula" and b.text in {"∈", "∉", "≤", "≥"}):
        possible = []
        for original in hosts:
            host = replacements.get(original.block_id, original)
            last = host.formulas[-1]
            box = last.bbox
            if (
                last.end_char == len(host.text)
                and 0 <= op.bbox.x0 - box.x1 <= 15
                and abs(box.y0 - op.bbox.y0) <= 2
                and abs(box.y1 - op.bbox.y1) <= 2
                and not any(
                    box.x1 + 0.1 < (w["x0"] + w["x1"]) / 2 < op.bbox.x0 - 0.1
                    and box.y0 < (w["top"] + w["bottom"]) / 2 < box.y1
                    for w in words
                )
            ):
                possible.append(host)
        if len(possible) == 1:
            host = possible[0]
            text = host.text + " " + op.text
            last = host.formulas[-1]
            updated = last.model_copy(
                update={
                    "source_text": text[last.start_char :],
                    "end_char": len(text),
                    "bbox": _union(last.bbox, op.bbox),
                }
            )
            replacements[host.block_id] = host.model_copy(
                update={
                    "text": text,
                    "raw_text": text,
                    "raw_to_normalized": None,
                    "formulas": [*host.formulas[:-1], updated],
                }
            )
            removed.add(op.block_id)
    for limit in blocks:
        if limit.kind != "formula" or not re.fullmatch(r"[A-Za-z]\s*=\s*[−+-]?\d+", limit.text):
            continue
        candidates = []
        for b in hosts:
            host = replacements.get(b.block_id, b)
            for upper, summand in pairwise(host.formulas):
                a, lower, s = upper.bbox, limit.bbox, summand.bbox
                if (
                    re.search(r"[∞∑∫]", upper.source_text)
                    and not host.text[upper.end_char : summand.start_char].strip()
                    and a.y0 < lower.y0 < a.y1 < lower.y1
                    and a.x0 < lower.x0 <= a.x1
                    and -1 <= s.x0 - lower.x1 <= 12
                    and abs(s.y0 - a.y0) < a.height
                    and lower.height < a.height
                ):
                    candidates.append((host, upper, summand))
        if len(candidates) == 1:
            host, upper, summand = candidates[0]
            replacements[host.block_id] = _attach_lower_limit(host, limit, upper, summand, words)
            removed.add(limit.block_id)
    return (
        [replacements.get(b.block_id, b) for b in blocks if b.block_id not in removed]
        if replacements
        else blocks
    )


def protect_unit_powers(page: Any, blocks: list[ParsedBlock]) -> list[ParsedBlock]:
    """Protect a printed unit and a touching raised power as one source image."""
    hosts = [
        b for b in blocks if b.kind in {"text", "list", "caption"} and _UNIT_RATIO.search(b.text)
    ]
    if not hosts:
        return blocks
    words = [
        w
        for w in page.extract_words(extra_attrs=["size", "fontname"], x_tolerance=1)
        if w.get("upright", True)
    ]
    raised = [w for w in words if w["text"] in {"2", "3"}]
    fragments = [b for b in blocks if b.text in {"2", "3"} and b.kind in {"text", "formula"}]
    replacements = {}
    removed = set()
    for host in hosts:
        b = host
        bases = [w for w in words if _UNIT_RATIO.fullmatch(w["text"]) and _inside(w, host.bbox)]
        for unit in sorted({w["text"] for w in bases}):
            hits = list(
                re.finditer(r"(?<![A-Za-z])" + re.escape(unit) + r"(?![A-Za-z])", host.text)
            )
            printed = sorted(
                (w for w in bases if w["text"] == unit), key=lambda w: (round(w["top"]), w["x0"])
            )
            if len(hits) != len(printed):
                continue
            for index in reversed(range(len(hits))):
                base = printed[index]
                powers = [
                    w
                    for w in raised
                    if abs(w["x0"] - base["x1"]) < 1.2
                    and w["size"] < 0.85 * base["size"]
                    and base["size"] * 0.2 < base["bottom"] - w["bottom"] < base["size"]
                ]
                if len(powers) != 1:
                    continue
                power = powers[0]
                # Refresh offsets after any previous insertion in the same paragraph.
                match = list(
                    re.finditer(r"(?<![A-Za-z])" + re.escape(unit) + r"(?![A-Za-z])", b.text)
                )[index]
                start, end = match.span()
                if any(f.start_char < end and f.end_char > start for f in b.formulas):
                    continue
                isolated = [
                    row
                    for row in fragments
                    if row.text == power["text"] and _inside(power, row.bbox)
                ]
                fid = (
                    "unit-"
                    + hashlib.sha256(f"{b.block_id}:{unit}:{index}".encode()).hexdigest()[:20]
                )
                if len(isolated) == 1:
                    glyph = {
                        **power,
                        "text": {"2": "²", "3": "³"}[power["text"]],
                        "base": base,
                        "exponent_id": fid,
                    }
                    b = _insert(b, [(end, glyph)])
                    removed.add(isolated[0].block_id)
                elif not isolated and (
                    tail := re.match(r"\s*" + power["text"] + r"(?!\w)", b.text[end:])
                ):
                    end += tail.end()
                    box = BBox(
                        x0=base["x0"],
                        y0=min(base["top"], power["top"]),
                        x1=power["x1"],
                        y1=max(base["bottom"], power["bottom"]),
                    )
                    f = InlineFormula(
                        formula_id=fid,
                        label=max((f.label for f in b.formulas), default=0) + 1,
                        start_char=start,
                        end_char=end,
                        source_text=b.text[start:end],
                        bbox=box,
                    )
                    b = b.model_copy(
                        update={"formulas": sorted([*b.formulas, f], key=lambda f: f.start_char)}
                    )
        if b is not host:
            replacements[host.block_id] = b
    return (
        [replacements.get(b.block_id, b) for b in blocks if b.block_id not in removed]
        if replacements
        else blocks
    )


def narrow_prose_formulas(page: Any, blocks: list[ParsedBlock]) -> list[ParsedBlock]:
    """Keep a measurement's closing parenthesis and a list's opening value in prose."""
    result = []
    changed = False
    for b in blocks:
        if b.kind not in {"text", "caption", "list"} or not b.formulas:
            result.append(b)
            continue
        formulas = []
        for f in b.formulas:
            if _NUMBER_AND_PROSE_STOP.fullmatch(f.source_text) and "(" in b.text[: f.start_char]:
                continue
            cut = _LIST_OPENING.search(f.source_text)
            if cut and re.match(r"\s*,\s*\d", b.text[f.end_char :]):
                # Only narrow the crop when the actual source glyphs verify its
                # prefix. Vertical or multiline mathematics stays untouched.
                prefix = f.source_text[: cut.start()]
                chars = sorted(
                    (
                        c
                        for c in page.chars
                        if c.get("upright", True) and _inside(c, f.bbox) and c["text"].strip()
                    ),
                    key=lambda c: c["x0"],
                )
                condensed = "".join(prefix.split())
                if "".join(c["text"] for c in chars).startswith(condensed + "("):
                    letters = chars[: len(condensed)]
                    if "".join(c["text"] for c in letters) == condensed and letters:
                        box = BBox(
                            x0=min(c["x0"] for c in letters),
                            y0=min(c["top"] for c in letters),
                            x1=max(c["x1"] for c in letters),
                            y1=max(c["bottom"] for c in letters),
                        )
                        f = f.model_copy(
                            update={
                                "bbox": box,
                                "end_char": f.start_char + len(prefix),
                                "source_text": prefix,
                            }
                        )
            formulas.append(f)
        if formulas != b.formulas:
            b = b.model_copy(update={"formulas": formulas})
            changed = True
        result.append(b)
    return result if changed else blocks


def _inside(word: dict, box: BBox) -> bool:
    return (
        box.x0 - 0.1 <= (word["x0"] + word["x1"]) / 2 <= box.x1 + 0.1
        and box.y0 - 0.1 <= (word["top"] + word["bottom"]) / 2 <= box.y1 + 0.1
    )


def _locate(suffix: dict, digits: list[dict], hosts: list[ParsedBlock]):
    bases = [
        w
        for w in digits
        if abs(w["x1"] - suffix["x0"]) <= 1.2
        and 0 < w["bottom"] - suffix["bottom"] < w["size"]
        and suffix["size"] < w["size"] * 0.85
    ]
    if len(bases) != 1:
        return None
    base = bases[0]
    n = int(base["text"][-2:])
    expected = "th" if 11 <= n <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    owners = [b for b in hosts if _inside(base, b.bbox)]
    if (not suffix.get("exponent_id") and suffix["text"] != expected) or len(owners) != 1:
        return None
    host = owners[0]
    # Repeated values are located by their glyph order in this column, so a
    # later ordinary occurrence of the same number keeps its original spelling.
    occurrences = sorted(
        (w for w in digits if w["text"] == base["text"] and _inside(w, host.bbox)),
        key=lambda w: (round(w["top"]), w["x0"]),
    )
    offsets = list(re.finditer(r"(?<!\w)" + re.escape(base["text"]) + r"(?!\w)", host.text))
    if len(offsets) != len(occurrences):
        return None
    return host.block_id, offsets[occurrences.index(base)].end(), {**suffix, "base": base}


def _insert(block: ParsedBlock, edits: list[tuple[int, dict]]) -> ParsedBlock:
    edits = sorted(edits, key=lambda pair: pair[0])
    text = block.text
    for pos, word in reversed(edits):
        text = text[:pos] + word["text"] + text[pos:]
    formulas = []
    for formula in block.formulas:
        start = formula.start_char + sum(
            len(w["text"]) for pos, w in edits if pos <= formula.start_char
        )
        end = formula.end_char + sum(len(w["text"]) for pos, w in edits if pos <= formula.end_char)
        box = formula.bbox
        for pos, w in edits:
            if formula.start_char < pos <= formula.end_char:
                box = BBox(
                    x0=min(box.x0, w["x0"]),
                    y0=min(box.y0, w["top"]),
                    x1=max(box.x1, w["x1"]),
                    y1=max(box.y1, w["bottom"]),
                )
        formulas.append(
            formula.model_copy(
                update={
                    "start_char": start,
                    "end_char": end,
                    "source_text": text[start:end],
                    "bbox": box,
                }
            )
        )
    next_label = max((f.label for f in formulas), default=0) + 1
    for pos, w in edits:
        if not w.get("exponent_id") or any(
            f.start_char < pos <= f.end_char for f in block.formulas
        ):
            continue
        base = w["base"]
        offset = pos + sum(len(other["text"]) for point, other in edits if point < pos)
        start, end = offset - len(base["text"]), offset + len(w["text"])
        formulas.append(
            InlineFormula(
                formula_id=w["exponent_id"],
                label=next_label,
                start_char=start,
                end_char=end,
                source_text=text[start:end],
                bbox=BBox(
                    x0=base["x0"],
                    y0=min(base["top"], w["top"]),
                    x1=w["x1"],
                    y1=max(base["bottom"], w["bottom"]),
                ),
            )
        )
        next_label += 1
    formulas.sort(key=lambda f: f.start_char)
    return block.model_copy(
        update={"text": text, "raw_text": text, "raw_to_normalized": None, "formulas": formulas}
    )


def rejoin_superscript_rows(page: Any, blocks: list[ParsedBlock]) -> list[ParsedBlock]:
    rows = [
        b
        for b in blocks
        if (b.kind == "text" and not b.formulas and _SUFFIX_ROW.fullmatch(b.text))
        or (
            b.kind in {"formula", "text"}
            and len(b.formulas) == 1
            and b.formulas[0].source_text == b.text
            and _EXPONENT.fullmatch(b.text)
        )
    ]
    if not rows:
        return blocks
    words = [
        w
        for w in page.extract_words(extra_attrs=["size", "fontname"], x_tolerance=1)
        if w.get("upright", True)
    ]
    digits = [w for w in words if re.fullmatch(r"[0-9]+", w["text"])]
    hosts = [b for b in blocks if b.kind in {"text", "caption", "list"} and b not in rows]
    merged = set()
    edits: dict[str, list[tuple[int, dict]]] = defaultdict(list)
    for row in rows:
        if row.formulas:
            glyphs = sorted((w for w in words if _inside(w, row.bbox)), key=lambda w: w["x0"])
            exponent = "".join(w["text"] for w in glyphs)
            if exponent != "".join(row.text.split()):
                continue
            suffixes = [
                {
                    **glyphs[0],
                    "text": "^" + exponent.replace("−", "-"),
                    "x1": glyphs[-1]["x1"],
                    "exponent_id": row.formulas[0].formula_id,
                }
            ]
        else:
            suffixes = sorted(
                (w for w in words if _SUFFIX_ROW.fullmatch(w["text"]) and _inside(w, row.bbox)),
                key=lambda w: w["x0"],
            )
            if [w["text"] for w in suffixes] != row.text.split():
                continue
        positions = [_locate(w, digits, hosts) for w in suffixes]
        if any(p is None for p in positions):
            continue
        for position in positions:
            assert position is not None
            host_id, offset, word = position
            edits[host_id].append((offset, word))
        merged.add(row.block_id)
    return (
        [
            _insert(b, edits[b.block_id]) if b.block_id in edits else b
            for b in blocks
            if b.block_id not in merged
        ]
        if merged
        else blocks
    )

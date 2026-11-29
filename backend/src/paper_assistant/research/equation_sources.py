"""Locate and transcribe numbered equations using the frozen PDF and its native anchors."""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import pdfplumber
from pdfminer.pdfexceptions import PDFException
from pdfminer.pdftypes import resolve1
from pdfminer.psparser import literal_name
from pdfplumber.page import Page
from pdfplumber.utils.exceptions import MalformedPDFException

from paper_assistant.core.errors import AppError
from paper_assistant.research.edition_display_equations import DisplayEquation, display_equations
from paper_assistant.research.edition_inventory import edition_inventory
from paper_assistant.schemas.documents import BBox, ParsedBlock, ParsedDocument
from paper_assistant.schemas.evidence import EquationLocator, EvidenceRef

_TAG = re.compile(r"\(\s*(\d+(?:\.\d+)*[a-z]?)\s*\)")
_SYMBOLS = {
    "−": "-",
    "∼": r"\sim ",
    "∈": r"\in ",
    "≤": r"\le ",
    "≥": r"\ge ",
    "±": r"\pm ",
    "×": r"\times ",
    "·": r"\cdot ",
    "∞": r"\infty ",
    "ε": r"\varepsilon ",
    "ϵ": r"\epsilon ",
    "µ": r"\mu ",
    "φ": r"\varphi ",
    "ϕ": r"\phi ",
    "θ": r"\theta ",
    "ϑ": r"\vartheta ",
    "∥": "‖",
    "‖": "‖",
    "∑": r"\sum",
    "∏": r"\prod",
}
for _glyph in "αβγδηικμνξπρστψωΔΓΛΩΣΠΦΨΘλ":
    _name = unicodedata.name(_glyph).split()[-1].lower().replace("lamda", "lambda")
    if _glyph.isupper():
        _name = _name.capitalize()
    _SYMBOLS[_glyph] = "\\" + _name + " "


class _Unresolved(ValueError):
    """A painted mark or geometric relationship has no safe transcription."""


@dataclass(frozen=True)
class _Atom:
    text: str
    x0: float
    x1: float
    baseline: float
    size: float
    roman: bool = False


def _font_encodings(page: Page) -> dict[str, dict[int, str]]:
    """Read the embedded Type 1 encoding. CID integers alone have no universal meaning."""
    result = {}
    for item in resolve1(resolve1(page.page_obj.resources).get("Font", {})).values():
        font = resolve1(item)
        descriptor = resolve1(font.get("FontDescriptor", {}))
        if "FontFile" not in descriptor or "BaseFont" not in font or font.get("Encoding"):
            continue
        stream = resolve1(descriptor["FontFile"]).get_data().split(b"currentfile eexec", 1)[0]
        names = re.findall(rb"\bdup\s+(\d+)\s+/([A-Za-z]+)\s+put\b", stream)
        result[literal_name(font["BaseFont"])] = {int(k): v.decode("ascii") for k, v in names}
    return result


def _symbol(c: dict[str, Any], encodings: dict[str, dict[int, str]]) -> str:
    raw = str(c["text"])
    if match := re.fullmatch(r"\(cid:(\d+)\)", raw):
        name = encodings.get(c["fontname"], {}).get(int(match[1]), "").lower()
        base = re.sub(r"(?:bigg?|display|text)$", "", name)
        value = {
            "bracketleft": r"\left[",
            "bracketright": r"\right]",
            "parenleft": r"\left(",
            "parenright": r"\right)",
            "summation": r"\sum",
            "product": r"\prod",
        }.get(base)
        if value is None:
            raise _Unresolved
        return value
    if re.fullmatch(r"[A-Z]", raw) and re.fullmatch(r"CMSY\d+", c["fontname"].split("+")[-1]):
        return r"\mathcal{" + raw + "}"
    if raw in _SYMBOLS:
        return _SYMBOLS[raw]
    if re.fullmatch(r"[A-Za-z0-9=+(),.\[\]/|:<>!-]", raw):
        return str(raw)
    raise _Unresolved


def _script(atoms: list[_Atom]) -> str:
    if max(a.baseline for a in atoms) - min(a.baseline for a in atoms) > 0.75:
        raise _Unresolved
    ordered = sorted(atoms, key=lambda a: a.x0)
    if any(
        b.x0 < a.x1 - 1 or b.x0 > a.x1 + max(3, a.size / 2) for a, b in itertools.pairwise(ordered)
    ):
        raise _Unresolved
    value = "".join(a.text for a in ordered)
    if value.isalpha() and all(a.roman for a in ordered):
        return r"\mathrm{" + value + "}"
    return value


def _row(atoms: list[_Atom], baseline: float | None = None) -> str:
    if not atoms:
        raise _Unresolved
    size = max(a.size for a in atoms)
    if baseline is None:
        baseline = Counter(
            round(a.baseline, 1) for a in atoms if a.size >= size * 0.92
        ).most_common(1)[0][0]
    bases = [
        a
        for a in atoms
        if abs(a.baseline - baseline) <= 0.75
        or a.text.startswith((r"\left", r"\right"))
        or a.text in {r"\sum", r"\prod"}
    ]
    bases.sort(key=lambda a: a.x0)
    if not bases or any(b.x0 < a.x1 - 1 for a, b in itertools.pairwise(bases)):
        raise _Unresolved
    scripts: dict[int, dict[str, list[_Atom]]] = defaultdict(lambda: defaultdict(list))
    for a in atoms:
        if a in bases:
            continue
        if a.size >= 0.95 * size:
            raise _Unresolved
        centered = [
            i
            for i, b in enumerate(bases)
            if b.text in {r"\sum", r"\prod"} and b.x0 <= (a.x0 + a.x1) / 2 <= b.x1
        ]
        preceding = [i for i, b in enumerate(bases) if b.x1 <= a.x0 + 0.6]
        if centered:
            owner = centered[0]
        elif preceding and abs(a.baseline - baseline) <= size:
            owner = preceding[-1]
        else:
            raise _Unresolved
        direction = "_" if a.baseline > baseline else "^"
        scripts[owner][direction].append(a)
    output = []
    norm_open = False
    for i, base in enumerate(bases):
        value = base.text
        if value == "‖":
            value = r"\rVert " if norm_open else r"\lVert "
            norm_open = not norm_open
        for direction in ("_", "^"):
            group = scripts[i][direction]
            if group:
                if base.text not in {r"\sum", r"\prod"} and min(a.x0 for a in group) - base.x1 > 3:
                    raise _Unresolved
                value = value.rstrip() + direction + "{" + _script(group).rstrip() + "}"
        output.append(value)
    if norm_open:
        raise _Unresolved
    return "".join(output)


def _inside(c: dict[str, Any], b: BBox) -> bool:
    return bool(
        b.x0 - 0.15 <= c["x0"]
        and c["x1"] <= b.x1 + 0.15
        and b.y0 - 0.15 <= c["top"]
        and c["bottom"] <= b.y1 + 0.15
    )


def _tag_baseline(page: Page, tag: ParsedBlock) -> float | None:
    chars = sorted(
        (c for c in page.chars if c["text"].strip() and _inside(c, tag.bbox)), key=lambda c: c["x0"]
    )
    if not chars or "".join(c["text"] for c in chars) != re.sub(r"\s+", "", tag.text):
        return None
    return float(page.height - chars[0]["matrix"][5])


def _transcribe(
    page: Page, box: BBox, baseline: float, tag: ParsedBlock, encodings: dict[str, dict[int, str]]
) -> str:
    crop = page.crop((box.x0, box.y0, box.x1, box.y1))
    if crop.images or crop.curves or crop.rects:
        raise _Unresolved
    ink = [c for c in page.chars if c["text"].strip() and _inside(c, box)]
    if len(ink) != sum(1 for c in crop.chars if c["text"].strip()):
        raise _Unresolved
    atoms = []
    for c in ink:
        if _inside(c, tag.bbox):
            continue
        if (
            not c["upright"]
            or c["matrix"][0] <= 0
            or abs(c["matrix"][1]) > 0.01
            or abs(c["matrix"][2]) > 0.01
        ):
            raise _Unresolved
        atoms.append(
            _Atom(
                _symbol(c, encodings),
                c["x0"],
                c["x1"],
                page.height - c["matrix"][5],
                c["size"],
                bool(re.fullmatch(r"(?:SF|CM)RM?\d+", c["fontname"].split("+")[-1])),
            )
        )
    for edge in crop.lines:
        if edge["height"] > 0.2 or edge["width"] < 2:
            raise _Unresolved
        left, right = edge["x0"], edge["x1"]
        covered = [a for a in atoms if left - 0.2 <= a.x0 and a.x1 <= right + 0.2]
        # TeX aligns the fraction rule to the math axis. Any other line may
        # instead be an accent, underline, radical or unrelated graphic.
        if not covered or not 0 < baseline - edge["top"] < max(a.size for a in covered) * 0.55:
            raise _Unresolved
        above = [a for a in covered if a.baseline < edge["top"]]
        below = [a for a in covered if a.baseline > edge["top"]]
        if len(above) + len(below) != len(covered):
            raise _Unresolved
        fraction = r"\frac{" + _row(above) + "}{" + _row(below) + "}"
        atoms = [a for a in atoms if a not in covered]
        atoms.append(_Atom(fraction, left, right, baseline, max(a.size for a in covered)))
    value = _row(atoms, baseline)
    if len(value) > 4000 or "=" not in value:
        raise _Unresolved
    stack = []
    for char in value:
        if char in "([":
            stack.append(char)
        elif char in ")]" and (not stack or stack.pop() != {")": "(", "]": "["}[char]):
            raise _Unresolved
    if stack:
        raise _Unresolved
    return value.strip()


def _anchor(
    parsed: ParsedDocument, tag: ParsedBlock, label: str
) -> tuple[ParsedBlock, int, int] | None:
    # Adjacent physical labels may be split out of a single frozen block.
    # Resolve back to its exact native span, never to a synthetic block ID.
    candidates = []
    for b in parsed.blocks_for_page(tag.page_index):
        if (
            b.bbox.x0 - 0.3 <= tag.bbox.x0
            and tag.bbox.x1 <= b.bbox.x1 + 0.3
            and b.bbox.y0 - 0.3 <= tag.bbox.y0
            and tag.bbox.y1 <= b.bbox.y1 + 0.3
        ):
            for match in _TAG.finditer(b.text):
                if match[1] == label:
                    candidates.append((b, match.start(), match.end()))
    return candidates[0] if len(candidates) == 1 else None


def _context(parsed: ParsedDocument, eq: DisplayEquation, page_index: int) -> list[str]:
    col_right = eq.box.x1
    prose = [
        b
        for b in parsed.blocks_for_page(page_index)
        if b.kind == "text"
        and len(re.findall(r"[A-Za-z]{3,}|[\u3400-\u9fff]{2,}", b.text)) >= 4
        and b.bbox.x0 < eq.box.x0 + 5
        and b.bbox.x1 > eq.box.x0
        and b.bbox.x1 <= col_right + 18
    ]
    before = max(
        (b for b in prose if 0 <= eq.box.y0 - b.bbox.y1 < 120),
        key=lambda b: b.bbox.y1,
        default=None,
    )
    after = min(
        (b for b in prose if 0 <= b.bbox.y0 - eq.box.y1 < 120),
        key=lambda b: b.bbox.y0,
        default=None,
    )
    context = [b.block_id for b in (before, after) if b]
    if before and page_index > 0 and re.match(r"[a-z,]", before.text):
        prior = [
            b
            for b in parsed.blocks_for_page(page_index - 1)
            if b.kind == "text" and len(b.text.split()) >= 5
        ]
        if prior and prior[-1].text.rstrip().endswith((",", "-", "，")):
            context.insert(0, prior[-1].block_id)
    return context


def _raster_displays(page: Page, blocks: list[ParsedBlock], native: set[str]) -> list[DisplayEquation]:
    """A standalone printed number can anchor a raster equation beside it."""
    result = []
    for tag in blocks:
        if tag.block_id in native or not _TAG.fullmatch(tag.text.strip()):
            continue
        y = (tag.bbox.y0 + tag.bbox.y1) / 2
        images = [i for i in page.images if i["top"] <= y <= i["bottom"]
                  and 0 <= tag.bbox.x0 - i["x1"] <= page.width * 0.2
                  and i["width"] >= 2 * i["height"] and i["height"] < page.height * 0.12]
        if len(images) != 1:
            continue
        image = images[0]
        box = BBox(x0=image["x0"], x1=tag.bbox.x1,
                   y0=min(image["top"], tag.bbox.y0), y1=max(image["bottom"], tag.bbox.y1))
        if any(b is not tag and b.text.strip() and b.bbox.x0 < box.x1 and b.bbox.x1 > box.x0
               and b.bbox.y0 < box.y1 and b.bbox.y1 > box.y0 for b in blocks):
            continue
        near = [b.text for b in blocks if b.kind == "text" and b.bbox.x0 < box.x1
                and b.bbox.x1 > box.x0 and (0 <= box.y0 - b.bbox.y1 < 85 or 0 <= b.bbox.y0 - box.y1 < 85)]
        if any(re.search(r"\b(?:equations?|formula|where|denotes?|defined as)\b|公式|式中", t, re.I) for t in near):
            result.append(DisplayEquation("raster-" + tag.block_id, box, [tag]))
    return result


def extract_equation_sources(path: Path, parsed: ParsedDocument, paper: str) -> list[EvidenceRef]:
    if not any(_TAG.search(b.text) for b in parsed.blocks if b.kind in {"text", "formula"}):
        return []
    inventory, pictures = edition_inventory(path, parsed, recover_text=True)
    regions: dict[int, list[BBox]] = defaultdict(list)
    for item in pictures:
        x0, y0, x1, y1 = item.box
        regions[item.page].append(BBox(x0=x0, y0=y0, x1=x1, y1=y1))
    scanned = set(inventory.metadata.get("edition_unsegmented_scan_pages", "").split(","))
    pages = {p.page_index: p for p in parsed.pages}
    refs = []
    with pdfplumber.open(path) as pdf:
        encodings = {}
        displays = list(display_equations(inventory, regions))
        native = {b.block_id for eq in displays for b in eq.members}
        for index, info in pages.items():
            if info.diagnostics.has_images:
                displays.extend(_raster_displays(pdf.pages[index], parsed.blocks_for_page(index), native))
        equations = sorted(
            displays,
            key=lambda eq: (eq.members[0].page_index, eq.box.y0, eq.box.x0),
        )
        for eq in equations:
            index = eq.members[0].page_index
            info = pages[index]
            if str(index) in scanned or index in parsed.ocr_pages or info.rotation or info.cropped:
                continue
            page = pdf.pages[index]
            if (
                page.rotation
                or abs(page.width - info.width) > 0.5
                or abs(page.height - info.height) > 0.5
            ):
                continue
            tags = [(b, match[1]) for b in eq.members if (match := _TAG.fullmatch(b.text.strip()))]
            for tag, label in tags:
                anchor = _anchor(parsed, tag, label)
                baseline = _tag_baseline(page, tag)
                if not anchor or baseline is None:
                    continue
                block, start, end = anchor
                latex = ""
                if len(tags) == 1:
                    if index not in encodings:
                        encodings[index] = _font_encodings(page)
                    with contextlib.suppress(_Unresolved):
                        latex = _transcribe(page, eq.box, baseline, tag, encodings[index])
                identity = f"{paper}|{parsed.document_version_id}|{index}|{block.block_id}|{start}-{end}|{eq.id}|{label}"
                digest = hashlib.sha256(identity.encode()).hexdigest()[:24]
                refs.append(
                    EvidenceRef(
                        evidence_id=f"eq:{parsed.document_version_id}:{index}:{digest}",
                        source_level="full_text",
                        source_id=paper,
                        document_version_id=parsed.document_version_id,
                        block_id=block.block_id,
                        page_index=index,
                        start_char=start,
                        end_char=end,
                        quote=block.text[start:end],
                        bbox=eq.box,
                        support_status="supports" if latex else "unverified",
                        equation_locator=EquationLocator(
                            label=label,
                            precision="expression" if latex else "region",
                            latex=latex,
                            context_block_ids=_context(parsed, eq, index),
                        ),
                    )
                )
    return refs


@lru_cache(maxsize=8)
def _cached(path: Path, digest: bytes, frozen: bytes, paper: str) -> tuple[EvidenceRef, ...]:
    return tuple(extract_equation_sources(path, ParsedDocument.model_validate_json(frozen), paper))


def original_equation_sources(
    documents: Any, parsed: ParsedDocument, paper: str
) -> list[EvidenceRef]:
    if not callable(getattr(documents, "open_original", None)):
        return []
    try:
        location, _ = documents.open_original(paper, parsed.document_version_id)
        path = Path(location)
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").digest()
        refs = _cached(path, digest, parsed.model_dump_json().encode(), paper)
        return [ref.model_copy(deep=True) for ref in refs]
    except (AppError, OSError, ValueError, PDFException, MalformedPDFException):
        return []

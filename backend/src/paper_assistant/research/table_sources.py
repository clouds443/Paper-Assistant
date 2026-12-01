"""Bind academic table values to frozen native spans using the uploaded PDF's geometry."""

from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from threading import Lock
from typing import Any

import pdfplumber

from paper_assistant.retrieval.academic_query import (
    academic_terms,
    canonical_label,
    comparison_question,
    table_labels,
    table_question,
)
from paper_assistant.schemas.documents import BBox, ParsedBlock, ParsedDocument
from paper_assistant.schemas.evidence import EvidenceRef, TableLocator

_LABEL = re.compile(
    r"^\s*(?:Table|表)\s*([0-9]+[a-z]?|[IVXLCDM]+)(?=\s*(?:[.:：。(]|$|continued|续))", re.I
)
_CONTINUED = re.compile(r"\bcontinued\b|\bcont[’']?d\b|续表|接上表", re.I)
_MARK = r"[*†‡§]"
_VALUE = re.compile(r"[-+−]?\d+(?:[.,]\d+)*(?:±\d+(?:\.\d+)?)?(?:%|ms|s|M|K|G)?[*†‡§]*")
_UNIT = re.compile(
    r"(?<![A-Za-z])(%|ms|s|mm|cm|m/s|Hz|kHz|MHz|GHz|MB|GB|GFLOPs|seconds?|fps)(?![A-Za-z])",
    re.I,
)
Word = dict[str, Any]
EXTRACTION_REVISION = "native-table-v2"


def _cx(word: Word) -> float:
    return (word["x0"] + word["x1"]) / 2


def _cy(word: Word) -> float:
    return (word["top"] + word["bottom"]) / 2


def _box(words: list[Word]) -> BBox:
    return BBox(
        x0=min(w["x0"] for w in words),
        y0=min(w["top"] for w in words),
        x1=max(w["x1"] for w in words),
        y1=max(w["bottom"] for w in words),
    )


def _text(words: list[Word]) -> str:
    return " ".join(w["text"] for w in words)


def _lines(words: list[Word]) -> list[list[Word]]:
    result: list[list[Word]] = []
    for word in sorted(words, key=_cy):
        if not result or abs(_cy(word) - _cy(result[-1][0])) > 3:
            result.append([])
        result[-1].append(word)
    return [sorted(line, key=lambda w: w["x0"]) for line in result]


def _ref(
    paper: str, version: str, block: ParsedBlock, start: int, end: int, **extra: Any
) -> EvidenceRef:
    return EvidenceRef(
        evidence_id=f"{version}:{block.block_id}:{start}-{end}",
        source_id=paper,
        source_level="full_text",
        document_version_id=version,
        block_id=block.block_id,
        page_index=block.page_index,
        start_char=start,
        end_char=end,
        quote=block.text[start:end],
        **extra,
    )


def _page_anchor(
    paper: str, version: str, page: int, label: str = "", caption: str = "", marker_id: str = ""
) -> EvidenceRef:
    suffix = f"-{marker_id}" if marker_id else ""
    return EvidenceRef(
        evidence_id=f"{version}:page-{page}{suffix}:unverified",
        source_id=paper,
        source_level="full_text",
        document_version_id=version,
        page_index=page,
        quote="",
        support_status="unverified",
        table_locator=TableLocator(precision="page", table_label=label, caption=caption),
    )


def _rules(page: Any, markers: list[ParsedBlock]) -> list[BBox]:
    groups: dict[tuple[int, int], list[float]] = {}
    for edge in page.horizontal_edges:
        if edge["width"] >= 70:
            key = (round(edge["x0"]), round(edge["x1"]))
            groups.setdefault(key, []).append(edge["top"])
    result = []
    for (x0, x1), ys in groups.items():
        mids = [b.bbox.y0 for b in markers if b.bbox.x0 < x1 and b.bbox.x1 > x0]
        bands: list[list[float]] = []
        for y in sorted({round(y, 2) for y in ys}):
            if not bands or any(bands[-1][-1] < mid < y for mid in mids):
                bands.append([])
            bands[-1].append(y)
        for band in bands:
            if len(band) >= 3 and band[-1] - band[0] >= 18:
                result.append(BBox(x0=x0, y0=band[0], x1=x1, y1=band[-1]))
    return result


def _distance(marker: ParsedBlock, box: BBox) -> float:
    a = marker.bbox
    if min(a.x1, box.x1) - max(a.x0, box.x0) <= 0:
        return float("inf")
    if a.y1 <= box.y0 + 1:
        return max(0, box.y0 - a.y1)
    if box.y1 <= a.y0 + 1:
        return max(0, a.y0 - box.y1)
    return float("inf")


def _caption_distance(marker: ParsedBlock, box: BBox, words: list[Word]) -> tuple[int, float]:
    """A centred, separately typeset title can bridge the gap below a bare table number."""
    distance = _distance(marker, box)
    ordinary = (1, distance)
    match = _LABEL.match(marker.text)
    if (
        distance > 64
        or box.y0 <= marker.bbox.y1
        or not match
        or marker.text[match.end() :].strip(" .:：。")
    ):
        return ordinary
    lines = _lines(
        [
            w
            for w in words
            if box.x0 - 2 <= _cx(w) <= box.x1 + 2 and marker.bbox.y1 < _cy(w) < box.y0
        ]
    )
    if not 1 <= len(lines) <= 3:
        return ordinary
    last = marker.bbox.y1
    for line in lines:
        rect = _box(line)
        if (
            max(0, rect.y0 - last) > 10
            or abs((rect.x0 + rect.x1 - box.x0 - box.x1) / 2) > box.width * 0.2
            or re.match(r"^[†‡*§]", line[0]["text"])
        ):
            return ordinary
        last = rect.y1
    return (0, distance) if box.y0 - last <= 15 else ordinary


def _unruled(
    marker: ParsedBlock, words: list[Word], markers: list[ParsedBlock], width: float
) -> BBox | None:
    """Detect a borderless body only when at least two labelled rows align."""
    left, right = 0.0, width
    if (
        any(
            abs(b.bbox.y0 - marker.bbox.y0) < 25 and b.bbox.x0 > width / 2
            for b in markers
            if b is not marker
        )
        and marker.bbox.x1 < width / 2
    ):
        right = width / 2
    if (
        any(
            abs(b.bbox.y0 - marker.bbox.y0) < 25 and b.bbox.x1 < width / 2
            for b in markers
            if b is not marker
        )
        and marker.bbox.x0 > width / 2
    ):
        left = width / 2
    boundary = min(
        (
            b.bbox.y0
            for b in markers
            if b.bbox.y0 > marker.bbox.y1 and left < (b.bbox.x0 + b.bbox.x1) / 2 < right
        ),
        default=float("inf"),
    )
    nearby = [
        w
        for w in words
        if left < _cx(w) < right and marker.bbox.y1 < _cy(w) < min(boundary, marker.bbox.y1 + 300)
    ]
    before: list[Word] = []
    data: list[Word] = []
    last_y = marker.bbox.y1
    count = 0
    for row in _lines(nearby):
        if row[0]["top"] - last_y > (95 if _CONTINUED.search(marker.text) and not data else 52):
            break
        is_data = bool(re.search(r"[A-Za-z\u3400-\u9fff]", row[0]["text"])) and any(
            _VALUE.fullmatch(w["text"]) and w["x0"] - row[0]["x1"] >= 6 for w in row[1:]
        )
        if is_data:
            data.extend(row)
            count += 1
        elif data:
            break
        elif len(before) > 40:
            return None
        else:
            before.extend(row)
        last_y = row[0]["bottom"]
    return _box([*before, *data]) if count >= 2 else None


def _native_span(value: Word, words: list[Word], blocks: list[ParsedBlock]):
    """Accept only a native occurrence at this ordinal/geometry. Never first-match a repeated value."""
    # Superscript markers can live in their own native block. Their attachment
    # comes from the PDF word geometry; the clickable span quotes the value.
    bare = re.sub(_MARK + r"+$", "", value["text"])
    pattern = re.compile(r"(?<![\d.])" + r"\s*".join(map(re.escape, bare)) + r"(?![\d.])")
    possible = sorted(
        (
            b
            for b in blocks
            if b.bbox.x0 - 1 <= _cx(value) <= b.bbox.x1 + 1
            and b.bbox.y0 - 1 <= _cy(value) <= b.bbox.y1 + 1
        ),
        key=lambda b: b.bbox.width * b.bbox.height,
    )
    for block in possible:
        matches = list(pattern.finditer(block.text))
        if not matches:
            continue
        natives = [
            w
            for w in words
            if w["text"] == value["text"]
            and block.bbox.x0 - 1 <= _cx(w) <= block.bbox.x1 + 1
            and block.bbox.y0 - 1 <= _cy(w) <= block.bbox.y1 + 1
        ]
        if len(matches) != len(natives):
            continue
        if len(matches) > 1:
            if max(map(_cy, natives)) - min(map(_cy, natives)) < 3:
                natives.sort(key=_cx)
            elif max(map(_cx, natives)) - min(map(_cx, natives)) < 4:
                natives.sort(key=_cy)
            else:
                continue
        hit = matches[natives.index(value)]
        return block, hit.start(), hit.end()
    return None


@dataclass
class Columns:
    xs: list[float]
    paths: list[list[str]]
    caption: str


def _headers(rows: list[list[Word]], xs: list[float]) -> list[list[str]]:
    paths: list[list[str]] = [[] for _ in xs]
    for row in rows:
        groups: list[list[Word]] = []
        for w in row:
            if not groups or w["x0"] - groups[-1][-1]["x1"] > max(
                6, 0.85 * (w["bottom"] - w["top"])
            ):
                groups.append([])
            groups[-1].append(w)
        nodes = [((_box(g).x0 + _box(g).x1) / 2, _text(g)) for g in groups]
        if not nodes:
            continue
        for i, x in enumerate(xs):
            # Upper merged header bands may serve several leaf columns.
            node = min(nodes, key=lambda n: abs(n[0] - x))
            if len(row) and abs(node[0] - x) <= (
                max(24, (xs[-1] - xs[0]) * 0.45) if len(rows) > 1 else 27
            ):
                paths[i].append(node[1])
    return paths


def _first_header(words: list[Word], box: BBox) -> list[str]:
    rows = _lines([w for w in words if box.x0 <= _cx(w) <= box.x1 and box.y0 <= _cy(w) <= box.y1])
    if not rows or any(_VALUE.fullmatch(w["text"]) for w in rows[0]):
        return []
    groups: list[list[Word]] = []
    for w in rows[0]:
        if not groups or w["x0"] - groups[-1][-1]["x1"] > max(5, 0.8 * (w["bottom"] - w["top"])):
            groups.append([])
        groups[-1].append(w)
    return [_text(g) for g in groups] if len(groups) > 1 else []


def _table_cells(
    *,
    paper: str,
    version: str,
    blocks: list[ParsedBlock],
    words: list[Word],
    box: BBox,
    label: str,
    caption: str,
    prior: Columns | None,
    continued: bool,
    notes: list[str],
) -> tuple[list[EvidenceRef], Columns | None]:
    rows = _lines(
        [
            w
            for w in words
            if box.x0 - 0.5 <= _cx(w) <= box.x1 + 0.5 and box.y0 - 0.5 <= _cy(w) <= box.y1 + 0.5
        ]
    )
    data = [
        (i, row)
        for i, row in enumerate(rows)
        if any(_VALUE.fullmatch(w["text"]) for w in row[1:])
        and re.search(r"[A-Za-z\u3400-\u9fff]", row[0]["text"])
    ]
    if not data:
        return [], None
    groups: list[list[tuple[int, Word]]] = []
    for i, row in data:
        for w in row[1:]:
            if not _VALUE.fullmatch(w["text"]):
                continue
            nearest = min(
                groups, key=lambda g: abs(median(_cx(v) for _, v in g) - _cx(w)), default=[]
            )
            if nearest and abs(median(_cx(v) for _, v in nearest) - _cx(w)) <= 5:
                nearest.append((i, w))
            else:
                groups.append([(i, w)])
    columns = sorted(
        (g for g in groups if len({i for i, _ in g}) >= min(2, len(data))),
        key=lambda g: median(_cx(w) for _, w in g),
    )
    if not columns:
        return [], None
    xs = [median(_cx(w) for _, w in g) for g in columns]
    headers = rows[: data[0][0]]
    paths = _headers(headers, xs)
    if continued:
        if (
            not prior
            or len(xs) != len(prior.xs)
            or any(abs(a - b) > 5 for a, b in zip(xs, prior.xs, strict=True))
        ):
            return [], None
        if not headers:
            paths = prior.paths
        elif paths != prior.paths:
            return [], None
        caption = prior.caption + " " + caption
    if any(not path for path in paths) or len({tuple(path) for path in paths}) != len(xs):
        return [], None
    cols = Columns(xs, paths, caption)
    result = []
    for i, row in data:
        values = [(col, w) for col, group in enumerate(columns) for ri, w in group if ri == i]
        if not values or len(values) != len({col for col, _ in values}):
            continue
        first_x = min(w["x0"] for _, w in values)
        row_label = _text([w for w in row if w["x1"] <= first_x - 1])
        if not row_label or "(cid:" in row_label:
            continue
        for col, w in values:
            native = _native_span(w, words, blocks)
            if native is None:
                continue
            markers = set(re.findall(_MARK, w["text"] + row_label + " ".join(paths[col])))
            relevant = [
                n
                for n in notes
                if markers.intersection(re.findall(_MARK, n))
                or re.match(r"^(?:Note|注)\s*[:：]", n, re.I)
            ]
            if markers and not relevant:
                continue
            units = _UNIT.findall(w["text"] + " " + " ".join(paths[col]))
            if not units:
                units = _UNIT.findall(caption)
            unit = units[0] if len(set(units)) == 1 else ""
            loc = TableLocator(
                precision="cell",
                table_label=label,
                caption=caption,
                row_label=row_label,
                column_path=paths[col],
                value=w["text"],
                unit=unit,
                footnotes=relevant,
                table_bbox=box,
            )
            result.append(
                _ref(
                    paper,
                    version,
                    *native,
                    bbox=_box([w]),
                    support_status="supports",
                    table_locator=loc,
                )
            )
    return result, cols


def extract_table_sources(path: Path, parsed: ParsedDocument, paper: str) -> list[EvidenceRef]:
    version = parsed.document_version_id
    results: list[EvidenceRef] = []
    prior: dict[str, tuple[int, Columns]] = {}
    with pdfplumber.open(path) as pdf:
        for info in parsed.pages:
            index = info.page_index
            blocks = parsed.blocks_for_page(index)
            markers = [b for b in blocks if _LABEL.match(b.text) and len(b.text) <= 2000]
            if not any(b.text.strip() for b in blocks):
                results.append(_page_anchor(paper, version, index))
            if not markers:
                continue
            page = pdf.pages[index]
            words = page.extract_words(x_tolerance=1.4)
            regions = _rules(page, markers)
            # Assign paired captions and bodies once; adjacent tables can share a page or column.
            matched: dict[str, BBox] = {}
            taken: set[int] = set()
            for (priority, dist), mi, bi in sorted(
                (_caption_distance(m, b, words), i, j)
                for i, m in enumerate(markers)
                for j, b in enumerate(regions)
            ):
                if (
                    (priority == 0 or dist <= 32)
                    and markers[mi].block_id not in matched
                    and bi not in taken
                ):
                    matched[markers[mi].block_id] = regions[bi]
                    taken.add(bi)
            for m in markers:
                label = "Table " + _LABEL.match(m.text)[1]
                caption = m.text
                box = matched.get(m.block_id)
                raster = False
                if box is None and not info.cropped and not info.rotation:
                    images = [
                        _box([image])
                        for image in page.images
                        if image["width"] > 40 and image["height"] > 20
                    ]
                    nearby = [b for b in images if _distance(m, b) <= 35]
                    if len(nearby) == 1:
                        box, raster = nearby[0], True
                    else:
                        box = _unruled(m, words, markers, float(page.width))
                if box and m.bbox.y1 < box.y0:
                    extra = [
                        w
                        for w in words
                        if m.bbox.y1 + 0.3 < _cy(w) < box.y0 and box.x0 - 1 < _cx(w) < box.x1 + 1
                    ]
                    if extra:
                        caption += " " + " ".join(_text(line) for line in _lines(extra))
                if info.cropped or info.rotation:
                    box = None
                if not box:
                    results.append(_page_anchor(paper, version, index, label, caption, m.block_id))
                    results.append(
                        _ref(
                            paper,
                            version,
                            m,
                            0,
                            len(m.text),
                            support_status="supports",
                            bbox=None if info.cropped or info.rotation else m.bbox,
                        )
                    )
                    continue
                nearby = [
                    b.text
                    for b in blocks
                    if box.y1 < b.bbox.y0 <= max(box.y1, m.bbox.y1) + 23
                    and box.x0 - 12 <= b.bbox.x0 < box.x1
                    and re.match(r"^(?:[*†‡§]|Note\s*[:：]|注[:：])", b.text, re.I)
                ]
                notes = nearby + re.findall(r"\([^()]*[*†‡§][^()]*\)", caption)
                previous = prior.get(label)
                refs, cols = (
                    ([], None)
                    if raster
                    else _table_cells(
                        paper=paper,
                        version=version,
                        blocks=blocks,
                        words=words,
                        box=box,
                        label=label,
                        caption=caption,
                        continued=bool(_CONTINUED.search(m.text)),
                        notes=notes,
                        prior=previous[1] if previous and previous[0] == index - 1 else None,
                    )
                )
                if cols and refs:
                    prior[label] = index, cols
                # The caption remains an independent readable source even if no cells resolve.
                match = _LABEL.match(m.text)
                has_caption = len(m.text[match.end() :].strip(" .:")) > 8
                if has_caption:
                    results.append(
                        _ref(
                            paper,
                            version,
                            m,
                            0,
                            len(m.text),
                            support_status="supports",
                            bbox=m.bbox,
                            table_locator=TableLocator(
                                precision="caption",
                                table_label=label,
                                caption=m.text,
                                column_headers=_first_header(words, box),
                                table_bbox=box,
                            ),
                        )
                    )
                elif refs:
                    results.append(
                        _ref(
                            paper,
                            version,
                            m,
                            0,
                            len(m.text),
                            support_status="supports",
                            bbox=m.bbox,
                        )
                    )
                if not refs:
                    # A dedicated table fallback is attached to the caption's native span. A
                    # smaller caption span can still be used independently for its own wording.
                    results.append(
                        _ref(
                            paper,
                            version,
                            m,
                            0,
                            match.end(),
                            bbox=box,
                            support_status="unverified",
                            table_locator=TableLocator(
                                precision="table",
                                table_label=label,
                                caption=caption,
                                table_bbox=box,
                            ),
                        )
                    )
                results.extend(refs)
            page.close()
    return results


_cache: OrderedDict[tuple, list[EvidenceRef]] = OrderedDict()
_cache_lock = Lock()


def original_table_sources(documents: Any, parsed: ParsedDocument, paper: str) -> list[EvidenceRef]:
    """Resolve from the same version as the parsed native blocks, including legacy ingests."""
    from paper_assistant.core.errors import AppError

    if not callable(getattr(documents, "open_original", None)):
        return []
    try:
        path, _ = documents.open_original(paper, parsed.document_version_id)
        path = Path(path)
        with path.open("rb") as source:
            source_sha256 = hashlib.file_digest(source, "sha256").digest()
        # A frozen PDF can have a newer parse or OCR publication. Include the
        # native inventory so its old character offsets can never be reused.
        shape = tuple(
            (b.block_id, b.page_index, b.text, tuple(b.bbox.model_dump().values()))
            for b in parsed.blocks
        )
        pages = tuple((p.page_index, p.cropped, p.rotation) for p in parsed.pages)
        key = (
            path,
            source_sha256,
            EXTRACTION_REVISION,
            paper,
            parsed.document_version_id,
            pages,
            shape,
        )
        with _cache_lock:
            if key in _cache:
                _cache.move_to_end(key)
                return [r.model_copy(deep=True) for r in _cache[key]]
        found = extract_table_sources(path, parsed, paper)
        with _cache_lock:
            _cache[key] = found
            if len(_cache) > 8:
                _cache.popitem(last=False)
        return [r.model_copy(deep=True) for r in found]
    except (AppError, OSError):
        return []


def table_evidence_text(ref: EvidenceRef) -> str:
    loc = ref.table_locator
    if not loc:
        return ref.quote
    if loc.precision == "caption":
        return f"{loc.table_label} | verified original caption: {ref.quote}" + (
            " | original column headers: " + ", ".join(loc.column_headers)
            if loc.column_headers
            else ""
        )
    if loc.precision != "cell":
        return f"{loc.table_label} {loc.caption} (unverified {loc.precision} location; no readable cell)"
    return (
        f"{loc.table_label} | caption: {loc.caption} | row: {loc.row_label} | "
        f"column: {' > '.join(loc.column_path)} | value: {loc.value} {loc.unit}"
        + (f" | footnote: {' '.join(loc.footnotes)}" if loc.footnotes else "")
        + f"\nOriginal span: {ref.quote}"
    )


def resolve_table_query(
    question: str,
    accepted: dict[str, Any],
    original_refs: list[EvidenceRef] | None = None,
) -> tuple[str, str]:
    """Borrow a table from a referenced turn only. Reread its cells below."""
    if table_labels(question):
        return question, ""
    if not (
        comparison_question(question)
        or (
            table_question(question)
            and re.search(r"它|该方法|那(?:个|组)|刚才|上面|\b(?:it|that|those)\b", question, re.I)
        )
    ):
        return question, ""
    turn = accepted.get("reader_turn") or {}
    history = turn.get("history") or []
    recalled = [h for h in history if h.get("recalled")]
    candidates = recalled or history[-1:]
    saved = {r["evidence_id"]: r.get("table_locator") for r in accepted.get("history_evidence", [])}
    by_id = (
        saved
        if original_refs is None
        else {
            r.evidence_id: r.table_locator.model_dump()
            for r in original_refs
            if r.evidence_id in saved and r.table_locator is not None
        }
    )
    tables = {}
    questions = []
    for prior in candidates:
        locators = [by_id[eid] for eid in prior.get("evidence_ids", []) if eid in by_id]
        named = {n for loc in locators if loc for n in [loc.get("table_label")] if n}
        labels = table_labels(prior.get("question", ""))
        if named or labels:
            questions.append(prior.get("question", ""))
            rows = list(
                dict.fromkeys(loc["row_label"] for loc in locators if loc and loc.get("row_label"))
            )
            if len(rows) == 1:
                questions.append(rows[0])
        for name in named:
            for label in table_labels(name):
                tables[label] = name
        for label in labels:
            tables.setdefault(label, f"Table {label}")
    if len(tables) > 1:
        options = "、".join(sorted(tables.values()))
        return question, f"前文涉及 {options}。请指定要比较的表号或实验条件。"
    if tables:
        return " ".join([question, *questions, *tables.values()]), ""
    return question, ""


def select_table_refs(refs: list[EvidenceRef], question: str, limit: int = 20) -> list[EvidenceRef]:
    labels = set(table_labels(question))
    conditions = [
        en
        for zh, en in (
            ("验证", "validation"),
            ("测试", "test"),
            ("集成", "ensemble"),
            ("单模型", "single-model"),
        )
        if zh in question
    ]
    query = " ".join([question, *academic_terms(question), *conditions]).casefold()
    terms = set(re.findall(r"[a-z]+(?:[- ]?\d+)?|\d+(?:\.\d+)?", query))
    ranked = []
    for ref in refs:
        loc = ref.table_locator
        match = _LABEL.match(loc.table_label if loc else ref.quote)
        if labels and (not match or canonical_label(match[1]) not in labels):
            continue
        if not loc and not match:
            continue
        if loc and loc.precision == "page" and not loc.table_label and not labels:
            ranked.append((0, ref))
            continue
        haystack = table_evidence_text(ref).lower()
        score = sum(1 for t in terms if len(t) > 2 and t in haystack)
        if loc and loc.precision == "caption":
            score += 3
        if loc and loc.precision == "cell":
            row = re.sub(r"\s*\[[^]]*\]", "", loc.row_label).strip().lower()
            aliases = [row, *re.findall(r"\(([^()]*)\)", row)]
            if any(alias and alias in query for alias in aliases):
                score += 20
            if loc.value in query:
                score += 8
        if labels or score:
            ranked.append((score, ref))
    # Keep parameter conditions stated in the caption even for complex, nonnumeric tables.
    ranked.sort(key=lambda r: r[0], reverse=True)
    if not ranked:
        # A supplied image-only page is a useful unverified fallback. A scan
        # elsewhere in the document cannot stand in for a missing named table.
        if len({(r.document_version_id, r.page_index) for r in refs}) > 1:
            return []
        return [
            r
            for r in refs
            if r.table_locator
            and r.table_locator.precision == "page"
            and not r.table_locator.table_label
        ][:limit]
    return [ref for _, ref in ranked[:limit]]


def requested_example_sources(parsed: ParsedDocument, paper: str, query: str) -> list[EvidenceRef]:
    """Recover explicitly illustrated parameter values separately from experiment configurations."""
    from paper_assistant.research.source_sentences import sentence_ends

    requested = re.findall(r"([a-z][\w-]{0,15})\s*=\s*(\d+(?:\.\d+)?)", query, re.I)
    if not requested or not re.search(r"举例|所举|示例|例子|example|illustrat", query, re.I):
        return []
    refs = []
    for block in parsed.blocks:
        if block.kind in {"table", "caption", "figure"}:
            continue
        start = 0
        for end in [*sentence_ends(block.text), len(block.text)]:
            sentence = block.text[start:end]
            if (
                end > start
                and len(sentence) <= 2000
                and re.search(r"\be\.\s*g\.|for example|for instance|例如|比如", sentence, re.I)
            ) and any(
                re.search(
                    r"(?<![a-z])" + re.escape(key) + r"\s*=\s*" + re.escape(val) + r"(?!\d)",
                    sentence,
                    re.I,
                )
                for key, val in requested
            ):
                refs.append(
                    _ref(
                        paper,
                        parsed.document_version_id,
                        block,
                        start,
                        end,
                        support_status="supports",
                    )
                )
            start = end
    return refs[:4]

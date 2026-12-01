"""Cross-check the described table condition against the cell that supplied each value."""

from __future__ import annotations

import itertools
import re
from decimal import Decimal, InvalidOperation

from paper_assistant.research.source_sentences import normalize_decimal_spacing, sentence_ends
from paper_assistant.retrieval.academic_query import TABLE_LABEL, canonical_label, table_labels
from paper_assistant.schemas.evidence import Claim, EvidenceRef, KeyQuote

_NUMBER = re.compile(r"(?<![\d.])\d+(?:\.\d+)?(?![\d.])")
_PARAM = re.compile(r"(?<![A-Za-z])([A-Za-z][A-Za-z0-9_]{0,9})\s*=\s*(\d+(?:\.\d+)?)", re.I)
_PROTOCOLS = (
    ((r"validation|验证集", r"test set|\btest\b|测试集"), ("validation", "test")),
    (
        (r"single[- ]model|单模型|单个模型", r"ensemble|集成模型|模型集成"),
        ("single-model", "ensemble"),
    ),
)
_ALIAS = {"original": ["baseline", "原始", "基线"], "test": ["测试"], "validation": ["验证"]}
_UNITS = {
    "％": "%",
    "毫秒": "ms",
    "秒": "s",
    "seconds": "s",
    "second": "s",
    "毫米": "mm",
    "厘米": "cm",
}
_UNIT_SUFFIX = re.compile(
    r"\s*(%|％|毫秒|秒|毫米|厘米|(?:ms|s|seconds?|mm|cm|m/s|hz|khz|mhz|ghz|mb|gb|gflops|fps)(?![a-z]))",
    re.I,
)


def _fold(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold().replace("–", "-").replace("−", "-"))


def _row_name(row: str) -> str:
    return re.sub(r"\s*\[[^]]*\]|\s*\([^()]*\)", "", _fold(row)).strip()


def _row_names(row: str) -> set[str]:
    names = {_row_name(row)}
    # Papers commonly identify their method as "Ours (method name)" in a row
    # header. Only generic possessive labels make their parenthesis an alias;
    # other parentheses can be conditions such as "(test)" or "(ensemble)".
    if names.intersection({"ours", "our method", "our model", "proposed", "proposed method"}):
        names.update(
            part.strip() for part in re.findall(r"\(([^()]*)\)", _fold(row)) if part.strip()
        )
    return names


def _cell_value(ref: EvidenceRef) -> str:
    return re.sub(r"[%*†‡§]+$", "", ref.table_locator.value)


def _value_equals(ref: EvidenceRef, value: str) -> bool:
    native = _cell_value(ref)
    if native == value:
        return True
    try:
        return Decimal(native) == Decimal(value)
    except InvalidOperation:
        return False


def _within(parent: EvidenceRef, ref: EvidenceRef) -> bool:
    return (
        parent.document_version_id == ref.document_version_id
        and parent.block_id == ref.block_id
        and parent.start_char is not None
        and parent.end_char is not None
        and ref.start_char is not None
        and ref.end_char is not None
        and parent.start_char <= ref.start_char < ref.end_char <= parent.end_char
    )


def _nearest_name(text: str, position: int, names: set[str], *, adjacent: bool = False) -> set[str]:
    found = []
    for name in names:
        if not name:
            continue
        for word in [name, *_ALIAS.get(name, [])]:
            for m in re.finditer(re.escape(word), text):
                # A short family name such as ResNet must not swallow ResNet-152.
                if re.match(r"[-+a-z0-9]", text[m.end() :]) or re.search(
                    r"[-+a-z0-9]$", text[: m.start()]
                ):
                    continue
                if m.end() <= position:
                    gap = text[m.end() : position]
                    if adjacent and (len(gap) > 16 or _NUMBER.search(gap) or "→" in gap):
                        continue
                    found.append((position - m.end(), name))
    if not found:
        return set()
    best = min(dist for dist, _ in found)
    return {name for dist, name in found if dist == best}


def _matches_conditions(
    ref: EvidenceRef, sentence: str, position: int, family: list[EvidenceRef]
) -> bool:
    loc = ref.table_locator
    assert loc is not None
    row_names = {name for r in family for name in _row_names(r.table_locator.row_label)}
    named = _nearest_name(sentence, position, row_names)
    if not named:
        named = _nearest_name(sentence, len(sentence), row_names)
    if named and not named.intersection(_row_names(loc.row_label)):
        return False
    number = _NUMBER.match(sentence, position)
    unit = _UNIT_SUFFIX.match(sentence, number.end()) if number else None
    if (
        unit
        and loc.unit
        and _UNITS.get(unit[1], unit[1]) != _UNITS.get(_fold(loc.unit), _fold(loc.unit))
    ):
        return False
    column_names = {_fold(c) for r in family for c in r.table_locator.column_path}
    cols = _nearest_name(sentence, position, column_names, adjacent=True)
    if cols and not cols.intersection(_fold(c) for c in loc.column_path):
        return False
    labels = table_labels(sentence)
    if len(set(labels)) == 1 and table_labels(loc.table_label) != labels:
        return False
    caption = re.sub(r"\([^()]*\bexcept[^()]*\)", "", loc.caption, flags=re.I)
    metadata = _fold(" ".join([caption, loc.row_label, *loc.column_path]))
    for patterns, values in _PROTOCOLS:
        claimed = [v for p, v in zip(patterns, values, strict=True) if re.search(p, sentence, re.I)]
        note_values = [v for v in values if any(v in n.casefold() for n in loc.footnotes)]
        native = note_values or [v for v in values if v in metadata]
        if len(claimed) == 1 and native and claimed[0] not in native:
            return False
    return True


def _prose_cell(value: str, clause: str, original: list[EvidenceRef], cells: list[EvidenceRef]):
    """Join a prose measurement only when its own sentence establishes row and protocol."""
    if "." not in value:
        return None
    phrases = [p for p in re.split(r"[,，;；]", clause) if value in _NUMBER.findall(p)]
    if len(phrases) != 1:
        return None
    measured = phrases[0]
    matches = {}
    for ref in original:
        bounds = [0, *sentence_ends(ref.quote), len(ref.quote)]
        for start, end in itertools.pairwise(bounds):
            source = _fold(normalize_decimal_spacing(ref.quote[start:end]))
            if value not in _NUMBER.findall(source):
                continue
            for cell in cells:
                loc = cell.table_locator
                if (
                    cell.document_version_id != ref.document_version_id
                    or _cell_value(cell) != value
                ):
                    continue
                row = re.findall(r"[a-z]+|\d+", _row_name(loc.row_label))
                source_words = set(re.findall(r"[a-z]+|\d+", source))
                claim_words = set(re.findall(r"[a-z]+|\d+", measured))
                if not row or not set(row) <= source_words or not set(row) <= claim_words:
                    continue
                # Do not let a coincident number and model family jump between
                # an ensemble/test result and a single-model/validation result.
                scope = _fold(
                    re.sub(r"\([^()]*\bexcept[^()]*\)", "", loc.caption, flags=re.I)
                    + " "
                    + " ".join(loc.column_path)
                )
                protocol = [v for _, values in _PROTOCOLS for v in values if v in source]
                if not protocol or not all(v in scope for v in protocol):
                    continue
                header = " ".join(loc.column_path).casefold()
                metrics = re.findall(r"top[- ]?\d+|[a-z]+[0-9]+|[a-z]{3,}", header)
                metrics = [
                    metric
                    for metric in metrics
                    if metric not in {"err", "test", "validation", "single", "model"}
                ]
                if not any(metric in source and metric in measured for metric in metrics):
                    continue
                family = [
                    c
                    for c in cells
                    if c.document_version_id == cell.document_version_id
                    and c.table_locator.table_label == loc.table_label
                ]
                if _matches_conditions(cell, measured, measured.find(value), family):
                    matches[cell.evidence_id] = cell
    return next(iter(matches.values())) if len(matches) == 1 else None


def check_table_relations(
    text: str,
    cited: list[EvidenceRef],
    catalogue: list[EvidenceRef],
    question: str = "",
) -> tuple[bool, list[EvidenceRef]]:
    """Return independently verified native cells needed alongside ordinary source spans."""
    catalogues = {r.evidence_id: r for r in catalogue}
    cells = [r for r in catalogue if r.table_locator and r.table_locator.precision == "cell"]
    raw = [r for r in cited if r.table_locator is None]
    explicit = [r for r in cited if r.table_locator and r.table_locator.precision == "cell"]
    if any(catalogues.get(r.evidence_id) != r for r in explicit):
        return False, []
    relevant = [r for r in cells if any(_within(parent, r) for parent in raw)]
    extra: dict[str, EvidenceRef] = {}
    family_keys = {
        (r.document_version_id, r.table_locator.table_label) for r in [*explicit, *relevant]
    }
    names = {
        _row_name(r.table_locator.row_label)
        for r in cells
        if (r.document_version_id, r.table_locator.table_label) in family_keys
    }
    initial = {n for n in names if n and n in _fold(question)}
    subject = next(iter(initial)) if len(initial) == 1 else ""
    for clause in re.split(
        r"[。；;!?！？”]|(?<=[a-z%])\.\s+|\bwhereas\b|而(?:将|(?=.{0,8}(?:正文|测试|验证|模型)))|"
        r"[,，](?=\s*(?:并非|而非|不是|并不是|正文|文中|表\s*\d|table\s*\d|"
        r"该(?:单|结果|模型|数值)|此(?:单|结果|模型|数值)|优于|超过|which\s|this (?:result|model)))",
        _fold(text),
    ):
        if not clause.strip():
            continue
        # The stated subject carries into an explanatory sentence. A new model
        # explicitly named in that sentence still takes precedence.
        sentence = (subject + " " if subject else "") + clause
        labels = {
            canonical_label(m[1])
            for m in TABLE_LABEL.finditer(sentence)
            if not re.search(r"(?:并非|而非|不是|not(?: from| in)?)\s*$", sentence[: m.start()])
        }
        if labels:
            # A table caption can state an architecture-wide configuration (e.g. k).
            # A matching number in unrelated body prose cannot substitute for it.
            params = dict(_PARAM.findall(sentence))
            if params:
                for r in catalogue:
                    if (
                        r.table_locator and r.table_locator.precision != "caption"
                    ) or not r.quote.lower().startswith("table"):
                        continue
                    anchor = TABLE_LABEL.search(r.quote)
                    if (
                        anchor
                        and canonical_label(anchor[1]) in labels
                        and any(
                            k in params and params[k] != v
                            for k, v in _PARAM.findall(_fold(r.quote))
                        )
                    ):
                        return False, []
        for m in _NUMBER.finditer(sentence):
            value = m.group()
            candidates = [r for r in explicit if _value_equals(r, value)]
            if not candidates:
                candidates = [r for r in relevant if _value_equals(r, value)]
            if not candidates and labels and "." in value:
                candidates = [
                    r
                    for r in cells
                    if _value_equals(r, value)
                    and labels.intersection(table_labels(r.table_locator.table_label))
                ]
            if not candidates:
                prose = _prose_cell(value, sentence, raw, cells)
                if prose is not None:
                    extra[prose.evidence_id] = prose
                if (
                    explicit
                    and re.match(r"\s*[%％]", sentence[m.end() :])
                    and not any(
                        re.search(r"(?<![\d.])" + re.escape(value) + r"\s*[%％]", r.quote)
                        for r in raw
                    )
                ):
                    return False, []
                continue
            qualified = []
            for r in candidates:
                loc = r.table_locator
                family = [
                    item
                    for item in cells
                    if item.document_version_id == r.document_version_id
                    and item.table_locator.table_label == loc.table_label
                ]
                trial = sentence
                for patterns, _ in _PROTOCOLS:
                    if not any(re.search(p, trial, re.I) for p in patterns):
                        requested = [
                            match.group()
                            for p in patterns
                            if (match := re.search(p, question, re.I))
                        ]
                        if len(requested) == 1:
                            trial += " " + requested[0]
                if _matches_conditions(r, trial, m.start(), family):
                    qualified.append(r)
            if not qualified:
                return False, []
            if len(qualified) > 1 and not re.search(r"均|都|both|each", sentence, re.I):
                # A repeated number in a fused paragraph cannot identify a cell.
                return False, []
            extra.update((r.evidence_id, r) for r in qualified)
        named = _nearest_name(sentence, len(sentence), names)
        if len(named) == 1:
            subject = next(iter(named))
    return True, list(extra.values())


_POINT_VALUE = re.compile(
    r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:个?百分点|percentage[- ]points?|\bpp\b)", re.I
)
_POINT_REQUEST = re.compile(r"百分点|percentage[- ]points?|\bpp\b", re.I)


def _differences(refs: list[EvidenceRef]):
    """Only compare corresponding percentages in different columns of the same original row."""
    groups: dict[tuple, dict[tuple[str, ...], EvidenceRef]] = {}
    for ref in refs:
        loc = ref.table_locator
        if not loc or loc.precision != "cell" or loc.unit != "%" or not ref.bbox:
            continue
        key = (ref.document_version_id, ref.page_index, loc.table_label, loc.row_label)
        groups.setdefault(key, {})[tuple(loc.column_path)] = ref
    for pair in groups.values():
        if len(pair) != 2:
            continue
        left, right = sorted(pair.values(), key=lambda ref: ref.bbox.x0)
        if left.table_locator.column_path[:-1] != right.table_locator.column_path[:-1]:
            continue
        if left.table_locator.footnotes != right.table_locator.footnotes:
            continue
        try:
            delta = Decimal(_cell_value(left)) - Decimal(_cell_value(right))
        except InvalidOperation:
            continue
        yield left, right, delta


def verified_difference_numbers(text: str, refs: list[EvidenceRef]) -> set[str]:
    values = set()
    pairs = list(_differences(refs))
    for sentence in re.split(r"[。；;!?！？”]", _fold(text)):
        for m in _POINT_VALUE.finditer(sentence):
            candidates = pairs
            if len(pairs) > 1:
                candidates = [
                    pair for pair in pairs if _row_name(pair[0].table_locator.row_label) in sentence
                ]
            if len(candidates) != 1:
                continue
            _, _, signed = candidates[0]
            before = sentence[: m.start()]
            if re.search(r"上升|增加|提高|increase|rose|higher", before, re.I) and signed > 0:
                continue
            if re.search(r"下降|降低|减少|decreas|reduc|lower|fell", before, re.I) and signed < 0:
                continue
            if abs(signed) == Decimal(m[1]):
                values.add(m[1])
    return values


def requested_table_differences(
    question: str, claims: list[Claim], evidence: list[EvidenceRef]
) -> list[Claim]:
    if not _POINT_REQUEST.search(question):
        return []
    sources = {r.evidence_id: r for r in evidence}
    cited = [sources[eid] for c in claims for eid in c.evidence_ids if eid in sources]
    result = []
    for left, right, delta in _differences(cited):
        a, b = left.table_locator, right.table_locator
        ids = [left.evidence_id, right.evidence_id]
        if any(
            set(ids) <= set(c.evidence_ids) and verified_difference_numbers(c.text, [left, right])
            for c in claims
        ):
            continue
        value = format(abs(delta).normalize(), "f")
        row = re.sub(r"\s*\[\d+(?:,\s*\d+)*\]", "", a.row_label)
        if re.search(r"[\u3400-\u9fff]", question):
            direction = "下降" if delta >= 0 else "上升"
            text = f"{a.table_label} 的 {row} 行从 {a.column_path[-1]} 列到 {b.column_path[-1]} 列{direction}了 {value} 个百分点。"
        else:
            direction = "decreased" if delta >= 0 else "increased"
            text = f"In {a.table_label}, {row} {direction} by {value} percentage points from {a.column_path[-1]} to {b.column_path[-1]}."
        result.append(
            Claim(
                id=f"table-difference-{len(result) + 1}",
                text=text,
                kind="reported_fact",
                support_status="supported",
                evidence_ids=ids,
                key_quotes=[
                    KeyQuote(evidence_id=r.evidence_id, quote=r.quote, start_in_quote=0)
                    for r in (left, right)
                ],
            )
        )
    return result


def parameter_comparison(
    question: str, claims: list[Claim], evidence: list[EvidenceRef]
) -> list[Claim]:
    """Retain the two requested sources if synthesis omitted the directly stated prose example."""
    if not re.search(r"举例|所举|示例|例子|example|illustrat", question, re.I):
        return []
    labels = set(table_labels(question))
    requested = {(k.casefold(), v) for k, v in _PARAM.findall(question)}
    examples = {}
    for ref in evidence:
        if ref.table_locator or len(ref.quote) > 500:
            continue
        for key, value in requested:
            literal = re.search(
                r"(?:\be\.\s*g\.|for example|for instance|例如|比如)\s*[,，]?\s*"
                + re.escape(key)
                + r"\s*=\s*"
                + re.escape(value)
                + r"(?![\d.])",
                ref.quote,
                re.I,
            )
            if literal:
                examples[(key, value)] = ref
    if len(examples) != 1:
        return []
    (key, value), example = next(iter(examples.items()))
    captions = []
    for r in evidence:
        loc = r.table_locator
        if (
            r.document_version_id == example.document_version_id
            and loc
            and loc.precision == "caption"
        ):
            if not labels.intersection(table_labels(loc.table_label)):
                continue
            values = {v for k, v in _PARAM.findall(r.quote) if k.casefold() == key}
            if len(values) == 1:
                captions.append((r, next(iter(values))))
    if len(captions) != 1:
        return []
    cap, cap_value = captions[0]
    if any(example.evidence_id in c.evidence_ids for c in claims) and any(
        cap.evidence_id in c.evidence_ids for c in claims
    ):
        return []
    label = cap.table_locator.table_label
    if re.search(r"[\u3400-\u9fff]", question):
        text = (
            f"正文以 {key}={value} 举例，原句是“{example.quote.strip()}”。"
            f"{label} 的表注给出的实验设置为 {key}={cap_value}。这里的示例值和表中网络的实验设置描述的是不同情境。"
        )
    else:
        text = (
            f"The prose illustrates {key}={value}: “{example.quote.strip()}”. "
            f"The caption of {label} specifies {key}={cap_value} for the tabulated configuration."
        )
    return [
        Claim(
            id="table-example-comparison",
            text=text,
            kind="reported_fact",
            support_status="supported",
            evidence_ids=[example.evidence_id, cap.evidence_id],
            key_quotes=[
                KeyQuote(evidence_id=r.evidence_id, quote=r.quote, start_in_quote=0)
                for r in [example, cap]
            ],
        )
    ]

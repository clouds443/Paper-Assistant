"""Resolve the formula named by the reader against the original frozen PDF."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from paper_assistant.core.errors import AppError
from paper_assistant.documents.service import DocumentService
from paper_assistant.research.context import EvidenceContext
from paper_assistant.research.equation_sources import original_equation_sources
from paper_assistant.research.table_sources import table_evidence_text
from paper_assistant.schemas.documents import ParsedDocument
from paper_assistant.schemas.evidence import Claim, EvidenceRef

_CUE = re.compile(
    r"公式|方程|等式|算式|原式|上式|式中|式\s*[(\d]|\b(?:equations?|eqs?\.?|formulas?)\b", re.I
)
_LABEL = r"\d+(?:\.\d+)*[a-z]?"
_FIRST = re.compile(
    r"(?:公式|方程|等式|原式|式|\b(?:equations?|eqs?\.?|formulas?))\s*\(?\s*("
    + _LABEL
    + r")\s*\)?",
    re.I,
)
_NEXT = re.compile(
    r"\s*(?:、|,\s*(?:and\s+)?|和|与|及|以及|and|[-–—至到]|(?=\())\s*(?:式\s*)?\(?\s*("
    + _LABEL
    + r")\s*\)?",
    re.I,
)
_PAGE = re.compile(r"第\s*(\d+)\s*页|\bpage\s+(\d+)\b", re.I)
_FOLLOWUP = re.compile(
    r"其中|符号|变量|参数|为什么|如何理解|再解释|再讲|继续|补查|上面|刚才|这里|这个|它|那.{0,8}呢|"
    r"^\s*第\s*\d+\s*页|^\s*[\wα-ωΑ-Ω]+.{0,5}(?:呢|表示什么)|"
    r"\b(?:it|its|that term|this term|symbol|why|what about|page\s+\d+)\b",
    re.I,
)

EQUATION_GUIDANCE = (
    " The verified display expression is transcribed from the original PDF. Explain the operations and their "
    "mathematical purpose in plain language, citing that expression as an interpretation. Distinguish each "
    "symbol named in the authors' surrounding text and cite its original definition as a reported_fact. "
    "Cite both references if a claim needs the equation and the prose. A source describing a network or "
    "feature extractor does not by itself define every symbol. The equation number alone is never its content. "
    "Do not invent missing symbol definitions, numerical settings, or a derivation; flag any specifically "
    "requested detail that cannot be established. Any inferred role for a variable belongs in a separate "
    "interpretation, even when the premise about that variable is in the paper. "
    "Preserve mathematical symbols, subscripts and superscripts."
)

_INFERENCE = re.compile(r"因此|从而可以推|可推(?:知|断)|由此可|这意味着|"
                        r"\b(?:therefore|hence|we infer|this implies|this suggests)\b", re.I)


def mark_symbol_inferences(claims: list[Claim], evidence: list[EvidenceRef]) -> None:
    prose = {r.evidence_id for r in evidence if not r.equation_locator}
    for claim in claims:
        if (claim.kind == "reported_fact" and prose.intersection(claim.evidence_ids)
                and _INFERENCE.search(claim.text)):
            claim.kind = "interpretation"


def _labels(text: str) -> list[str]:
    labels = []
    for match in _FIRST.finditer(text):
        previous = match[1].lower()
        labels.append(previous)
        position = match.end()
        while following := _NEXT.match(text, position):
            current = following[1].lower()
            if (
                re.search(r"[-–—至到]", following[0])
                and previous.isdigit()
                and current.isdigit()
                and 0 < int(current) - int(previous) <= 16
            ):
                labels.extend(str(i) for i in range(int(previous) + 1, int(current)))
            labels.append(current)
            previous, position = current, following.end()
    return list(dict.fromkeys(labels))


@dataclass
class EquationRequest:
    labels: list[str]
    page: int | None = None
    pinned_ids: set[str] = field(default_factory=set)
    plural: bool = False
    selection_only: bool = False


def equation_request(question: str, accepted: dict[str, Any]) -> EquationRequest | None:
    turn = accepted.get("reader_turn") or {}
    text = unicodedata.normalize("NFKC", turn.get("question") or question)
    page_match = _PAGE.search(text)
    page = int(next(g for g in page_match.groups() if g)) - 1 if page_match else None
    current_position = bool(re.search(r"本页|当前页|选中|选区|this page|selected", text, re.I))
    if page is None and current_position:
        page = accepted.get("page_index")
    labels = _labels(text)
    pinned = {eid for eid in accepted.get("evidence_ids", []) if eid.startswith("eq:")}
    # A decision recheck is bound to that decision's versioned evidence.
    if pinned and accepted.get("decision_id"):
        return EquationRequest(labels, page, pinned)
    history = turn.get("history") or []
    if (
        not labels
        and not current_position
        and history
        and (_CUE.search(text) or _FOLLOWUP.search(text))
    ):
        last = history[-1]
        prior = unicodedata.normalize("NFKC", last["question"])
        ids = {eid for eid in last.get("evidence_ids", []) if eid.startswith("eq:")}
        if ids or _CUE.search(prior):
            if not _CUE.search(text) and re.search(
                r"表格|表\s*\d|图\s*\d|\b(?:table|figure)\b", text, re.I
            ):
                return None
            if next_label := re.search(r"\((" + _LABEL + r")\)", text, re.I):
                return EquationRequest([next_label[1].lower()], page)
            return EquationRequest(_labels(prior), page, ids)
    if _CUE.search(text):
        return EquationRequest(
            labels,
            page,
            selection_only=bool(re.search(r"选中|选区|selected", text, re.I)),
            plural=bool(
                re.search(
                    r"所有|全部|几个|[两二三四五六七八九十\d]+个|各个|\b(?:all|equations|formulas)\b",
                    text,
                    re.I,
                )
            ),
        )
    return None


def _reader_selection(ref: EvidenceRef, accepted: dict[str, Any]) -> bool:
    if ref.page_index != accepted.get("page_index") or ref.document_version_id != accepted.get(
        "document_version_id"
    ):
        return False
    rect = accepted.get("source_bbox")
    box = ref.bbox
    if not rect:
        return ref.block_id == accepted.get("block_id")
    return bool(
        box
        and box.x0 < rect["x1"]
        and rect["x0"] < box.x1
        and box.y0 < rect["y1"]
        and rect["y0"] < box.y1
    )


def _choose(
    refs: list[EvidenceRef], request: EquationRequest, accepted: dict[str, Any]
) -> list[EvidenceRef]:
    if request.page is not None:
        refs = [r for r in refs if r.page_index == request.page]
    if request.pinned_ids and accepted.get("decision_id"):
        return [r for r in refs if r.evidence_id in request.pinned_ids]
    selected = [r for r in refs if _reader_selection(r, accepted)]
    if selected or request.selection_only:
        return selected
    if request.page is None and request.pinned_ids:
        # A stale or unavailable parent may not be replaced by the same number on a different page.
        return [r for r in refs if r.evidence_id in request.pinned_ids]
    if request.page is None and accepted.get("page_index") is not None:
        on_page = [
            r
            for r in refs
            if r.page_index == accepted["page_index"]
            and r.document_version_id == accepted.get("document_version_id")
        ]
        if on_page or not request.labels:
            return on_page
    return refs


def _nearby_sources(ref: EvidenceRef, parsed: ParsedDocument) -> list[EvidenceRef]:
    assert ref.equation_locator is not None and ref.page_index is not None
    result = []
    for block_id in ref.equation_locator.context_block_ids:
        block = parsed.block(block_id)
        if block is None or block.kind not in {"text", "caption", "list"} or not block.text.strip():
            continue
        # Keep the end adjacent to the formula when the preceding block is unusually long.
        precedes = block.page_index < ref.page_index or (
            block.page_index == ref.page_index
            and ref.bbox is not None
            and block.bbox.y1 <= ref.bbox.y0
        )
        start = max(0, len(block.text) - 2000) if precedes else 0
        end = min(len(block.text), start + 2000)
        result.append(
            EvidenceRef(
                evidence_id=f"{ref.document_version_id}:{block_id}:{start}-{end}",
                source_id=ref.source_id,
                document_version_id=ref.document_version_id,
                source_level="full_text",
                page_index=block.page_index,
                block_id=block_id,
                start_char=start,
                end_char=end,
                quote=block.text[start:end],
                support_status="supports",
            )
        )
    return result


def equation_context(
    documents: DocumentService | None,
    allowed: dict[str, str],
    request: EquationRequest,
    accepted: dict[str, Any],
    context: EvidenceContext,
) -> list[str]:
    catalogue = []
    parsed_by_version = {}
    if documents:
        for version, paper in allowed.items():
            try:
                parsed = documents.get_parsed_document(paper, version)
            except AppError:
                continue
            if parsed.document_version_id == version:
                parsed_by_version[version] = parsed
                catalogue.extend(original_equation_sources(documents, parsed, paper))
    selected = []
    missing = []
    for label in request.labels or [""]:
        candidates = _choose(
            [
                r
                for r in catalogue
                if r.equation_locator and (not label or r.equation_locator.label == label)
            ],
            request,
            accepted,
        )
        name = f"公式（{label}）" if label else "公式"
        if not candidates:
            missing.append(
                f"未能在所指位置核实{name}的原式，符号和结构待核实。请对照 PDF 原页，或选中原式后再问。"
            )
        elif len(candidates) > 1 and (
            label or not request.plural or len({r.page_index for r in candidates}) > 1
        ):
            pages = "、".join(
                str(i + 1)
                for i in sorted({r.page_index for r in candidates if r.page_index is not None})
            )
            missing.append(f"{name}有多个候选位置（PDF 第 {pages} 页），请选择具体页码或原式区域。")
        else:
            selected.extend(candidates)
    replay = bool(accepted.get("_answer_replay"))
    replay_refs = context.by_id() if replay else {}
    refs = {}
    for ref in selected:
        assert (
            ref.equation_locator is not None
            and ref.page_index is not None
            and ref.document_version_id
        )
        if replay and ref != replay_refs.get(ref.evidence_id):
            missing.append("无法从此轮已冻结的证据中重新核实原式。")
            continue
        refs[ref.evidence_id] = ref
        if ref.equation_locator.precision == "region":
            missing.append(
                f"已定位第 {ref.page_index + 1} 页公式（{ref.equation_locator.label}）的原式区域，"
                "符号及上下标尚待对照原式裁图核实。"
            )
        if replay:
            nearby = [
                r
                for r in replay_refs.values()
                if r.document_version_id == ref.document_version_id
                and not r.equation_locator
                and r.block_id in ref.equation_locator.context_block_ids
            ]
        else:
            nearby = _nearby_sources(ref, parsed_by_version[ref.document_version_id])
        refs.update((r.evidence_id, r) for r in nearby)
    context.evidence = list(refs.values())
    context.lines = [
        f"[{r.evidence_id}] page={r.page_index + 1}\n{qa_evidence_text(r)}"
        for r in refs.values()
        if r.support_status == "supports" and r.page_index is not None
    ]
    context.insufficient = not context.lines
    context.lines[:0] = region_notices(context.evidence)
    context.source_ids = list(refs)
    context.reviewed_source_ids = list(refs)
    context.version_ids = {r.document_version_id for r in refs.values() if r.document_version_id}
    return missing


def region_notices(evidence: list[EvidenceRef]) -> list[str]:
    return [
        f"Equation ({r.equation_locator.label}) was not transcribed. Its image is viewable. "
        "Only explain what the cited surrounding prose confirms. Do not reconstruct the expression."
        for r in evidence if r.equation_locator and r.equation_locator.precision == "region"
    ]


def qa_evidence_text(ref: EvidenceRef) -> str:
    if loc := ref.equation_locator:
        if loc.precision == "expression":
            return f"Verified original equation ({loc.label}), LaTeX: {loc.latex}"
        return f"Equation ({loc.label}): original region only; symbols unverified."
    return table_evidence_text(ref)


def link_equation_context(claims: list[Claim], evidence: list[EvidenceRef]) -> None:
    """Retain the original display alongside its independently validated prose definition."""
    refs = {r.evidence_id: r for r in evidence}
    equations = [r for r in evidence if r.equation_locator and r.support_status == "supports"]
    for claim in claims:
        cited = [refs[eid] for eid in claim.evidence_ids]
        if any(r.equation_locator for r in cited):
            continue
        matching = [
            r
            for r in equations
            if r.equation_locator
            and all(
                s.document_version_id == r.document_version_id
                and s.block_id in r.equation_locator.context_block_ids
                for s in cited
            )
        ]
        if len(matching) == 1 and cited:
            claim.evidence_ids.append(matching[0].evidence_id)

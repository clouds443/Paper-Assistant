"""Turn a retrieval bundle into prompt-ready evidence context.

The context is deliberately explicit: each line starts with the evidence id the
model is allowed to cite, followed by page and a bounded quote. The model never
sees a document it may cite by any other identifier.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import pairwise
from typing import Any

from paper_assistant.core.errors import AppError
from paper_assistant.documents.service import DocumentService
from paper_assistant.research.source_sentences import normalize_decimal_spacing, sentence_ends
from paper_assistant.retrieval.index_service import IndexNotReadyError
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.documents import ParsedDocument
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.retrieval import EvidenceBundle

MAX_QUOTE_CHARS = 1200
MAX_CONTEXT_CHARS = 24_000

# Common cross-language scholarly terms. Retrieval still selects the documents;
# these cues rank text within the retrieved texts without encoding any paper's answers.
_TOPIC_CUES = (
    (("结尾", "结论", "conclusion"), "conclusion conclusions"),
    (("局限", "限制", "limitation"), "limitation limitations limited relies despite future"),
    (("附录", "appendix"), "appendix"),
    (("推理", "inference"), "inference infer"),
    (("频率", "间隔", "frequency", "interval"), "frequency interval every seconds hz"),
    (("执行", "动作"), "execute executing action actions"),
    (("表", "table"), "table"),
    (("实验", "验证"), "experiments evaluated evaluation validation"),
    (("实机", "实体", "实地", "实物", "现实环境", "真实环境", "real-world", "field trial"),
     "physical experimental real robot deployment field trial simulation results"),
    (("仿真", "模拟环境", "simulation"), "simulation simulated virtual environment results"),
    (
        ("置信", "样本量", "试验次数", "confidence", "sample size"),
        "confidence interval sample size trials episodes averaged evaluations",
    ),
    (("硬件", "计时", "耗时"), "hardware latency timing computation"),
)
_WORDS = re.compile(r"[a-z]+|\d+(?:\.\d+)?|[\u4e00-\u9fff]", re.I)
_STOP = {
    "a",
    "an",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "how",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "paper",
    "that",
    "the",
    "this",
    "to",
    "what",
    "which",
    "with",
}


def _terms(query: str) -> set[str]:
    query = query.casefold()
    extra = " ".join(words for cues, words in _TOPIC_CUES if any(c in query for c in cues))
    return set(_WORDS.findall(normalize_decimal_spacing(query) + " " + extra)) - _STOP


def subspan(ref: EvidenceRef, start: int, end: int) -> EvidenceRef:
    """Derive a canonical child locator only within a canonical original-text span."""
    if ref.table_locator or ref.equation_locator:
        # Splitting an atomic located value or caption loses its checked geometry.
        return ref
    offset = ref.start_char
    if (
        offset is None
        or ref.end_char != offset + len(ref.quote)
        or ref.evidence_id != f"{ref.document_version_id}:{ref.block_id}:{offset}-{ref.end_char}"
        or not 0 <= start < end <= len(ref.quote)
    ):
        return ref
    return ref.model_copy(
        update={
            "evidence_id": f"{ref.document_version_id}:{ref.block_id}:{offset + start}-{offset + end}",
            "start_char": offset + start,
            "end_char": offset + end,
            "quote": ref.quote[start:end],
        }
    )


def _sentence_window(ref: EvidenceRef, terms: set[str], seen: list[tuple[int, int]]) -> EvidenceRef:
    if len(ref.quote) <= MAX_QUOTE_CHARS:
        return ref
    # An in-word point (including a decimal) does not end a sentence.
    ends = sentence_ends(ref.quote)
    bounds = sorted({0, *ends, len(ref.quote)})
    sentences = list(pairwise(bounds))
    scores = [len(terms & set(_WORDS.findall(normalize_decimal_spacing(ref.quote[a:b]).casefold()))) for a, b in sentences]
    # Revisit equally relevant sentences outside the last prompt before repeating it.
    offset = ref.start_char or 0
    unseen = [
        not any(
            left <= offset + a + len(ref.quote[a:b]) - len(ref.quote[a:b].lstrip())
            and offset + b <= right
            for left, right in seen
        )
        for a, b in sentences
    ]
    pivot = max(range(len(scores)), key=lambda i: (scores[i], unseen[i], i))
    lo = hi = pivot
    while lo or hi + 1 < len(sentences):
        candidates = []
        if lo and sentences[hi][1] - sentences[lo - 1][0] <= MAX_QUOTE_CHARS:
            candidates.append((scores[lo - 1], -abs(pivot - lo + 1), lo - 1, hi))
        if hi + 1 < len(sentences) and sentences[hi + 1][1] - sentences[lo][0] <= MAX_QUOTE_CHARS:
            candidates.append((scores[hi + 1], -abs(hi + 1 - pivot), lo, hi + 1))
        if not candidates:
            break
        _, _, lo, hi = max(candidates)
    start, end = sentences[lo][0], sentences[hi][1]
    while start < end and ref.quote[start].isspace():
        start += 1
    return subspan(ref, start, end)


@dataclass
class EvidenceContext:
    evidence: list[EvidenceRef] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    snapshot_id: str | None = None
    version_ids: set[str] = field(default_factory=set)
    insufficient: bool = True
    warnings: list[str] = field(default_factory=list)
    source_ids: list[str] = field(default_factory=list)
    reviewed_source_ids: list[str] = field(default_factory=list)

    def prompt_block(self) -> str:
        return "\n".join(self.lines)

    def by_id(self) -> dict[str, EvidenceRef]:
        return {item.evidence_id: item for item in self.evidence}


def build_context(
    bundle: EvidenceBundle,
    selected: tuple[EvidenceRef, ...] = (),
    recalled: tuple[EvidenceRef, ...] = (),
    *,
    question: str | None = None,
    reopened: tuple[EvidenceRef, ...] = (),
    previously_shown: list[str] | None = None,
    section_ids: tuple[str, ...] = (),
) -> EvidenceContext:
    context = EvidenceContext(
        snapshot_id=bundle.corpus_snapshot_id,
        insufficient=not (selected or recalled or reopened)
        and (bundle.insufficient or not bundle.chunks),
        warnings=list(bundle.warnings),
    )
    terms = _terms(question if question is not None else bundle.query)
    sources = [
        (selected, "所选原文", True),
        (recalled, "此前核对的原文", False),
        *((tuple(c.evidence), c.section_path, False) for c in bundle.chunks),
        (reopened, "本轮查阅的原文", False),
    ]
    candidates = {}
    reopened_ids = {r.evidence_id for r in reopened}
    seen_ranges: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for locator in previously_shown or ():
        match = re.fullmatch(r"([^:]+):([^:]+):(\d+)-(\d+)", locator)
        if match:
            seen_ranges.setdefault((match[1], match[2]), []).append((int(match[3]), int(match[4])))
    for references, section, pinned in sources:
        for ref in references:
            if ref.evidence_id in candidates:
                continue
            seen = seen_ranges.get((ref.document_version_id or "", ref.block_id or ""), [])
            shown = ref if pinned else _sentence_window(ref, terms, seen)
            score = len(terms & set(_WORDS.findall(normalize_decimal_spacing(shown.quote).casefold())))
            section_score = len(terms & set(_WORDS.findall(section.casefold())))
            already_shown = any(
                shown.start_char is not None
                and shown.end_char is not None
                and left <= shown.start_char
                and shown.end_char <= right
                for left, right in seen
            )
            candidates[ref.evidence_id] = (
                (pinned, ref.evidence_id in section_ids, score, section_score, not already_shown),
                shown,
                section,
            )
    context.source_ids = list(candidates)
    used_chars = 0
    truncated = False
    for original, (_, ref, section) in sorted(
        candidates.items(), key=lambda pair: pair[1][0], reverse=True
    ):
        line = (
            f"[{ref.evidence_id}] paper={ref.source_id} page={ref.page_index} "
            f"section={section or '-'}\n{ref.quote}"
        )
        if used_chars + len(line) + bool(context.lines) > MAX_CONTEXT_CHARS:
            truncated = True
            continue
        used_chars += len(line) + bool(context.lines)
        context.lines.append(line)
        context.evidence.append(ref)
        if original in reopened_ids:
            context.reviewed_source_ids.append(ref.evidence_id)
        if ref.document_version_id:
            context.version_ids.add(ref.document_version_id)
    if truncated:
        context.warnings.append("evidence context truncated to fit the prompt budget")
    if not context.lines:
        context.insufficient = True
        context.warnings.append("no evidence was retrieved for this scope")
    return context


def _requested_section_ids(document: ParsedDocument, question: str) -> list[str]:
    """Find a reader-named section in the frozen PDF, even when the semantic hit is the abstract."""
    wanted = set()
    if re.search(r"附录|appendi(?:x|ces)", question, re.I):
        wanted.add("appendix")
    if re.search(r"结尾|结论[章节部]|结论中|concluding|conclusions? section", question, re.I):
        wanted.add("conclusion")
    compare_settings = re.search(
        r"仿真|模拟环境|实机|实地|实物|实体.{0,9}(?:机器|设备)|真实环境|现实环境|"
        r"simulat\w*|real[- ](?:world|robot)|physical (?:tests?|experiments?)|field trials?",
        question, re.I,
    )
    if not wanted and not compare_settings:
        return []

    # Some PDF headings are split by small caps, or misclassified as body paragraphs.
    section_pattern = re.compile(
        r"^(?:(?:[ivxlcdm]+|\d+)[.、])?"
        r"(?P<section>conclusions?|结论|总结|appendix|appendices|附录|references|参考文献)"
        r"(?:[a-z\d]?|[:：.、].{0,80})$",
        re.I,
    )
    active = ""
    terms = _terms(question)
    ranked = []
    # Keep direct descriptions of both settings. An introductory statement about
    # validation can otherwise outrank the actual field-test caption or methods.
    experimental: dict[str, list[tuple[int, str, str]]] = {"field": [], "simulation": []}
    setting_patterns = {
        "field": r"real[- ](?:world|robot)|physical (?:tests?|experiments?|trials?)|field trials?|实地|实机|实物",
        "simulation": r"simulat\w*|virtual environment|仿真|模拟环境",
    }
    for block in document.blocks:
        heading = (
            section_pattern.fullmatch("".join(block.text.split()))
            if len(block.text) < 120
            else None
        )
        if heading:
            name = heading["section"].casefold()
            active = (
                "appendix"
                if name in {"appendix", "appendices", "附录"}
                else "conclusion"
                if name in {"conclusion", "conclusions", "结论", "总结"}
                else ""
            )
            continue
        path = "".join("".join(block.section_path).lower().split())
        in_section = (
            active in wanted
            or ("conclusion" in wanted and any(s in path for s in ("conclusion", "结论", "总结")))
            or ("appendix" in wanted and any(s in path for s in ("appendix", "appendices", "附录")))
        )
        results_section = bool(re.search(r"experiment|result|evaluation|method|实验|结果|方法", path))
        display = block.kind in {"table", "caption"}
        search_settings = compare_settings and (results_section or display)
        if (not in_section and not search_settings) or len(block.text.strip()) < 24:
            continue
        start = 0
        while start < len(block.text):
            end = min(start + 2000, len(block.text))
            if end < len(block.text):
                cut = max(
                    block.text.rfind(mark, start + 1000, end) for mark in (". ", "。", "\n", " ")
                )
                if cut >= 0:
                    end = cut + 1
            passage = block.text[start:end]
            score = len(terms & set(_WORDS.findall(passage.casefold())))
            locator = f"{document.document_version_id}:{block.block_id}:{start}-{end}"
            if in_section:
                ranked.append((score, locator))
            if search_settings:
                for setting, pattern in setting_patterns.items():
                    if re.search(pattern, passage, re.I):
                        experimental[setting].append((score, locator, block.kind))
            start = end
    result = [eid for _, eid in sorted(ranked, key=lambda item: item[0], reverse=True)[:4]]
    for candidates in experimental.values():
        candidates.sort(key=lambda candidate: candidate[0], reverse=True)
        # A dense extracted table must not displace the actual field-test figure caption.
        result.extend([eid for _, eid, kind in candidates if kind not in {"caption", "table"}][:3])
        for display_kind in ("caption", "table"):
            result.extend([eid for _, eid, kind in candidates if kind == display_kind][:1])
    return list(dict.fromkeys(result))


def _reopen_sources(
    ids: list[str],
    allowed: dict[str, str],
    documents: DocumentService,
    section_query: str = "",
) -> tuple[tuple[EvidenceRef, ...], tuple[str, ...]]:
    """Read frozen native blocks once per version, including spans omitted from earlier prompts."""
    parsed = {}
    result = []
    section_ids = []
    referenced = {eid.partition(":")[0] for eid in ids}
    for version, paper in allowed.items():
        if not section_query and version not in referenced:
            continue
        try:
            source = documents.get_parsed_document(paper, version)
        except AppError:
            continue
        if source.document_version_id == version:
            parsed[version] = source
            section_ids.extend(_requested_section_ids(source, section_query))
    for eid in dict.fromkeys([*ids, *section_ids]):
        if eid.startswith("eq:"):
            parts = eid.split(":")
            if len(parts) == 4 and parts[1] in allowed:
                try:
                    ref = documents.get_evidence_by_id(eid)
                except AppError:
                    continue
                if (ref.evidence_id == eid and ref.document_version_id == parts[1]
                        and ref.source_id == allowed[parts[1]] and ref.equation_locator):
                    result.append(ref)
            continue
        match = re.fullmatch(r"([^:]+):([^:]+):(\d+)-(\d+)", eid)
        if not match or match[1] not in parsed:
            continue
        version, block_id = match[1], match[2]
        source = parsed[version]
        block = source.block(block_id)
        start, end = int(match[3]), int(match[4])
        if block is None or not 0 <= start < end <= len(block.text) or end - start > 2000:
            continue
        result.append(
            EvidenceRef(
                evidence_id=eid,
                source_id=allowed[version],
                source_level="full_text",
                document_version_id=version,
                block_id=block_id,
                page_index=block.page_index,
                start_char=start,
                end_char=end,
                quote=block.text[start:end],
                support_status="supports",
            )
        )
    return tuple(result), tuple(section_ids)


def reopen_source_spans(
    ids: list[str], allowed: dict[str, str], documents: DocumentService | None,
) -> tuple[EvidenceRef, ...]:
    """Resolve only the supplied locators against their frozen native version."""
    return _reopen_sources(ids, allowed, documents)[0] if documents else ()


def replay_digest(ref: EvidenceRef) -> str:
    # An equation's short anchor can stay identical when the transcription or region changes.
    text = ref.model_dump_json() if ref.equation_locator else ref.quote
    return sha256(text.encode()).hexdigest()


def reader_dialogue(accepted: dict[str, Any] | None, query: str) -> str:
    """Supply the original question and the bounded dialogue separately from source evidence."""
    turn = (accepted or {}).get("reader_turn") or {}
    if not turn:
        return ""
    text = ""
    if turn["question"] != query:
        text += "\nCurrent reader question: " + json.dumps(turn["question"], ensure_ascii=False)
    if turn["history"]:
        text += "\nPrior dialogue for resolving references only (not evidence): " + json.dumps(
            turn["history"],
            ensure_ascii=False,
        )
    return text


def research_evidence(
    retrieval: RetrievalService,
    query: str,
    project_id: str,
    paper_ids: list[str] | None,
    *,
    top_k: int,
    token_budget: int | None,
    accepted: dict[str, Any],
    documents: DocumentService | None = None,
    review: bool = False,
) -> tuple[EvidenceContext, dict[str, str]]:
    """Search frozen versions and carry the selected source spans into the actual tool call."""
    versions = [
        p["document_version_id"]
        for p in accepted["papers"]
        if not paper_ids or p["paper_id"] in paper_ids
    ]
    allowed = retrieval.allowed_versions(project_id, paper_ids, versions)

    replay = accepted.get("_answer_replay")
    if replay is not None:
        refs = reopen_source_spans(replay["evidence_ids"], allowed, documents)
        verified = [ref for ref in refs if
                    replay_digest(ref) == replay["hashes"].get(ref.evidence_id)]
        return EvidenceContext(
            evidence=verified, lines=[f"[{r.evidence_id}] {r.quote}" for r in verified],
            snapshot_id=replay["snapshot_id"], version_ids=set(allowed), insufficient=not verified,
            source_ids=[r.evidence_id for r in verified],
        ), allowed

    def scoped_refs(items: list[dict[str, Any]]) -> tuple[EvidenceRef, ...]:
        return tuple(
            ref
            for raw in items
            if (ref := EvidenceRef.model_validate(raw)).document_version_id in allowed
            and allowed[ref.document_version_id] == ref.source_id
        )

    selected = scoped_refs(accepted["evidence"])
    recalled = scoped_refs(accepted.get("history_evidence", []))
    turn = accepted.get("reader_turn") or {}
    focus = query + "\n" + (turn.get("question") or "")
    if turn:
        # Keep the newest antecedents first in short embedding inputs. The search uses text,
        # never run IDs or a cached answer as an index document.
        cues = [turn["question"][:800]] if turn["question"] != query else []
        for item in reversed(turn["history"]):
            cues.extend(
                item[key][:240] for key in ("question", "conclusion", "limitation") if item[key]
            )
        cues.extend(ref.quote[:120] for ref in recalled[:3])
        terminology = " ".join(
            words for keys, words in _TOPIC_CUES if any(k in focus.casefold() for k in keys)
        )
        query = "\n".join([query, terminology, *cues])
    try:
        bundle = retrieval.search(
            query,
            project_id=project_id,
            paper_ids=paper_ids,
            top_k=top_k,
            token_budget=token_budget,
            document_version_ids=versions,
        )
    except IndexNotReadyError:
        bundle = EvidenceBundle(
            query=query,
            chunks=[],
            total_tokens=0,
            insufficient=True,
            warnings=["项目检索索引尚未就绪，本次仅可核对已选择的原文。"],
        )
    reopened: tuple[EvidenceRef, ...] = ()
    section_ids: tuple[str, ...] = ()
    if review and documents is not None:
        ids = [
            *accepted.get("review_source_ids", []),
            *(r.evidence_id for r in (*selected, *recalled)),
            *(r.evidence_id for c in bundle.chunks for r in c.evidence),
        ]
        section_query = turn.get("question", "") if bundle.chunks else ""
        reopened, section_ids = _reopen_sources(ids, allowed, documents, section_query)
        fresh = {r.evidence_id: r for r in reopened}
        # Only reopened text may enter a source review. Keep the original section labels.
        selected = tuple(fresh[r.evidence_id] for r in selected if r.evidence_id in fresh)
        recalled = tuple(fresh[r.evidence_id] for r in recalled if r.evidence_id in fresh)
        bundle = bundle.model_copy(
            update={
                "chunks": [
                    c.model_copy(
                        update={
                            "evidence": [
                                fresh[r.evidence_id] for r in c.evidence if r.evidence_id in fresh
                            ]
                        }
                    )
                    for c in bundle.chunks
                ]
            }
        )
    return build_context(
        bundle,
        selected,
        recalled,
        question=focus,
        reopened=reopened,
        section_ids=section_ids,
        previously_shown=accepted.get("shown_source_ids"),
    ), allowed

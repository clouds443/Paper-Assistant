"""Grounded question answering and section-by-section deep reading."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import Field

from paper_assistant.core.logging import get_logger
from paper_assistant.documents.service import DocumentService
from paper_assistant.providers.protocols import (
    GenerationBudget,
    LLMProvider,
    ModelMessage,
    ModelResponse,
    OutputValidationError,
    ProviderError,
    ReaderJSONFormatError,
    UnsupportedCapabilityError,
)
from paper_assistant.providers.request_budget import (
    RequestBudgetExceeded,
    RequestBudgetScope,
    request_budget_scope,
    supports_request_budget,
)
from paper_assistant.research.answer_failure import ReaderAnswerFormatError
from paper_assistant.research.citations import CitationService, _numbers, filter_supported_claims
from paper_assistant.research.context import (
    EvidenceContext,
    build_context,
    reader_dialogue,
    research_evidence,
    subspan,
)
from paper_assistant.research.equation_qa import (
    EQUATION_GUIDANCE,
    equation_context,
    equation_request,
    link_equation_context,
    mark_symbol_inferences,
    qa_evidence_text,
)
from paper_assistant.research.gap_checks import recheck_sources, supported_gap_checks
from paper_assistant.research.presentation import INSUFFICIENT_TEXT, claim_paragraphs, render_claims
from paper_assistant.research.reader_output import CompactAnswer, CompactSources
from paper_assistant.research.table_claims import parameter_comparison, requested_table_differences
from paper_assistant.research.table_sources import (
    original_table_sources,
    requested_example_sources,
    resolve_table_query,
    select_table_refs,
    table_evidence_text,
)
from paper_assistant.retrieval.academic_query import (
    comparison_question,
    table_labels,
    table_question,
)
from paper_assistant.retrieval.index_service import IndexNotReadyError
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.documents import ParsedBlock, ParsedDocument
from paper_assistant.schemas.evidence import Claim, EvidenceExcerpt, EvidenceRef, KeyQuote
from paper_assistant.schemas.research import (
    GapCheck,
    GroundedAnswer,
    PaperAnalysis,
    ReadingCoverage,
)

logger = get_logger(__name__)

INSUFFICIENT_ANSWER = INSUFFICIENT_TEXT


class ClaimDraft(Contract):
    text: str = Field(min_length=1, max_length=2000)
    kind: Literal["reported_fact", "interpretation", "hypothesis"] = "reported_fact"
    evidence_ids: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    # E04: schema-enforced scope beats a prompt reminder (a prompt-only A/B cut claims 11→4).
    scope: str = Field(default="", max_length=300)


class ExcerptDraft(EvidenceExcerpt):
    # A unique verbatim excerpt can be resolved without a model-counted offset.
    start_in_quote: int | None = Field(default=None, ge=0)


class ReadingClaimDraft(ClaimDraft):
    key_quotes: list[ExcerptDraft] = Field(default_factory=list)


class AnswerDraft(Contract):
    answer: str = Field(min_length=1, max_length=8000)
    claims: list[ReadingClaimDraft] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    checks: list[GapCheck] = Field(default_factory=list, max_length=4)


class SectionFinding(Contract):
    section_path: str = Field(min_length=1, max_length=500)
    summary: str = Field(min_length=1, max_length=2000)
    findings: list[ReadingClaimDraft] = Field(default_factory=list)


class DeepReadDraft(Contract):
    summary: str = Field(min_length=1, max_length=8000)
    research_question: str | None = Field(default=None, max_length=2000)
    contributions: list[ReadingClaimDraft] = Field(default_factory=list)
    method_components: list[ReadingClaimDraft] = Field(default_factory=list)
    experimental_findings: list[ReadingClaimDraft] = Field(default_factory=list)
    author_limitations: list[ReadingClaimDraft] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


@dataclass
class ReadingOptions:
    language: str = "zh-CN"
    max_sections: int = 12
    # Source-selection estimate, not a hard cap on billed input tokens (prompts,
    # synthesis and repairs also consume tokens). None leaves source selection uncapped.
    input_token_budget: int | None = None
    max_llm_calls: int | None = None
    # Real papers have sections with far more blocks than synthetic fixtures. Extracting
    # them in one call produced JSON that was cut off mid-string (observed live at char
    # 2769 / 6069 / 6756 for 800 / 2000 / 4000 output tokens), so evidence is batched.
    evidence_batch_size: int = 6
    budget: GenerationBudget = field(
        default_factory=lambda: GenerationBudget(max_output_tokens=2000, max_repairs=1)
    )
    reader_dialogue: str = ""
    reading_mode: Literal["quick", "full_document"] = "quick"

    def __post_init__(self) -> None:
        for name in ("input_token_budget", "max_llm_calls"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError(f"{name} must be a nonnegative integer or None")
        for name in ("max_sections", "evidence_batch_size"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")


class ReadingService:
    def __init__(
        self,
        retrieval: RetrievalService,
        provider: LLMProvider,
        *,
        citations: CitationService | None = None,
        documents: DocumentService | None = None,
    ) -> None:
        self._retrieval = retrieval
        self._provider = provider
        self._documents = documents
        self._citations = citations or CitationService(documents)

    def _table_sources(self, parsed: ParsedDocument, paper_id: str) -> list[EvidenceRef]:
        return original_table_sources(self._documents, parsed, paper_id)

    # --- grounded QA ------------------------------------------------------
    def answer(
        self,
        question: str,
        *,
        project_id: str,
        paper_ids: list[str] | None,
        top_k: int = 8,
        token_budget: int | None = None,
        research_context: dict[str, Any] | None = None,
        research_gaps: list[str] | None = None,
    ) -> GroundedAnswer:
        accepted = research_context or {}
        focus = accepted.get("reader_turn") or {}
        current = focus.get("question") or question
        equation = equation_request(question, accepted)
        query = current
        # Keep a planner's more specific search only when it cannot override an
        # explicit reader locator or inherited table.
        if not table_labels(current) and question != current:
            query += "\n" + question
        issue = focus.get("clarification")
        if issue:
            return GroundedAnswer(
                question=question, answer=issue, missing_information=[issue], insufficient=True,
                scope_paper_ids=list(paper_ids or []), generated_by="retrieval-only",
            )
        if research_context is None:
            try:
                context = build_context(self._retrieval.search(
                    question, project_id=project_id, paper_ids=paper_ids, top_k=top_k, token_budget=token_budget,
                ))
            except IndexNotReadyError:
                if self._documents is None or not (equation or table_question(query)):
                    raise
                context = EvidenceContext()
            versions = None
        else:
            context, versions = research_evidence(self._retrieval, question, project_id, paper_ids,
                top_k=top_k, token_budget=token_budget, accepted=research_context,
                documents=self._documents, review=True)
            paper_ids = list(dict.fromkeys(versions.values()))
        equation_gaps = []
        if equation:
            allowed = versions if versions is not None else self._retrieval.allowed_versions(project_id, paper_ids)
            equation_gaps = equation_context(self._documents, allowed, equation, research_context or {}, context)
        elif self._documents is not None and (table_question(query) or (focus.get("history") and comparison_question(current))):
            allowed = versions if versions is not None else self._retrieval.allowed_versions(project_id, paper_ids)
            issue = self._add_table_context(context, allowed, query, accepted)
            if issue:
                context.insufficient = True
                equation_gaps.append(issue)
        if context.insufficient:
            return GroundedAnswer(
                question=question,
                answer=" ".join(equation_gaps) or INSUFFICIENT_ANSWER,
                corpus_snapshot_id=context.snapshot_id,
                scope_paper_ids=list(paper_ids or []),
                insufficient=True,
                warnings=context.warnings,
                evidence=context.evidence,
                retrieved_source_ids=context.source_ids,
                reviewed_source_ids=context.reviewed_source_ids,
                missing_information=equation_gaps or (["原文表格的单元格未能核实，请查看所列原页。"]
                                     if any(r.table_locator for r in context.evidence) else []),
                generated_by="retrieval-only",
            )

        pinned = recheck_sources(research_context)
        gaps = research_gaps or list(pinned)
        turn = (research_context or {}).get("reader_turn")
        draft: ModelResponse[CompactAnswer] | ModelResponse[AnswerDraft]
        if turn and research_context is not None:
            sources = CompactSources(context.evidence)
            pinned = {gap: sources.pinned_children(ids) for gap, ids in pinned.items()}
            try:
                draft = self._compact_answer(
                    question, context=sources, turn=turn, accepted=research_context, gaps=gaps, pinned=pinned,
                )
            except OutputValidationError as exc:
                raise ReaderAnswerFormatError(
                    question=question, gaps=gaps, snapshot_id=context.snapshot_id,
                    evidence_ids=sources.priority_ids(turn["question"]),
                    diagnostics=exc.diagnostics if isinstance(exc, ReaderJSONFormatError) else [],
                ) from exc
            claims, proposed_checks = sources.resolve(draft.data, gaps)
            # Parent refs remain available for checking a pinned finding. Only add
            # child spans cited in the validated draft to the public answer.
            known = context.by_id()
            for compact_claim in draft.data.claims:
                for alias in compact_claim.refs:
                    ref = sources.refs[alias]
                    if ref.evidence_id not in known:
                        context.evidence.append(ref)
                        known[ref.evidence_id] = ref
        else:
            draft = self._legacy_answer(question, context, research_context, gaps, pinned)
            claims = _to_claims(draft.data.claims, prefix="qa", evidence_by_id=context.by_id())
            proposed_checks = draft.data.checks
        if equation:
            mark_symbol_inferences(claims, context.evidence)
        check = self._citations.validate(
            claims,
            context.evidence,
            corpus_version_ids=context.version_ids,
            table_question=focus.get("question", question),
            source_by_version=versions if versions is not None else self._retrieval.allowed_versions(project_id, paper_ids),
        )
        supported = filter_supported_claims(check, claims)
        if equation and check.ungrounded_definition_ids:
            equation_gaps.append("部分符号的释义尚缺与原式对应的作者定义原文。")
        calculated = requested_table_differences(focus.get("question", question),supported,context.evidence)
        calculated.extend(parameter_comparison(focus.get("question",question),supported,context.evidence))
        if calculated:
            derived_check = self._citations.validate(calculated,context.evidence,corpus_version_ids=context.version_ids,
                source_by_version=versions if versions is not None else self._retrieval.allowed_versions(project_id,paper_ids))
            supported.extend(filter_supported_claims(derived_check,calculated))
        quoted_gaps = []
        requested = (research_context or {}).get("reader_turn", {}).get("question", question)
        if re.search(r"引用.{0,8}原文|原文.{0,8}(原句|逐字|引用)|\b(verbatim|quote)\b", requested, re.I):
            by_id = context.by_id()
            verified = []
            for claim in supported:
                # A quoted original sentence must occur literally in one of this claim's sources.
                quotes = re.findall(r'["“「]([^"”」\n]+)["”」]', claim.text)
                if any(not any(q in by_id[eid].quote for eid in claim.evidence_ids) for q in quotes):
                    quoted_gaps.append("尚缺与所引句子逐字一致的原文。")
                else:
                    verified.append(claim)
            supported = verified
        checks = supported_gap_checks(gaps, proposed_checks, supported, context.evidence, pinned)
        _locate_qa_excerpts(supported, checks, context)
        if equation:
            invalid_ids = set(check.report.invalid_evidence_ids)
            link_equation_context(supported, [r for r in context.evidence if r.evidence_id not in invalid_ids])
        warnings = [*context.warnings, *check.report.findings]
        if turn and draft.repaired:
            warnings.append("reader_answer_format_recovered")
        insufficient = not supported

        result = GroundedAnswer(
            question=question,
            answer=render_claims(supported),
            claims=supported,
            checks=checks,
            paragraphs=claim_paragraphs(supported),
            evidence=context.evidence,
            retrieved_source_ids=context.source_ids,
            reviewed_source_ids=context.reviewed_source_ids,
            corpus_snapshot_id=context.snapshot_id,
            scope_paper_ids=list(paper_ids or []),
            insufficient=insufficient,
            missing_information=list(dict.fromkeys([*equation_gaps, *draft.data.missing_information, *quoted_gaps]))
            + ([] if not insufficient else ["no claim survived citation validation"]),
            warnings=warnings,
            generated_by=f"{draft.provider}/{draft.model}",
            usage=draft.usage.model_dump(),
        )
        if turn:
            result._generation_diagnostics = draft.diagnostics
        return result

    def _add_table_context(
        self, context: EvidenceContext, allowed: dict[str, str], query: str, accepted: dict[str, Any],
    ) -> str:
        from paper_assistant.core.errors import AppError

        refs = []
        examples = []
        for version, paper in allowed.items():
            try:
                parsed = self._documents.get_parsed_document(paper, version)
            except AppError:
                continue
            if parsed.document_version_id == version:
                refs.extend(self._table_sources(parsed,paper))
                examples.extend(requested_example_sources(parsed,paper,query))
        query, issue = resolve_table_query(query, accepted, refs)
        if issue:
            return issue
        if not table_question(query):
            return ""
        selected = [*examples,*select_table_refs(refs,query)]
        if accepted.get("_answer_replay"):
            ids = set(context.by_id())
            selected = [r for r in selected if r.evidence_id in ids]
        missing_target = bool(table_labels(query)) and not any(
            r.support_status == "supports" and r.table_locator for r in selected
        )
        missing_message = "未能核实所指表格的原文位置或行列，请确认表号并对照英文原页。" if missing_target else ""
        if missing_target:
            context.evidence = []
            context.lines = []
        if not selected:
            return missing_message
        ids = {r.evidence_id for r in selected}
        context.evidence = [*selected, *(r for r in context.evidence if r.evidence_id not in ids)]
        context.source_ids = list(dict.fromkeys([*(r.evidence_id for r in selected),*context.source_ids]))
        context.reviewed_source_ids = list(dict.fromkeys([*context.reviewed_source_ids,*(r.evidence_id for r in selected)]))
        context.version_ids.update(r.document_version_id for r in selected if r.document_version_id)
        context.lines = [*(f"[{r.evidence_id}] {table_evidence_text(r)}" for r in selected),*context.lines]
        context.insufficient = not any(r.support_status=="supports" for r in context.evidence)

        return missing_message

    def _compact_answer(
        self, question: str, *, context: CompactSources, turn: dict[str, Any],
        accepted: dict[str, Any], gaps: list[str], pinned: dict[str, set[str]],
    ) -> ModelResponse[CompactAnswer]:
        quick = turn["mode"] == "quick"
        verified_equation = any(
            r.equation_locator and r.equation_locator.precision == "expression"
            and r.support_status == "supports" for r in context.refs.values()
        )
        details = reader_dialogue(accepted, question)
        details += f"\nThis request has E1 through E{len(context.refs)} as its only evidence references."
        if gaps:
            assigned = {f"G{i}": g for i, g in enumerate(gaps, 1)}
            details += "\nAssigned gaps: " + json.dumps(assigned, ensure_ascii=False)
            for key, gap in assigned.items():
                if gap in pinned:
                    aliases = [key for key, ref in context.refs.items() if ref.evidence_id in pinned[gap]]
                    details += f"\n{key} requires an original source from {aliases}."
        else:
            details += "\nNo gaps were assigned. Omit checks or use checks=[]."
        return self._provider.generate_structured(
            [
                ModelMessage.system(
                    "Answer concisely in the reader's language, using ONLY the listed "
                    "original evidence. Use prior dialogue only to resolve references. Address each "
                    "part of the original reader question. The tool's search question can be broader. "
                    "Do not report hardware models, sample counts, confidence intervals, or other "
                    "details as missing unless the reader actually requested those details. A yes/no "
                    "question about a separate experiment can be answered by its original description. "
                    "Prefer the results section, table or figure from the specific experiment over "
                    "general statements in the abstract. Keep comparisons and numbers within the "
                    "setting in which the authors measured them. Address each "
                    "table value with its verified row, column, caption and applicable footnote. "
                    "Cite the corresponding cell references. Keep each secondary explanation tied "
                    "to the same row, or write a separate claim for a different row. For a prose "
                    "example, cite the sentence explicitly illustrating it (e.g., for example); a "
                    "configuration sharing the same parameter is a different experiment. Address each "
                    "requested part separately. Cite the shortest set of E references that establish "
                    "the statement, including the numeric units, table row/column and experimental "
                    "conditions when relevant. Do not copy source IDs, page numbers or long quotations "
                    "into the answer. If explicitly asked to quote, reproduce the requested exact "
                    "wording. Distinguish reported_fact from interpretation and hypothesis. Include "
                    "only genuinely missing requested information in missing_information. Each claim "
                    "has an implicit number C1, C2 etc in array order. For an assigned G gap, reference "
                    "its answering claim in checks only if the cited source resolves that specific gap. "
                    "An unresolved gap has claim=null. Do not repeat claims, evidence, or a summary."
                    + (EQUATION_GUIDANCE if verified_equation else "")
                ),
                ModelMessage.user(f"Question: {question}{details}\n\nEvidence:\n{context.prompt()}"),
            ],
            context.schema(gaps),
            budget=GenerationBudget(
                max_output_tokens=3000 if quick and verified_equation else 1500,
                max_repairs=0 if quick else 1,
            ),
            schema_name="ReaderCompactAnswer",
        )

    def _legacy_answer(
        self, question: str, context: EvidenceContext, research_context: dict[str, Any] | None,
        gaps: list[str], pinned: dict[str, set[str]],
    ) -> ModelResponse[AnswerDraft]:
        check_request = "\nEvidence gaps to verify (JSON): " + json.dumps(gaps, ensure_ascii=False) if gaps else ""
        check_guidance = (
            " For every assigned evidence gap, return one entry in checks. Copy its gap exactly. "
            "Set resolved only if your evidence answers that specific gap. Copy the exact answering "
            "claim text into finding and cite its evidence_id and verbatim source quote in excerpts. "
            "Unrelated supported claims cannot resolve a gap; mark it unresolved when evidence is missing."
        ) if gaps else ""
        if any(g in pinned for g in gaps):
            check_request += "\nOriginal evidence IDs for this finding: " + json.dumps(
                {g: sorted(pinned[g]) for g in gaps if g in pinned}, ensure_ascii=False)
            check_guidance += " Check the finding against its original source; cite an original evidence excerpt."
        dialogue = reader_dialogue(research_context, question)
        if dialogue:
            check_guidance += " Use prior dialogue only to resolve references; ground all claims in the evidence lines."
        return self._provider.generate_structured(
            [
                ModelMessage.system(
                    "Answer in the reader's language. Preserve original language and punctuation "
                    "in verbatim quotations. You answer questions about research papers using ONLY the evidence "
                    "lines provided. Every reported fact must cite one or more evidence ids "
                    "verbatim (they look like version:block:start-end). Never invent ids, "
                    "pages or numbers. If the evidence cannot answer the question, say so "
                    "and list what is missing. Read all relevant original sentences including the end "
                    "of each passage and neighboring quantitative conditions before declaring a gap. "
                    "Answer each part of the reader's question directly; do not introduce new gaps "
                    "unrelated to the request. Write the final answer in claims; the answer field "
                    "may be a brief summary. When original wording is requested, put the exact "
                    "original sentence in claim.text alongside its explanation. For each fact "
                    "include key_quotes with the shortest verbatim supporting sentence(s) and "
                    "evidence_id, preserving numbers, units and conditions. Omit offsets. "
                    "Distinguish the authors' statements (reported_fact) from separately labelled "
                    "analyst recommendations (interpretation) grounded in the described experiment. "
                    "Do not treat a suggested future test as an omission that prevents answering "
                    "a request for your own suggestion. Put the proposed test only in a clearly "
                    "attributed interpretation claim. missing_information is exclusively for facts "
                    "the question actually asks the paper to report and that these passages cannot "
                    "establish. A request for your opinion is answered by giving your opinion. "
                    "Keep the JSON compact: a brief answer field, one claim per distinct requested "
                    "point, and no repeated excerpts for the same point." + check_guidance
                    + (EQUATION_GUIDANCE if any(r.equation_locator for r in context.evidence) else "")
                ),
                ModelMessage.user(f"Question: {question}{dialogue}{check_request}\n\nEvidence:\n{context.prompt_block()}"),
            ],
            AnswerDraft,
            budget=GenerationBudget(max_output_tokens=1500, max_repairs=1),
            schema_name="GroundedAnswerDraft",
        )

    # --- deep reading -----------------------------------------------------
    def deep_read(
        self,
        paper_id: str,
        parsed: ParsedDocument,
        *,
        options: ReadingOptions | None = None,
        checkpoint: Any = None,
    ) -> PaperAnalysis:
        opts = options or ReadingOptions()
        observed = supports_request_budget(self._provider)
        if opts.max_llm_calls is not None and not observed:
            raise UnsupportedCapabilityError("provider cannot enforce a request budget")
        # A local scope also observes requests when uncapped, without replacing the
        # Agent's outer observer or its tighter run/step allowance.
        with request_budget_scope(max_requests=opts.max_llm_calls) as scope:
            try:
                if opts.reading_mode == "full_document":
                    from paper_assistant.research.full_read_execution import read_full_document
                    if not observed:
                        raise UnsupportedCapabilityError("full-document reading requires request accounting")
                    return read_full_document(self, paper_id, parsed, opts, scope, checkpoint)
                return self._deep_read(paper_id, parsed, opts, scope, observed=observed)
            except ProviderError as exc:
                if observed:
                    exc.details["reading_usage"] = _request_usage(scope)
                raise

    def _deep_read(
        self, paper_id: str, parsed: ParsedDocument, opts: ReadingOptions,
        scope: RequestBudgetScope, *, observed: bool,
    ) -> PaperAnalysis:
        sections = _section_groups(parsed)
        allocations: dict[str, int] = {}
        stop_reason: Literal[
            "completed", "section_limit", "token_budget", "call_budget", "no_sections", "error"
        ] = "completed"
        if opts.input_token_budget is not None:
            selected, unread, allocations = _select_by_budget(sections, opts)
            truncated = any(
                allocations.get(f"{index}:{name}", 0) < sum(len(b.text) for b in blocks)
                for index, (name, blocks) in enumerate(sections)
                if f"{index}:{name}" in allocations
            )
            if truncated:
                stop_reason = "token_budget"
            elif unread:
                stop_reason = "section_limit" if len(selected) >= opts.max_sections else "token_budget"
        else:
            selected, unread = _select_sections(sections, opts.max_sections)
            if unread:
                stop_reason = "section_limit"
        if not sections:
            return PaperAnalysis(
                paper_id=paper_id, document_version_id=parsed.document_version_id,
                summary=INSUFFICIENT_ANSWER, synthesis_completed=False,
                missing_information=["no sections contain readable content"],
                coverage={"ratio": "0.00", "processed": "0", "total": "0"},
                coverage_details=ReadingCoverage(
                    total_sections=0, processed_sections=0, coverage_ratio=0,
                    stop_reason="no_sections",
                    planned_sections=0, planned_source_chars=0,
                    total_source_blocks=0, processed_source_blocks=0,
                ), usage=_request_usage(scope) if observed else {},
            )
        if not selected:
            raise ValueError("source token budget selected no usable content")

        evidence: list[EvidenceRef] = []
        findings: list[SectionFinding] = []
        grounded: list[Claim] = []
        legacy_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "llm_calls": 0}
        source_indices = {id(blocks): index for index, (_name, blocks) in enumerate(sections)}
        planned_chars = sum(
            allocations.get(f"{source_indices[id(blocks)]}:{name}", sum(len(b.text) for b in blocks))
            for name, blocks in selected
        )
        interrupted = False
        failure: ProviderError | None = None
        for section_path, blocks in selected:
            section_evidence = [
                ref for block in blocks for ref in _block_evidence_slices(paper_id, parsed, block)
            ]
            allocation = allocations.get(f"{source_indices[id(blocks)]}:{section_path}")
            if allocation is not None:
                section_evidence = _allocate_evidence(section_evidence, allocation)
            for batch in _batch(section_evidence, opts.evidence_batch_size):
                # Preserve one local request for synthesis after obtaining usable
                # findings. Internal repairs still need their own dispatch permits.
                if (opts.max_llm_calls is not None and grounded
                        and scope.snapshot().occupied >= opts.max_llm_calls - 1):
                    stop_reason = "call_budget"
                    interrupted = True
                    break
                try:
                    response = self._provider.generate_structured(
                        [
                            ModelMessage.system(
                                f"Write every generated explanation and finding in {opts.language}. "
                                + _language_directive(opts.language) +
                                "Keep evidence IDs, verbatim quotes and technical names unchanged. "
                                "For each finding include a short key_quotes excerpt from each source "
                                "needed to support it, copied exactly from that evidence id, including "
                                "spaces, conditions, units and negation. Omit offsets for unique excerpts. "
                                "Extract what this part of the section actually reports. Cite "
                                "evidence ids for every reported fact; do not fill gaps with "
                                "domain knowledge and do not invent numbers, modules or "
                                "experiments. Keep the JSON small: at most 4 findings."
                            ),
                            ModelMessage.user(
                                f"Section: {section_path}\nLanguage: {opts.language}{opts.reader_dialogue}\n"
                                f"Evidence:\n{_format_evidence(batch)}"
                            ),
                        ], SectionFinding,
                        budget=GenerationBudget(
                            max_output_tokens=min(opts.budget.max_output_tokens, 2000),
                            max_repairs=1,
                        ), schema_name="SectionFinding",
                    )
                except ProviderError as exc:
                    failure = exc
                    stop_reason = "call_budget" if isinstance(exc, RequestBudgetExceeded) else "error"
                    interrupted = True
                    break
                if not observed:
                    legacy_usage = _add_usage(legacy_usage, response.usage.model_dump())
                batch_claims = _to_claims(
                    response.data.findings, prefix=f"batch{len(findings)}",
                    evidence_by_id={ref.evidence_id: ref for ref in batch},
                )
                check = self._citations.validate(
                    batch_claims, batch, corpus_version_ids={parsed.document_version_id},
                    parsed_documents={parsed.document_version_id: parsed},
                    source_by_version={parsed.document_version_id: paper_id},
                )
                valid = set(check.valid_claim_ids)
                if batch_claims and not valid:
                    # An unusable completion is still billed, but is not coverage.
                    continue
                grounded.extend(claim for claim in batch_claims if claim.id in valid)
                findings.append(response.data.model_copy(update={
                    "findings": [
                        draft.model_copy(update={"key_quotes": [
                            ExcerptDraft(**excerpt.model_dump()) for excerpt in claim.key_quotes
                        ]})
                        for draft, claim in zip(response.data.findings, batch_claims, strict=True)
                        if claim.id in valid
                    ],
                }))
                evidence.extend(batch)
            if interrupted:
                break

        synthesis_data: DeepReadDraft | None = None
        if failure is None or isinstance(failure, RequestBudgetExceeded):
            try:
                synthesis = self._provider.generate_structured(
                    [
                        ModelMessage.system(
                            f"Write all generated analysis and limitations in {opts.language}. "
                            + _language_directive(opts.language) +
                            "Synthesise an analysis limited to the supplied document range from the section findings only. "
                            "Keep every cited evidence id exactly as given. Keep the JSON compact: "
                            "at most 4 items per claim list and no repeated evidence ids. "
                            "For each claim include key_quotes with the shortest continuous original "
                            "sentence(s) directly supporting it. Copy from the corresponding evidence "
                            "verbatim, including qualifiers, numbers and units. Omit offsets for unique "
                            "quotes. Only list author_limitations the authors explicitly acknowledge "
                            "in the cited words. Put incomplete reading, truncated excerpts and "
                            "unavailable details in missing_information. "
                            "Fill each claim's scope with the environment, dataset or "
                            "condition the cited quote states; leave it empty only when the "
                            "quote is not limited."
                        ),
                        ModelMessage.user(
                            "Section findings:\n"
                            + "\n\n".join(item.model_dump_json() for item in findings)
                            + opts.reader_dialogue
                            + "\nEvidence:\n"
                            + _format_evidence(
                                _bounded_evidence(findings, evidence, synthesis_char_budget(opts))
                            )
                        ),
                    ],
                    DeepReadDraft,
                    # 2000 tokens was still cut off on real 8-page papers (observed live at char
                    # 6909 / 7203); the compactness instruction reduces the demand as well.
                    budget=GenerationBudget(max_output_tokens=4000, max_repairs=1),
                    schema_name="DeepReadDraft",
                )
                synthesis_data = synthesis.data
                if not observed:
                    legacy_usage = _add_usage(legacy_usage, synthesis.usage.model_dump())
            except ProviderError as exc:
                failure = exc
                stop_reason = "call_budget" if isinstance(exc, RequestBudgetExceeded) else "error"
        if synthesis_data is None and not grounded:
            if isinstance(failure, RequestBudgetExceeded):
                raise RequestBudgetExceeded("reading request budget exhausted without usable grounded content") from failure
            if failure is not None:
                raise failure
            raise ValueError("reading produced no usable grounded content")
        usage = _request_usage(scope) if observed else legacy_usage
        coverage = _reading_coverage(
            sections, evidence, planned_sections=len(selected), planned_chars=planned_chars,
            stop_reason=stop_reason,
        )
        # The fallback is the validated findings themselves, never generated prose
        # that purports to summarise the unread document.
        synthesis_completed = synthesis_data is not None
        synthesis_data = synthesis_data or DeepReadDraft(summary=INSUFFICIENT_ANSWER)
        evidence_by_id = {item.evidence_id: item for item in evidence}
        claims = {
            "contributions": _to_claims(
                synthesis_data.contributions, prefix="contrib", evidence_by_id=evidence_by_id
            ),
            "method_components": _to_claims(
                synthesis_data.method_components, prefix="method", evidence_by_id=evidence_by_id
            ),
            "experimental_findings": _to_claims(
                synthesis_data.experimental_findings, prefix="exp", evidence_by_id=evidence_by_id
            ),
            "author_limitations": _to_claims(
                synthesis_data.author_limitations, prefix="limit", evidence_by_id=evidence_by_id
            ),
        }
        if not synthesis_completed:
            claims["analyst_observations"] = grounded
        check = self._citations.validate(
            [claim for group in claims.values() for claim in group],
            evidence,
            corpus_version_ids={parsed.document_version_id},
            parsed_documents={parsed.document_version_id: parsed},
            source_by_version={parsed.document_version_id: paper_id},
        )
        supported = set(check.valid_claim_ids)
        kept = [claim for group in claims.values() for claim in group if claim.id in supported]
        if synthesis_completed and not kept and grounded:
            # A schema-valid response can still be empty or cite invented spans.
            # Keep the already validated findings rather than losing usable work.
            synthesis_completed = False
            claims = {name: [] for name in claims}
            claims["analyst_observations"] = grounded
            supported = {claim.id for claim in grounded}
            kept = list(grounded)
        kept = _augment_with_adjacent_evidence(kept, evidence, parsed=parsed)
        augmented_by_id = {claim.id: claim for claim in kept}
        claims = {
            name: [augmented_by_id.get(claim.id, claim) for claim in group]
            for name, group in claims.items()
        }

        missing = list(synthesis_data.missing_information)
        if not synthesis_completed:
            missing.append("document synthesis unavailable; only grounded section findings are retained")
        if stop_reason == "call_budget":
            missing.append("provider request allowance exhausted or reserved for synthesis")
        elif stop_reason == "error":
            missing.append("reading stopped after a provider failure")
        if coverage.source_char_ratio < 1:
            missing.append(
                "not all sections were read: " + ", ".join(coverage.skipped_sections or [])
            )

        return PaperAnalysis(
            paper_id=paper_id,
            document_version_id=parsed.document_version_id,
            summary=render_claims(kept),
            paragraphs=claim_paragraphs(kept),
            research_question=None,
            contributions=[claim for claim in claims["contributions"] if claim.id in supported],
            method_components=[
                claim for claim in claims["method_components"] if claim.id in supported
            ],
            experimental_findings=[
                claim for claim in claims["experimental_findings"] if claim.id in supported
            ],
            author_limitations=[
                claim for claim in claims["author_limitations"] if claim.id in supported
            ],
            analyst_observations=[claim for claim in claims.get("analyst_observations", []) if claim.id in supported],
            synthesis_completed=synthesis_completed,
            evidence=evidence,
            missing_information=missing,
            coverage={
                "ratio": f"{coverage.coverage_ratio:.2f}",
                "processed": str(coverage.processed_sections),
                "total": str(coverage.total_sections),
            },
            coverage_details=coverage,
            usage=usage,
        )


def _language_directive(language: str) -> str:
    """Spell the target language out in that language.

    A bare ``zh-CN`` code in an English prompt is a weaker signal than an actual
    Chinese sentence, and the deep-read output is judged on being readable Chinese.
    """
    normalized = (language or "").strip().lower()
    if normalized.startswith("zh"):
        return "所有说明、结论与局限必须用简体中文书写，专有名词与证据编号保持原样。"
    if normalized.startswith("en"):
        return "Write all prose in English; keep technical names and evidence ids unchanged."
    return ""


def _request_usage(scope: RequestBudgetScope) -> dict[str, int]:
    stats = scope.snapshot()
    return {
        "llm_calls": stats.occupied,
        "requests_occupied": stats.occupied,
        "requests_returned": stats.returned,
        "requests_failed": stats.failed,
        "requests_unknown": stats.unknown,
        "input_tokens": stats.input_tokens,
        "output_tokens": stats.output_tokens,
        "total_tokens": stats.total_tokens,
        "input_tokens_known_requests": stats.input_tokens_known_requests,
        "output_tokens_known_requests": stats.output_tokens_known_requests,
        "total_tokens_known_requests": stats.total_tokens_known_requests,
    }


def _allocate_evidence(evidence: list[EvidenceRef], chars: int) -> list[EvidenceRef]:
    """Truncate source selection using original span offsets and exact quotes."""
    selected: list[EvidenceRef] = []
    for item in evidence:
        if chars <= 0:
            break
        length = min(chars, len(item.quote))
        start = item.start_char or 0
        end = start + length
        selected.append(item.model_copy(update={
            "evidence_id": f"{item.document_version_id}:{item.block_id}:{start}-{end}",
            "end_char": end, "quote": item.quote[:length],
        }))
        chars -= length
    return selected


def _covered_chars(evidence: list[EvidenceRef]) -> dict[str, int]:
    """Union successful original spans per block, including overlap and repeats."""
    spans: dict[str, list[tuple[int, int]]] = {}
    for item in evidence:
        if item.block_id and item.start_char is not None and item.end_char is not None:
            spans.setdefault(item.block_id, []).append((item.start_char, item.end_char))
    covered: dict[str, int] = {}
    for block_id, intervals in spans.items():
        end = 0
        count = 0
        for start, stop in sorted(intervals):
            count += max(0, stop - max(end, start))
            end = max(end, stop)
        covered[block_id] = count
    return covered


def _reading_coverage(
    sections: list[tuple[str, list[ParsedBlock]]], evidence: list[EvidenceRef], *,
    planned_sections: int, planned_chars: int,
    stop_reason: Literal[
        "completed", "section_limit", "token_budget", "call_budget", "no_sections", "error"
    ],
) -> ReadingCoverage:
    by_block = _covered_chars(evidence)
    total_chars = sum(len(block.text) for _name, blocks in sections for block in blocks)
    processed_chars = sum(by_block.values())
    processed = 0
    partial: list[str] = []
    skipped: list[str] = []
    for name, blocks in sections:
        source = sum(len(block.text) for block in blocks)
        actual = sum(by_block.get(block.block_id, 0) for block in blocks)
        if actual == source:
            processed += 1
        else:
            skipped.append(name)
            if actual:
                partial.append(name)
    if skipped and stop_reason == "completed":
        stop_reason = "error"
    return ReadingCoverage(
        total_sections=len(sections), processed_sections=processed, skipped_sections=skipped,
        coverage_ratio=round(processed / len(sections), 4) if sections else 0,
        partial_sections=partial, total_source_chars=total_chars,
        processed_source_chars=processed_chars,
        source_char_ratio=round(processed_chars / total_chars, 4) if total_chars else 0,
        planned_sections=planned_sections, planned_source_chars=planned_chars,
        total_source_blocks=sum(len(blocks) for _name, blocks in sections),
        processed_source_blocks=len(by_block), stop_reason=stop_reason,
    )


def _grounded_scope(scope: str, evidence_ids: list[str], evidence_by_id: dict[str, Any]) -> str:
    """Keep the scope only when the cited quotes actually contain it (E04).

    The field is optional; a scope that the quotes cannot support is dropped instead of
    being passed on as if it were evidenced.
    """
    candidate = scope.strip()
    if not candidate or not evidence_ids:
        return ""
    quotes = " ".join(
        evidence_by_id[evidence_id].quote
        for evidence_id in evidence_ids
        if evidence_id in evidence_by_id
    ).lower()
    words = [word for word in re.split(r"[^a-z0-9%]+", candidate.lower()) if len(word) > 2]
    if not words:
        return ""
    hits = sum(1 for word in words if word in quotes)
    return candidate if hits >= max(1, len(words) // 3) else ""


_TERMINAL = '.!?;:"”’）)'


def _ends_mid_sentence(quote: str) -> bool:
    stripped = quote.strip()
    return bool(stripped) and stripped[-1] not in _TERMINAL


def _augment_with_adjacent_evidence(
    claims: list[Claim], evidence: list[EvidenceRef], *, parsed: ParsedDocument | None = None
) -> list[Claim]:
    """Attach one bounded continuation, without deciding semantic support.

    Reading order can interleave PDF columns. With parsed geometry, only the
    nearest text block below in the same column and section is considered.
    Its first sentence must occur literally (ignoring spacing/punctuation) in
    the original claim. Uncertain continuations remain unaugmented.
    """
    by_block: dict[str, list[EvidenceRef]] = {}
    for item in evidence:
        if item.block_id:
            by_block.setdefault(item.block_id, []).append(item)
    for refs in by_block.values():
        refs.sort(key=lambda ref: ref.start_char or 0)
    block_order = list(by_block)
    augmented: list[Claim] = []

    def compact(text: str) -> str:
        return re.sub(r"[^\w%.]", "", text.casefold())

    for claim in claims:
        ids = list(claim.evidence_ids)
        for item in evidence:
            if item.evidence_id not in claim.evidence_ids or not _ends_mid_sentence(item.quote):
                continue
            following: EvidenceRef | None = None
            # A hard slice inside a block must continue within that block first.
            following = next(
                (
                    ref
                    for ref in by_block.get(item.block_id or "", [])
                    if ref.start_char == item.end_char
                ),
                None,
            )
            if following is None and parsed is not None:
                block = parsed.block(item.block_id or "")
                if block is None or item.end_char != len(block.text):
                    continue
                candidates = [
                    other
                    for other in parsed.blocks
                    if other.page_index == block.page_index
                    and other.block_id != block.block_id
                    and other.bbox.y0 >= block.bbox.y1 - 1
                    and abs(other.bbox.x0 - block.bbox.x0) <= 12
                    and abs(other.bbox.x1 - block.bbox.x1) <= 12
                ]
                candidate = min(candidates, key=lambda other: other.bbox.y0, default=None)
                if (
                    candidate is None
                    or candidate.kind not in {"text", "list"}
                    or candidate.section_path != block.section_path
                    or candidate.bbox.y0 - block.bbox.y1 > 2 * block.bbox.height
                ):
                    continue
                refs = by_block.get(candidate.block_id, [])
                following = refs[0] if refs else None
            elif following is None and item.block_id in by_block:
                position = block_order.index(item.block_id)
                if position + 1 < len(block_order):
                    following = by_block[block_order[position + 1]][0]
            if following is None or (
                following.source_id != item.source_id
                or following.document_version_id != item.document_version_id
                or following.page_index != item.page_index
            ):
                continue
            first_sentence = re.split(r"\.(?!\d)|[!?]", following.quote, maxsplit=1)[0]
            continuation = compact(first_sentence)
            if len(continuation) < 8 or continuation not in compact(claim.text):
                continue
            if following.evidence_id not in ids:
                ids.append(following.evidence_id)
        augmented.append(claim.model_copy(update={"evidence_ids": ids}))
    return augmented


def _locate_qa_excerpts(claims: list[Claim], checks: list[GapCheck], context: EvidenceContext) -> None:
    """Make the exact, unique answering excerpt clickable, preserving its stored offsets."""
    refs = context.by_id()
    for claim in claims:
        claim_checks = [c for c in checks if c.finding == claim.text]
        excerpts = list(claim.key_quotes)
        for check in claim_checks:
            for item in check.excerpts:
                source = refs[item.evidence_id].quote
                start = source.find(item.quote)
                if start >= 0 and source.find(item.quote, start + 1) == -1:
                    excerpts.append(KeyQuote(**item.model_dump(), start_in_quote=start))
        if not excerpts:
            continue
        replacements: dict[str, list[EvidenceRef]] = {}
        located = {}
        for item in excerpts:
            ref = refs[item.evidence_id]
            small = subspan(ref, item.start_in_quote, item.start_in_quote + len(item.quote))
            if small.quote != item.quote:
                continue
            replacements.setdefault(ref.evidence_id, []).append(small)
            located[(ref.evidence_id, item.quote)] = small
        sources = [new for eid in claim.evidence_ids for new in replacements.get(eid, [refs[eid]])]
        if not _numbers(claim.text) <= _numbers(" ".join(qa_evidence_text(r) for r in sources)):
            continue
        for ref in sources:
            if ref.evidence_id not in refs:
                refs[ref.evidence_id] = ref
                context.evidence.append(ref)
        claim.evidence_ids = list(dict.fromkeys(r.evidence_id for r in sources))
        claim.key_quotes = [KeyQuote(evidence_id=r.evidence_id, quote=r.quote, start_in_quote=0)
                            for r in {r.evidence_id: r for r in located.values()}.values()]
        for check in claim_checks:
            check.excerpts = [
                e.model_copy(update={"evidence_id": located[e.evidence_id, e.quote].evidence_id})
                if (e.evidence_id, e.quote) in located else e for e in check.excerpts
            ]


def _verified_key_quotes(draft: ReadingClaimDraft, refs: dict[str, Any]) -> list[KeyQuote]:
    excerpts: list[KeyQuote] = []
    for item in draft.key_quotes:
        evidence = refs.get(item.evidence_id)
        if item.evidence_id not in draft.evidence_ids or evidence is None or not item.quote.strip():
            continue
        source = evidence.quote
        start = item.start_in_quote
        if start is None:
            start = source.find(item.quote)
            if start < 0 or source.find(item.quote, start + 1) != -1:
                continue
        if source.startswith(item.quote, start):
            excerpt = KeyQuote(evidence_id=item.evidence_id, quote=item.quote, start_in_quote=start)
            if excerpt not in excerpts:
                excerpts.append(excerpt)
    return excerpts


def _to_claims(
    drafts: Sequence[ClaimDraft],
    *,
    prefix: str,
    evidence_by_id: dict[str, Any] | None = None,
) -> list[Claim]:
    claims: list[Claim] = []
    evidence_by_id = evidence_by_id or {}
    for index, draft in enumerate(drafts):
        has_evidence = bool(draft.evidence_ids)
        claims.append(
            Claim(
                id=f"{prefix}-{index + 1}",
                text=draft.text,
                kind=draft.kind,
                evidence_ids=list(draft.evidence_ids),
                key_quotes=_verified_key_quotes(draft, evidence_by_id) if isinstance(draft, ReadingClaimDraft) else [],
                support_status="supported" if has_evidence else "unsupported",
                scope=_grounded_scope(draft.scope, draft.evidence_ids, evidence_by_id),
                limitations=list(draft.limitations),
            )
        )
    return claims


def _section_groups(parsed: ParsedDocument) -> list[tuple[str, list[ParsedBlock]]]:
    groups: list[tuple[str, list[ParsedBlock]]] = []
    current_key: tuple[str, ...] | None = None
    for block in sorted(parsed.blocks, key=lambda item: item.reading_order):
        if not block.text.strip():
            continue
        key = tuple(block.section_path)
        if current_key != key:
            groups.append((" > ".join(key) or "Document", []))
            current_key = key
        groups[-1][1].append(block)
    return [(name, blocks) for name, blocks in groups if blocks]


MAX_EVIDENCE_CHARS = 2000


def _slice_boundary(text: str, start: int, size: int) -> int:
    """End a slice on a word boundary, never inside a word.

    A hard ``start + size`` cut used to split the GUIDER contributions bullet
    into "task com" and "pletion, and efficiency.", so the citation quote shown
    to the reader and the same-column continuation both began mid-word. Keep the
    slices contiguous (the continuation lookup requires it) and resume the next
    slice on the first character of the following word.
    """
    limit = min(start + size, len(text))
    if limit == len(text):
        return limit
    # Search only the second half of the window: a block made of one enormous
    # token still has to make progress instead of returning a tiny slice.
    window = start + size // 2
    boundary = -1
    for separator in (" ", "\n", "\t"):
        boundary = max(boundary, text.rfind(separator, window, limit))
    return boundary + 1 if boundary != -1 else limit


def _block_evidence_slices(
    paper_id: str, parsed: ParsedDocument, block: ParsedBlock, *, size: int = MAX_EVIDENCE_CHARS
) -> list[EvidenceRef]:
    """Cover the whole block with adjacent slices instead of dropping its tail.

    Each slice keeps its own ``start-end`` locator and quote, so citations still resolve to
    the exact stored span; a block longer than ``size`` yields several evidence ids.
    """
    text = block.text
    if not text.strip():
        return []
    slices: list[EvidenceRef] = []
    start = 0
    while start < len(text):
        end = _slice_boundary(text, start, size) if size > 0 else len(text)
        quote = text[start:end]
        if start > 0 and not quote.strip():
            break
        slices.append(
            EvidenceRef(
                evidence_id=f"{parsed.document_version_id}:{block.block_id}:{start}-{end}",
                source_id=paper_id,
                source_level="full_text",
                document_version_id=parsed.document_version_id,
                page_index=block.page_index,
                block_id=block.block_id,
                start_char=start,
                end_char=end,
                quote=quote,
                support_status="supports",
            )
        )
        start = end
    return slices


def _format_evidence(evidence: list[EvidenceRef]) -> str:
    return "\n".join(
        f"[{item.evidence_id}] page={item.page_index}\n{table_evidence_text(item)}" for item in evidence
    )


def _add_usage(left: dict[str, int], right: dict[str, int]) -> dict[str, int]:
    return {key: int(left.get(key, 0)) + int(right.get(key, 0)) for key in set(left) | set(right)}


__all__ = [
    "AnswerDraft",
    "DeepReadDraft",
    "EvidenceContext",
    "ReadingOptions",
    "ReadingService",
    "SectionFinding",
    "build_context",
]


def _batch(items: list[EvidenceRef], size: int) -> list[list[EvidenceRef]]:
    """Split evidence into prompt-sized batches; keeps per-call JSON small enough."""
    if size <= 0:
        return [items]
    return [items[index : index + size] for index in range(0, len(items), size)]


# Sections that normally carry the claims a reader needs, in rough reading order.
_SECTION_PRIORITY = (
    "abstract",
    "introduction",
    "related",
    "method",
    "approach",
    "model",
    "experiment",
    "evaluation",
    "result",
    "analysis",
    "discussion",
    "conclusion",
    "limitation",
)


def opts_partial(skipped: list[str]) -> list[str]:
    """Sections that were announced as truncated by the token budget."""
    return [name for name in skipped if "truncated by token budget" in name]


def synthesis_char_budget(opts: ReadingOptions) -> int:
    """Characters of evidence allowed in the synthesis prompt (E03)."""
    if opts.input_token_budget is not None:
        # half of the input budget, converted with the same conservative ratio as planning
        return max(2_000, int(opts.input_token_budget * 1.5))
    return 12_000


def _bounded_evidence(findings: list[Any], evidence: list[Any], max_chars: int) -> list[Any]:
    """Evidence for the synthesis prompt: cited first, capped by characters (E03).

    Synthesis used to concatenate every evidence quote, so a paper with more sections also
    produced a bigger prompt with no upper bound. Cited-at-least-once evidence goes first
    because the findings already point at it; the rest fills the remaining budget in order.
    """
    cited: set[str] = set()
    for finding in findings:
        for claim in getattr(finding, "findings", []) or []:
            cited.update(getattr(claim, "evidence_ids", []) or [])
    ordered = [item for item in evidence if item.evidence_id in cited] + [
        item for item in evidence if item.evidence_id not in cited
    ]
    kept: list[Any] = []
    used = 0
    for item in ordered:
        length = len(item.quote)
        if used + length > max_chars:
            continue
        kept.append(item)
        used += length
    return kept


def _truncate_blocks(blocks: list[Any], allocated_chars: int) -> tuple[list[Any], bool]:
    """Keep whole blocks until the character allocation is exhausted.

    Splitting a block would break the evidence span contract (quote == text[start:end]),
    so the budget drops trailing blocks instead of cutting text mid-block.
    """
    if allocated_chars <= 0:
        return [], bool(blocks)
    kept: list[Any] = []
    used = 0
    for block in blocks:
        length = len(block.text)
        if used + length > allocated_chars:
            return kept, True
        kept.append(block)
        used += length
    return kept, False


def _select_by_budget(
    sections: list[tuple[str, list[Any]]], opts: ReadingOptions
) -> tuple[list[tuple[str, list[Any]]], list[str], dict[str, int]]:
    """E03: choose sections from a token budget; execution order stays the document order.

    The input-token value estimates source characters; execution slices original
    evidence spans to these allocations. Physical requests have a separate guard.
    """
    from paper_assistant.research.reading_budget import plan_reading

    triples = [
        (f"{index}:{name}", name, sum(len(block.text) for block in blocks))
        for index, (name, blocks) in enumerate(sections)
    ]
    plan = plan_reading(
        triples,
        input_token_budget=opts.input_token_budget if opts.input_token_budget is not None else 0,
        max_sections=opts.max_sections,
    )
    allocation = {section.section_id: section.allocated_chars for section in plan.planned}
    selected = [
        (name, blocks)
        for index, (name, blocks) in enumerate(sections)
        if f"{index}:{name}" in allocation
    ]
    unread = [
        name
        for index, (name, _blocks) in enumerate(sections)
        if f"{index}:{name}" not in allocation
    ]
    return selected, unread, allocation


def _select_sections(
    sections: list[tuple[str, list[Any]]], limit: int
) -> tuple[list[tuple[str, list[Any]]], list[str]]:
    """Pick up to ``limit`` sections by importance, keeping the document's own order.

    Returns (selected, unread_names). Names are matched case-insensitively against
    ``_SECTION_PRIORITY``; unknown names keep document order and rank last, so a paper
    without recognisable headings still reads its first N sections.
    """
    if limit <= 0:
        return [], [name for name, _ in sections]

    def rank(item: tuple[int, tuple[str, list[Any]]]) -> tuple[int, int]:
        index, (name, _blocks) = item
        lowered = name.lower()
        for position, keyword in enumerate(_SECTION_PRIORITY):
            if keyword in lowered:
                return position, index
        return len(_SECTION_PRIORITY), index

    indexed = list(enumerate(sections))
    chosen = sorted(indexed, key=rank)[:limit]
    keep = {index for index, _item in chosen}
    unread = [name for index, (name, _blocks) in indexed if index not in keep]
    selected = [sections[index] for index, _item in sorted(chosen)]
    return selected, unread

"""Run full-document extraction and synthesis from a frozen batch checkpoint."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Literal

from pydantic import Field

from paper_assistant.jobs.execution_guard import check_execution
from paper_assistant.providers.protocols import GenerationBudget, ModelMessage, ProviderError
from paper_assistant.providers.request_budget import (
    RequestAccountingError,
    RequestBudgetExceeded,
    request_budget_scope,
)
from paper_assistant.research.full_read import (
    FULL_READ_LIMIT,
    ReadState,
    coverage,
    plan_document,
    source_hash,
)
from paper_assistant.research.presentation import claim_paragraphs, render_claims
from paper_assistant.research.source_sentences import normalize_decimal_spacing, sentence_ends
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import Claim, EvidenceRef, KeyQuote
from paper_assistant.schemas.research import PaperAnalysis

_FLATTENED_SCRIPT = re.compile(r"(?<![A-Za-z])([A-Za-zΑ-ω])\s*\d+\s*(?=[+−=*/])")


def _uncertain_math(text, refs):
    # PDF reading order can move a denominator between numerator glyphs:
    # L(L+1)/2 becomes "L ( L 2 +1)". Matching that flat string cannot prove
    # either the fraction or a substituted power/subscript.
    variables = {m[1] for ref in refs for m in _FLATTENED_SCRIPT.finditer(ref.quote)}
    return any(
        re.search(rf"(?<![A-Za-z]){re.escape(v)}\s*(?:\(|\d+\s*[+−=*/]|[+−=*/^_])", text)
        for v in variables
    )


def _measurement_quotes(text, inherited, refs):
    def rates(passage):
        return set(
            re.findall(r"(?<![\d.])\d+(?:\.\d+)?(?=\s*[%％])", normalize_decimal_spacing(passage))
        )

    wanted = rates(text)
    if not wanted:
        return inherited
    matching = [q for q in inherited if rates(q.quote) & wanted]
    missing = wanted.difference(*(rates(q.quote) for q in matching))
    for ref in refs:
        start = 0
        for end in [*sentence_ends(ref.quote), len(ref.quote)]:
            sentence = ref.quote[start:end].strip()
            if candidate := rates(sentence) & missing:
                matching.append(
                    KeyQuote(
                        evidence_id=ref.evidence_id,
                        quote=sentence,
                        start_in_quote=ref.quote.index(sentence, start, end),
                    )
                )
                missing -= candidate
            start = end
    # A source that covers other parts of a compound finding may have no
    # percentage. A conflicting measurement is not its highlighted evidence.
    return [*matching, *(q for q in inherited if not rates(q.quote))]


def _category(item, refs):
    category = getattr(item, "category", "analyst_observations")
    if category == "author_limitations":
        previous = re.search(
            r"(?:先前|此前|已有|以往|传统|previous|prior|earlier).{0,40}(?:不足|局限|缺陷|未能|无法|inability|limit)",
            item.text,
            re.I,
        )
        source = " ".join(r.quote for r in refs)
        if previous or re.search(
            r"(?:inability|limitations?|failures?) of (?:previous|prior|earlier) (?:work|architectures|methods)",
            source,
            re.I,
        ):
            return "analyst_observations"
    return category


class Finding(Contract):
    text: str = Field(min_length=1, max_length=800)
    sources: list[str] = Field(min_length=1, max_length=6)
    quote: str = Field(default="", max_length=800)


class BatchFindings(Contract):
    findings: list[Finding] = Field(min_length=1, max_length=4)


class FinalFinding(Finding):
    category: Literal[
        "contributions",
        "method_components",
        "experimental_findings",
        "author_limitations",
        "analyst_observations",
    ]


class Synthesis(Contract):
    findings: list[FinalFinding] = Field(min_length=1, max_length=12)


def _native_refs(batch, parsed, paper_id):
    result = []
    for span in batch.ranges:
        block = parsed.block(span.block_id)
        if block is None or span.end_char > len(block.text):
            raise ValueError("frozen reading coordinates no longer resolve")
        result.append(
            EvidenceRef(
                evidence_id=f"{parsed.document_version_id}:{span.block_id}:{span.start_char}-{span.end_char}",
                source_level="full_text",
                document_version_id=parsed.document_version_id,
                source_id=paper_id,
                page_index=span.page_index,
                block_id=span.block_id,
                start_char=span.start_char,
                end_char=span.end_char,
                quote=block.text[span.start_char : span.end_char],
                support_status="supports",
            )
        )
    return result


def _validated(reader, items, refs_by_alias, parsed, paper_id, prefix, inherited_quotes=None):
    records = []
    for i, item in enumerate(items):
        if not all(k in refs_by_alias for k in item.sources):
            continue
        refs = {r.evidence_id: r for k in item.sources for r in refs_by_alias[k]}
        if not refs or _uncertain_math(item.text, refs.values()):
            continue
        if item.quote:
            matches = [ref for ref in refs.values() if item.quote in ref.quote]
            if len(matches) != 1 or matches[0].quote.find(item.quote) != matches[0].quote.rfind(
                item.quote
            ):
                continue
            ref = matches[0]
            quotes = [
                KeyQuote(
                    evidence_id=ref.evidence_id,
                    quote=item.quote,
                    start_in_quote=ref.quote.index(item.quote),
                )
            ]
        elif inherited_quotes is not None:
            quotes = [q for k in dict.fromkeys(item.sources) for q in inherited_quotes[k]]
            quotes = _measurement_quotes(item.text, quotes, refs.values())
        else:
            quotes = [
                KeyQuote(evidence_id=r.evidence_id, quote=r.quote, start_in_quote=0)
                for r in refs.values()
            ]
        claim = Claim(
            id=f"{prefix}-{i + 1}",
            text=item.text,
            evidence_ids=list(refs),
            key_quotes=quotes,
            kind="reported_fact",
            support_status="supported",
        )
        verified_refs = list(refs.values())
        check = reader._citations.validate(
            [claim],
            verified_refs,
            corpus_version_ids={parsed.document_version_id},
            parsed_documents={parsed.document_version_id: parsed},
            source_by_version={parsed.document_version_id: paper_id},
        )
        if claim.id in check.valid_claim_ids:
            records.append(
                {
                    "claim": claim.model_dump(mode="json"),
                    "evidence": [r.model_dump(mode="json") for r in verified_refs],
                    "category": _category(item, verified_refs),
                }
            )
    return records


def _extract(reader, batch, parsed, paper_id, tables, language, *, previous_failure=None):
    from paper_assistant.research.reading import _format_evidence, _language_directive

    refs = _native_refs(batch, parsed, paper_id)
    extra = [
        r
        for r in tables
        if r.support_status == "supports"
        and any(
            n.block_id == r.block_id
            and r.start_char is not None
            and r.end_char is not None
            and n.start_char <= r.start_char < r.end_char <= n.end_char
            for n in refs
        )
    ][:20]
    merged = {r.evidence_id: r for r in [*refs, *extra]}
    aliases = {f"E{i}": [ref] for i, ref in enumerate(merged.values(), 1)}
    lines = [
        _format_evidence(group).replace(group[0].evidence_id, k) for k, group in aliases.items()
    ]
    recovery = ""
    if previous_failure:
        recovery = (
            " The previous response failed source validation. Re-read this whole batch. "
            "Return one finding about an explicitly stated method, condition or experimental conclusion "
            "using a narrative sentence and its E alias. Cite one continuous exact excerpt from that sentence. "
            "Prefer a qualitative conclusion from the paragraph before or after a fragmented table. "
            "Do not infer metrics or settings from isolated numerical values. If the batch contains only "
            "tabular material, use a single source with a verified row and column or a factual caption."
        )
    response = reader._provider.generate_structured(
        [
            ModelMessage.system(
                _language_directive(language)
                + " Read all supplied source intervals. Return one to three grounded findings capturing the main method, "
                "experimental conditions, results or limitations present. For headings or figure labels with no full "
                "sentence, describe exactly what is shown. Each finding.sources uses only E aliases. Optional quote is "
                "one verbatim source excerpt. Never combine numbers across rows or assert a table comparison without "
                "verified table cell context. Preserve quantitative qualifiers. If PDF math has ambiguous "
                "fraction, subscript or superscript layout, describe the grounded relationship qualitatively "
                "and omit its algebraic transcription. A single well-grounded finding suffices."
                + recovery
            ),
            ModelMessage.user(f"Section: {batch.section_path}\nEvidence:\n" + "\n".join(lines)),
        ],
        BatchFindings,
        budget=GenerationBudget(max_output_tokens=1000, max_repairs=1),
        schema_name="FullReadBatch",
    )
    return _validated(reader, response.data.findings, aliases, parsed, paper_id, batch.batch_id)


def _synthesize(reader, state, parsed, paper_id, language):
    from paper_assistant.research.reading import _language_directive

    aliases, quotes, lines = {}, {}, []
    for batch, records in state.results.items():
        for rec in records:
            alias = f"F{len(aliases) + 1}"
            aliases[alias] = [EvidenceRef.model_validate(e) for e in rec["evidence"]]
            quotes[alias] = [KeyQuote.model_validate(q) for q in rec["claim"]["key_quotes"]]
            lines.append(f"[{alias}] {batch}: {rec['claim']['text']}")
    response = reader._provider.generate_structured(
        [
            ModelMessage.system(
                _language_directive(language)
                + " Synthesize the paper from all validated batch findings below. Include its research contribution, "
                "method, experimental setting, main results and author-stated limitations where supported. "
                "Produce 3 to 5 distinct principal findings when supported, with a category and F aliases in sources. Use author_limitations only "
                "for limitations the authors explicitly acknowledge about THIS work, their model, data, or evaluation. "
                "Weaknesses of an earlier architecture, future applications and headline results are separate from "
                "author limitations. Preserve conditions; do not add numbers, uncertainty "
                "estimates, or technical details absent from the findings. Omit quote."
            ),
            ModelMessage.user("\n".join(lines)),
        ],
        Synthesis,
        budget=GenerationBudget(max_output_tokens=2200, max_repairs=1),
        schema_name="FullReadSynthesis",
    )
    return _validated(
        reader,
        response.data.findings,
        aliases,
        parsed,
        paper_id,
        "synthesis",
        inherited_quotes=quotes,
    )


def read_full_document(reader, paper_id, parsed, opts, scope, checkpoint=None):
    from paper_assistant.research.reading import _request_usage

    if checkpoint:
        manifest, state, limit = checkpoint.load()
        if manifest.source_hash != source_hash(parsed):
            raise ValueError("frozen parser content changed; resume refused")
        usage: Callable[[], int] = checkpoint.calls_used
    else:
        manifest, state = plan_document(parsed), ReadState()
        limit = min(
            FULL_READ_LIMIT,
            opts.max_llm_calls if opts.max_llm_calls is not None else FULL_READ_LIMIT,
        )

        def usage():
            return scope.snapshot().occupied

    def save(reason="running"):
        if checkpoint:
            checkpoint.save(state, coverage(manifest, state, usage(), limit, reason))

    tables = reader._table_sources(parsed, paper_id)
    stop = "completed"
    # Try each unread batch once before retrying a failed one. A missing result after
    # worker death is unread; successful batches are never redispatched.
    for _ in range(2):
        for batch in sorted(manifest.batches, key=lambda b: b.batch_id in state.failures):
            if batch.batch_id in state.results:
                continue
            check_execution()
            remaining = limit - usage()
            # Retain one request for synthesis. Format repairs count as dispatches.
            if remaining <= 1:
                stop = "call_budget"
                break
            state.active_batch = batch.batch_id
            save()
            try:
                with request_budget_scope(max_requests=remaining - 1):
                    records = _extract(
                        reader,
                        batch,
                        parsed,
                        paper_id,
                        tables,
                        opts.language,
                        previous_failure=state.failures.get(batch.batch_id),
                    )
            except RequestAccountingError:
                raise
            except RequestBudgetExceeded:
                stop = "call_budget"
                break
            except ProviderError as exc:
                records = []
                state.failures[batch.batch_id] = type(exc).__name__
            if records:
                state.results[batch.batch_id] = records
                state.failures.pop(batch.batch_id, None)
            else:
                state.failures.setdefault(batch.batch_id, "unvalidated_findings")
            state.active_batch = None
            save()
        if stop == "call_budget" or len(state.results) == len(manifest.batches):
            break

    if state.results and len(state.results) == len(manifest.batches) and not state.synthesis:
        check_execution()
        state.active_batch = None
        save()
        try:
            with request_budget_scope(max_requests=max(0, limit - usage())):
                state.synthesis = _synthesize(reader, state, parsed, paper_id, opts.language)
                state.synthesis_failed = not state.synthesis
        except RequestAccountingError:
            raise
        except RequestBudgetExceeded:
            stop = "call_budget"
        except ProviderError:
            state.synthesis_failed = True
    if not manifest.batches:
        stop = "no_sections"
    elif stop == "completed" and (state.failures or not state.synthesis):
        stop = "error" if usage() < limit else "call_budget"
    state.active_batch = None
    save(stop)
    details = coverage(manifest, state, usage(), limit, stop)
    records = state.synthesis or [r for group in state.results.values() for r in group]
    groups = {}
    refs = {}
    claims = []
    for rec in records:
        claim = Claim.model_validate(rec["claim"])
        claims.append(claim)
        groups.setdefault(rec["category"], []).append(claim)
        refs.update({r["evidence_id"]: EvidenceRef.model_validate(r) for r in rec["evidence"]})
    missing = []
    for block in parsed.blocks:
        for formula in block.formulas:
            if _FLATTENED_SCRIPT.search(formula.source_text) and any(
                span.block_id == block.block_id
                and span.start_char < formula.end_char
                and formula.start_char < span.end_char
                for batch in manifest.batches
                for span in batch.ranges
            ):
                missing.append(
                    f"第 {block.page_index + 1} 页 {block.block_id} 的公式可能含上下标或分式，需对照原页排版核验。"
                )
                break
    # Surface durable table-cell evidence from verified intermediate findings
    # even if synthesis chose another finding. Page/table fallback anchors only
    # describe regions where numeric validation was unavailable.
    for records_for_batch in state.results.values():
        for record in records_for_batch:
            for raw in record["evidence"]:
                if raw.get("table_locator"):
                    refs[raw["evidence_id"]] = EvidenceRef.model_validate(raw)
    for ref in tables:
        if ref.support_status == "unverified" and ref.table_locator is not None:
            refs.setdefault(ref.evidence_id, ref)
            label = ref.table_locator.table_label or "图表区域"
            missing.append(f"第 {(ref.page_index or 0) + 1} 页 {label} 无法核验到具体单元格。")
    if details.processed_source_chars != details.total_source_chars:
        missing.append("仍有未通过精读验证的原文范围，详见章节进度及剩余区间。")
    if not state.synthesis:
        missing.append("全文综合尚未通过验证。")
    elif len(state.synthesis) < 3:
        missing.append(f"本次综合仅有 {len(state.synthesis)} 条发现通过原文引用校验。")
    return PaperAnalysis(
        paper_id=paper_id,
        document_version_id=parsed.document_version_id,
        summary=render_claims(claims),
        paragraphs=claim_paragraphs(claims),
        **groups,
        evidence=list(refs.values()),
        missing_information=missing,
        coverage_details=details,
        coverage={
            "ratio": f"{details.coverage_ratio:.2f}",
            "processed": str(details.processed_sections),
            "total": str(details.total_sections),
        },
        synthesis_completed=bool(state.synthesis),
        usage=checkpoint.usage() if checkpoint else _request_usage(scope),
    )

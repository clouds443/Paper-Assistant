"""Durable, content-addressed full-source translation with atomic PDF publication."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from itertools import pairwise
from typing import Any

from filelock import FileLock, Timeout
from sqlalchemy import select

from paper_assistant.core.config import FULL_TRANSLATION_LIMIT
from paper_assistant.core.errors import NotFoundError
from paper_assistant.documents.continuations import continuation_contexts, continuation_links
from paper_assistant.documents.layout_regions import graphical_regions
from paper_assistant.documents.service import DocumentService
from paper_assistant.exports.chinese_edition import (
    EDITION_REVISION,
    EditionItem,
    render_edition,
)
from paper_assistant.exports.translated_pdf import (
    RENDERER_REVISION,
    LayoutUnsupported,
    layout_problems,
    render_translation,
)
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Artifact
from paper_assistant.infra.storage import ArtifactNotFoundError, ArtifactStore
from paper_assistant.jobs.publication import publication
from paper_assistant.providers.protocols import LLMProvider, ProviderError
from paper_assistant.providers.request_budget import RequestBudgetExceeded, request_budget_scope
from paper_assistant.research.edition_bibliography import joined_reference_translation
from paper_assistant.research.edition_footnotes import position_note_reference
from paper_assistant.research.edition_source_roles import author_ranges
from paper_assistant.research.edition_inventory import (
    edition_inventory,
    edition_items,
    edition_manifest,
    scoped_margin_regions,
)
from paper_assistant.research.edition_language import (
    EditionAuthorNames,
    EditionTerminology,
    borrowed_reference_clause,
    continued_reference_clause,
    edition_language_problems,
    reference_prefix_and_title,
    residual_term_spans,
)
from paper_assistant.research.translation import (
    TranslationService,
    formula_prose,
    formula_references_valid,
    formula_repair_needed,
    guard_translation,
    translation_manifest,
)
from paper_assistant.research.translation_reviews import build_translation_reviews
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.documents import ParsedBlock, ParsedDocument
from paper_assistant.schemas.reading_scope import BlockSelection, FullDocument, ReadingScope
from paper_assistant.schemas.research import AlignedSegment, AlignedTranslation, TermEntry
from paper_assistant.schemas.translation_artifacts import TranslationReviewItem
from paper_assistant.skills.runner import BudgetExhaustedError, SkillContext


def _bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _trim_split_word_overlap(left_source: str, right_source: str, left: str, right: str) -> str:
    """Remove an echoed clause only across a verified unfinished source sentence."""
    if re.search(r"[.!?;:]$", left_source.rstrip()):
        return left
    split_word = bool(re.search(r"[a-z]-$", left_source.strip()) and re.match(r"^[a-z]", right_source))
    tail = left.rstrip(" 。；，！？")
    # A short filler can precede the repeated predicate of a hyphenated word.
    starts = (0, 2) if split_word and right.startswith("表现") else (0,)
    for start in starts:
        head = re.match(r"[\u3400-\u9fff]+", right[start:])
        if not head:
            continue
        for n in range(min(len(head[0]), len(tail)-1), 4 if split_word else 6, -1):
            if tail.endswith(head[0][:n]) and re.search(r"[\u3400-\u9fff]", tail[:-n]):
                return tail[:-n]
    return left


def _parse_payload(parsed: ParsedDocument) -> dict[str, Any]:
    # Empty additive schema fields must not invalidate paid legacy checkpoints.
    value = parsed.model_dump(mode="json")
    for block in value["blocks"]:
        if not block.get("formulas"):
            block.pop("formulas", None)
    for key in ("ocr_pages", "ocr_engine"):
        if not value.get(key):
            value.pop(key, None)
    return value


def _bibliography_starts(text: str) -> list[int]:
    """Keep each author's initials and title inside one numbered reference."""
    if not re.match(r"^\s*\[\d+\]\s+[A-Z]\.", text):
        return []
    markers = list(re.finditer(r"(?<!\S)\[(\d+)\]\s+(?=[A-Z])", text))
    numbers = [int(m[1]) for m in markers]
    if len(numbers) < 3 or any(b != a + 1 for a, b in pairwise(numbers)):
        return []
    return [m.start() for m in markers[1:]]


def _refine_author_year_units(units, model_blocks, contexts, parsed, completed, terminology):
    """Split a pending dense bibliography chunk, preserving its validated historical neighbours."""
    refined, blocks = [], []
    starts_by_block = {}
    for unit, model in zip(units, model_blocks, strict=True):
        parent = unit["block_id"]
        if parent not in starts_by_block:
            starts_by_block[parent] = [start for start, _ in author_ranges(parsed.block(parent).text)]
        left, right = unit["start_char"], unit["end_char"]
        starts = [p for p in starts_by_block[parent] if left <= p < right]
        key = unit["unit_id"]
        split = len(starts) >= 3 and not model.formulas
        saved = completed.get(key)
        if split and saved and saved.get("context_sha256") == unit.get("context_sha256"):
            translated = terminology.readable_spellings(model.text, saved["translated"])
            names = terminology.identifiers.in_source(model.text)
            split = bool(edition_language_problems(model.text, translated, names)
                         or terminology.problems(model.text, translated))
        if not split:
            refined.append(unit)
            blocks.append(model)
            continue
        boundaries = [left, *(p for p in starts if p > left), right]
        context = contexts.get(key)
        for a, b in pairwise(boundaries):
            text = model.text[a-left:b-left]
            child = "u-" + _digest(_bytes([key, a, b, text]))[:40]
            entry = {"block_id": parent, "unit_id": child, "page_index": model.page_index,
                     "start_char": a, "end_char": b}
            if context:
                edge = context.model_copy(update={"before": context.before if a == left else [],
                                                  "after": context.after if b == right else []})
                if edge.before or edge.after:
                    contexts[child] = edge
                    entry["context"] = edge.model_dump(mode="json")
                    entry["context_sha256"] = _digest(_bytes(entry["context"]))
            refined.append(entry)
            blocks.append(model.model_copy(update={"block_id": child, "text": text}))
    return refined, blocks


class TranslationPipeline:
    def __init__(self, database: Database, store: ArtifactStore, documents: DocumentService, provider: LLMProvider) -> None:
        self.database, self.store, self.documents = database, store, documents
        self.translator = TranslationService(provider)

    def run(self, ctx: SkillContext, paper_id: str, parsed: ParsedDocument, *,
            target_language: str = "zh-CN", max_batches: int = FULL_TRANSLATION_LIMIT, scope: ReadingScope | None = None,
            max_llm_calls: int | None = None, margin_source: ParsedDocument | None = None) -> AlignedTranslation:
        if max_llm_calls is not None and (type(max_llm_calls) is not int or max_llm_calls < 0):
            raise ValueError("max_llm_calls must be a nonnegative integer")
        key = _digest(_bytes({"paper": paper_id, "parsed": _parse_payload(parsed),
                              "language": target_language, "scope": (scope or FullDocument()).model_dump()}))
        directory = self.store.artifacts_root(ctx.project_id) / ".translation-locks"
        directory.mkdir(parents=True, exist_ok=True)
        lock = FileLock(directory / (key + ".lock"), timeout=0)
        try:
            lock.acquire()
        except Timeout:
            return AlignedTranslation(
                paper_id=paper_id, document_version_id=parsed.document_version_id,
                target_language=target_language, coverage={"stop_reason": "operation_busy"},
                warnings=["相同版本与范围已有翻译正在执行。请等待该任务完成，再检查已发布译本。"],
            )
        try:
            # Nested scopes share every physical dispatch, including transport
            # retries/schema repairs, without expanding a durable run/step cap.
            call_limit = FULL_TRANSLATION_LIMIT if max_llm_calls is None else min(max_llm_calls, FULL_TRANSLATION_LIMIT)
            with request_budget_scope(max_requests=call_limit):
                return self._run(ctx, paper_id, parsed, target_language=target_language,
                                 max_batches=max_batches, scope=scope, margin_source=margin_source)
        finally:
            lock.release()

    def _run(self, ctx: SkillContext, paper_id: str, parsed: ParsedDocument, *,
             target_language: str, max_batches: int, scope: ReadingScope | None,
             margin_source: ParsedDocument | None = None) -> AlignedTranslation:
        if self.documents.get_paper(paper_id).project_id != ctx.project_id:
            raise NotFoundError("paper not found in this project")
        ctx.ensure_not_cancelled()
        source, _ = self.documents.open_original(paper_id, parsed.document_version_id)
        source_hash = _digest(source.read_bytes())
        parse_hash = _digest(_bytes(_parse_payload(parsed)))
        scope = scope or FullDocument()
        chinese = target_language.lower() in {"zh", "zh-cn", "zh-hans"}
        full_chinese = chinese and isinstance(scope, FullDocument)
        renderer = EDITION_REVISION if full_chinese else RENDERER_REVISION
        graphics: list[EditionItem] = []
        source_blocks = {b.block_id: b for b in parsed.blocks}
        if full_chinese:
            # Live parser documents identify their full source extent; handcrafted
            # projections can describe only a subset and have no such provenance.
            recover = "total_pages_reported" in parsed.metadata
            if recover and int(parsed.metadata["total_pages_reported"]) != len(parsed.pages):
                raise ValueError("源 PDF 页数与全文解析清单不符")
            parsed, graphics = edition_inventory(source, parsed, recover_text=recover)
        try:
            context_enabled = tuple(int(part) for part in parsed.parser_version.split(".")) >= (1, 1, 5)
        except ValueError:
            context_enabled = False
        identity = {"scope": scope.model_dump(mode="json"), "paper_id": paper_id, "document_version_id": parsed.document_version_id,
                        "source_sha256": source_hash, "parse_sha256": parse_hash,
                        "target_language": target_language, "translation_revision": "2" if context_enabled else "1"}
        operation_id = _digest(_bytes(identity))
        metadata = {**identity, "operation_id": operation_id, "renderer_revision": renderer}
        scoped_margins = []
        if full_chinese:
            manifest = edition_manifest(parsed, graphics)
        else:
            protected = graphical_regions(source)
            manifest = translation_manifest(parsed, protected_regions=protected)
            if chinese:
                scoped_margins = scoped_margin_regions(parsed, margin_source or parsed, protected)
                by_id = {r["block_id"]: r for r in scoped_margins}
                for region in manifest:
                    if region["block_id"] in by_id:
                        region.update(**by_id[region["block_id"]], review_required=False)
                if scoped_margins:
                    renderer = f"{RENDERER_REVISION}-margins-{EDITION_REVISION}"
                    metadata["renderer_revision"] = renderer
        context_doc = parsed
        if full_chinese:
            labels = {r["block_id"] for r in manifest if r["action"] == "preserve" and r["reason"] == "figure_label"}
            context_doc = parsed.model_copy(update={"blocks": [b for b in parsed.blocks if b.block_id not in labels]})
        links = continuation_links(context_doc, selection=isinstance(scope, BlockSelection)) if context_enabled else []
        contexts = continuation_contexts(context_doc, links, selection=isinstance(scope, BlockSelection))
        # A region-policy fix reuses paid text but requires a fresh PDF/map pair.
        graphic_regions = [item.model_dump(mode="json") for item in graphics]
        policy: Any = {"regions": manifest, "continuations": [link.model_dump(mode="json") for link in links]}
        if full_chinese:
            policy["graphic_occurrences"] = graphic_regions
        elif scoped_margins:
            policy["publication_margins"] = scoped_margins
        elif not context_enabled:
            policy = manifest
        metadata["manifest_sha256"] = _digest(_bytes(policy))
        # Preserve geometry and character ranges even when a block exceeds the model batch size.
        units: list[dict[str, Any]] = []
        model_blocks = []
        unit_contexts = {}
        for region in manifest:
            if region["action"] != "translate":
                continue
            block = parsed.block(region["block_id"])
            assert block is not None
            try:
                formula_prose(block)
            except ValueError:
                # Keep invalid metadata attached to one pending unit. The service
                # rejects it before any raw formula can reach the provider.
                units.append({"unit_id": block.block_id, "block_id": block.block_id,
                              "start_char": 0, "end_char": len(block.text), "page_index": block.page_index})
                model_blocks.append(block)
                continue
            start = 0
            references = _bibliography_starts(block.text) if full_chinese else []
            while start < len(block.text):
                end = min(len(block.text), start + 1800)
                next_reference = next((offset for offset in references if offset > start), None)
                if next_reference is not None and next_reference <= end:
                    end = next_reference
                elif end < len(block.text):
                    boundaries = list(re.finditer(r"(?<=[.!?;])\s+|\n+", block.text[start:end]))
                    if boundaries and boundaries[-1].end() > 900:
                        end = start + boundaries[-1].end()
                # A formula is an indivisible original-PDF region. If it starts
                # this unit and exceeds the limit, include it whole (the prompt
                # contains only a small placeholder, never its raw math text).
                for formula in sorted(block.formulas, key=lambda value: value.start_char):
                    if formula.start_char < end < formula.end_char:
                        end = formula.start_char if formula.start_char > start else formula.end_char
                        break
                formulas = [formula.model_copy(update={
                    "start_char": formula.start_char-start, "end_char": formula.end_char-start,
                }) for formula in block.formulas if start <= formula.start_char and formula.end_char <= end]
                unit_id = block.block_id if len(block.text) <= 1800 else (
                    "u-" + _digest((block.block_id + ":" + str(start)).encode())[:40])
                original = source_blocks.get(block.block_id)
                if references or (original is not None and (original.text != block.text or original.formulas != block.formulas)):
                    # A corrected extraction keeps its reader anchor but must
                    # never reuse paid text for the old, incomplete wording.
                    spans = [(f.label, f.start_char, f.end_char) for f in formulas]
                    unit_id = "u-" + _digest(_bytes([block.block_id, start, block.text[start:end], spans]))[:40]
                units.append({"unit_id": unit_id, "block_id": block.block_id,
                                  "start_char": start, "end_char": end, "page_index": block.page_index})
                model_blocks.append(block.model_copy(update={"block_id": unit_id, "text": block.text[start:end], "formulas": formulas}))
                if block.block_id in contexts:
                    boundary_context = contexts[block.block_id].model_copy(update={
                        "before": contexts[block.block_id].before if start == 0 else [],
                        "after": contexts[block.block_id].after if end == len(block.text) else [],
                    })
                    if boundary_context.before or boundary_context.after:
                        unit_contexts[unit_id] = boundary_context
                start = end
        for unit in units:
            context = unit_contexts.get(unit["unit_id"])
            if context:
                unit["context"] = context.model_dump(mode="json")
                unit["context_sha256"] = _digest(_bytes(unit["context"]))
        part_pages = {part["page_index"] for r in manifest for part in r.get("source_parts", [])
                      if "page_index" in part}
        no_text_pages = [p.page_index for p in parsed.pages if p.page_index not in part_pages
                         and not any(b.text.strip() for b in parsed.blocks_for_page(p.page_index))]
        scan_pages = [int(n) for n in parsed.metadata.get("edition_unsegmented_scan_pages", "").split(",") if n]
        warnings = [f"第 {p+1} 页没有可读文本，需要 OCR；不能宣称全文翻译完成。" for p in no_text_pages]
        warnings.extend(f"原文区域 {r['block_id']} 可能包含公式或碎片，请对照原页复核。"
                        for r in manifest if r.get("review_required"))
        completed: dict[str, dict[str, Any]] = {}
        repair_feedback: dict[str, str] = {}
        repair_drafts: dict[str, dict[str, Any]] = {}
        # Supplemental lines are discovered anew from the source PDF. Their positional
        # IDs can be reassigned when a column or a rotated imprint is reconstructed.
        recovered_inputs = {
            model.block_id: _digest(_bytes([model.text, [f.model_dump(mode="json") for f in model.formulas]]))
            for unit, model in zip(units, model_blocks, strict=True) if unit["block_id"] not in source_blocks
        }
        author_names: dict[str, str] = {}
        prior_publication: dict[str, Any] | None = None
        glossary: dict[tuple[str, str], TermEntry] = {}
        with self.database.session() as session:
            rows = session.scalars(select(Artifact).where(
                Artifact.project_id == ctx.project_id,
                Artifact.kind.in_([ArtifactKind.TRANSLATION_CHECKPOINT.value,
                                   ArtifactKind.TRANSLATION_ALIGNMENT.value]),
            ).order_by(Artifact.created_at)).all()
            saved = [(r.id, r.kind, json.loads(r.provenance_json or "{}")) for r in rows]
        for artifact_id, kind, provenance in saved:
            if provenance.get("operation_id") != operation_id:
                continue
            if kind == ArtifactKind.TRANSLATION_CHECKPOINT.value:
                try:
                    data = self.store.read_json(ctx.project_id, artifact_id)
                except (ArtifactNotFoundError, json.JSONDecodeError):
                    # A missing historical receipt must not hide newer valid units.
                    continue
                completed.update({key: value for key, value in data["completed"].items()
                                  if isinstance(value, dict)
                                  and (key not in recovered_inputs
                                       or value.get("recovered_input_sha256") == recovered_inputs[key]
                                       or ("recovered_input_sha256" not in value
                                           and provenance.get("manifest_sha256") == metadata["manifest_sha256"]))
                                  and isinstance(value.get("translated"), str)
                                  and value["translated"].strip()
                                  and not re.search(r"\(cid:\d+\)|\ufffd", value["translated"])})
                repair_feedback.update({key: value for key, value in data.get("repair_feedback", {}).items()
                                        if isinstance(value, str) and (key not in recovered_inputs
                                            or provenance.get("manifest_sha256") == metadata["manifest_sha256"])})
                repair_drafts.update(data.get("repair_drafts", {}))
                author_names.update(data.get("author_names", {}))
                for raw_term in data.get("glossary", []):
                    term = TermEntry.model_validate(raw_term)
                    glossary[(term.source, term.target)] = term
            elif (provenance.get("renderer_revision") == renderer
                  and provenance.get("manifest_sha256") == metadata["manifest_sha256"]):
                prior_publication = {**provenance, "alignment_artifact_id": artifact_id}
        corpus_text = "\n".join(b.text for b in parsed.blocks) if chinese else ""
        identity_terms = EditionTerminology(corpus_text, ())
        if full_chinese:
            units, model_blocks = _refine_author_year_units(
                units, model_blocks, unit_contexts, parsed, completed, EditionTerminology(corpus_text, glossary.keys()))
        sources = {block.block_id: block for block in model_blocks}
        context_hashes = {unit["unit_id"]: unit.get("context_sha256") for unit in units}
        if full_chinese:
            refs = {r["block_id"]: [p["block_id"] for p in r["source_parts"]]
                    for r in manifest if r["kind"] == "reference" and len(r["source_parts"]) > 1}
            for unit in units:
                key = unit["unit_id"]
                parts = refs.get(unit["block_id"], [])
                if (key in completed or context_hashes[key] or not parts
                        or any(part not in source_blocks for part in parts)):
                    continue
                joined = joined_reference_translation([source_blocks[p] for p in parts], sources[key], completed)
                if joined:
                    completed[key] = {"translated": joined, "warnings": [], "reused_reference_parts": parts}
        completed = {key: value for key, value in completed.items()
                     if key in sources and formula_references_valid(sources[key], value["translated"])
                     and value.get("context_sha256") == context_hashes[key]}
        identifiers = identity_terms.identifiers
        if chinese:
            glossary = {key: term for key, term in glossary.items() if identifiers.glossary_entry_allowed(*key)}
        identifier_repairs = {key: value["identifier_repair"] for key, value in completed.items()
                              if "identifier_repair" in value}
        next_clauses = {}
        saved_reference_prefixes = {}
        if full_chinese:
            for left, right in pairwise(model_blocks):
                if right.page_index in (left.page_index, left.page_index + 1):
                    if clause := continued_reference_clause(left.text, right.text, identifiers):
                        next_clauses[left.block_id] = clause
        def check_saved_terms() -> None:
            terminology = EditionTerminology(corpus_text, glossary.keys())
            recovered = {}
            for key in list(completed):
                prose = formula_prose(sources[key])
                old = completed[key]["translated"]
                literal = terminology.restore_identifiers(prose, old)
                names = identifiers.in_source(prose)
                readable = terminology.readable_spellings(prose, literal) if full_chinese else literal
                identity_issues = identifiers.problems(prose, readable)
                issues = (edition_language_problems(prose, readable, names) + terminology.problems(prose, readable)
                          if full_chinese else identity_issues)
                if overlap := borrowed_reference_clause(readable, next_clauses.get(key, "")):
                    issues.append(overlap)
                    identifier_repairs[key] = "retranslate"
                    prefix, _ = reference_prefix_and_title(readable)
                    if prefix:
                        saved_reference_prefixes[key] = prefix
                if issues:
                    if identity_issues:
                        identifier_repairs[key] = "retranslate"
                    if len(issues) == 1 and issues[0].startswith("含未译英文") and residual_term_spans(prose, readable, names):
                        repair_drafts.setdefault(key, {
                            "translated": readable, "context_sha256": context_hashes[key],
                            "source_sha256": _digest(_bytes(sources[key].model_dump(mode="json"))),
                        })
                        repair_feedback.setdefault(key, "；".join(issues))
                    else:
                        repair_feedback[key] = "；".join(issues)
                    del completed[key]
                else:
                    completed[key]["translated"] = readable
                    if old != literal:
                        identifier_repairs[key] = "restored"
                        completed[key]["identifier_repair"] = "restored"
                        completed[key]["warnings"] = [f"{key}: {problem}"
                            for problem in guard_translation(sources[key], readable)]
                        recovered[key] = completed[key]
            if recovered:
                self.store.put_bytes(ctx.project_id, ArtifactKind.TRANSLATION_CHECKPOINT,
                    _bytes({**metadata, "completed": recovered}), metadata=metadata, run_id=ctx.run_id)
        if chinese:
            check_saved_terms()
        reused = len(completed)
        usage: dict[str, int] = {}
        stop_reason = "completed"

        def save_manifest() -> str:
            statuses = [{**u, "status": "translated" if u["unit_id"] in completed else "pending",
                         **({"identifier_repair": identifier_repairs[u["unit_id"]]} if u["unit_id"] in identifier_repairs else {})}
                        for u in units]
            value = {**metadata, "regions": manifest, "units": statuses,
                     "continuations": [link.model_dump(mode="json") for link in links],
                     "pages": [p.page_index for p in parsed.pages], "needs_ocr_pages": no_text_pages,
                     "coverage": {"total_units": len(units), "translated_units": len(completed),
                                  "preserved_regions": sum(r["action"] == "preserve" for r in manifest)},
                     "stop_reason": stop_reason}
            if full_chinese:
                value.update(graphic_occurrences=graphic_regions, needs_graphic_review_pages=scan_pages)
            elif scoped_margins:
                value["publication_margins"] = scoped_margins
            return self.store.put_bytes(ctx.project_id, ArtifactKind.TRANSLATION_MANIFEST,
                                        _bytes(value), metadata=metadata, run_id=ctx.run_id).artifact_id

        if scan_pages:
            stop_reason = "needs_source_regions" if not no_text_pages else "needs_ocr"
            pages = "、".join(str(p + 1) for p in scan_pages)
            return AlignedTranslation(paper_id=paper_id, document_version_id=parsed.document_version_id,
                target_language=target_language, operation_id=operation_id, manifest_artifact_id=save_manifest(),
                warnings=[*warnings, f"第 {pages} 页含整页扫描图，请核对图表边界及可读正文后生成全文译本。"],
                coverage={"total_units": len(units), "translated_units": len(completed), "reused_units": reused,
                          "total_pages": len(parsed.pages), "needs_ocr_pages": len(no_text_pages),
                          "stop_reason": stop_reason}, segments=[], glossary=[], usage={})
        manifest_id = save_manifest()
        # Refuse unreproducible page geometry BEFORE dispatching: a rotated or
        # cropped page would publish crops in the wrong place, and spending model
        # budget first would only make the refusal more expensive.
        problems = layout_problems(parsed)
        if problems:
            listed = "、".join(problems[:8])
            return AlignedTranslation(
                paper_id=paper_id, document_version_id=parsed.document_version_id,
                target_language=target_language, operation_id=operation_id,
                manifest_artifact_id=manifest_id, segments=[], glossary=[], warnings=[
                    f"该 PDF 存在无法精确排版的页面（{listed}{'…' if len(problems) > 8 else ''}）："
                    "页面旋转或 CropBox 与 MediaBox 不一致；本轮未调用模型、未发布 PDF。"
                    "此前已保存的译文仍在检查点中，版式修复后可复用。"],
                usage={},
                coverage={"total_units": len(units), "translated_units": 0, "reused_units": 0,
                          "preserved_regions": sum(r["action"] == "preserve" for r in manifest),
                          "total_pages": len(parsed.pages), "needs_ocr_pages": len(no_text_pages),
                          "stop_reason": "layout_unsupported"},
            )
        pending = [b for b in model_blocks if b.block_id not in completed]
        if full_chinese:
            terminology = EditionTerminology(corpus_text, glossary.keys())
            eligible_drafts = {}
            for block in pending:
                key = block.block_id
                saved_draft = repair_drafts.get(key)
                if not isinstance(saved_draft, dict):
                    continue
                draft = saved_draft.get("translated")
                if (saved_draft.get("source_sha256") != _digest(_bytes(block.model_dump(mode="json")))
                        or saved_draft.get("context_sha256") != context_hashes[key]
                        or not isinstance(draft, str) or not formula_references_valid(block, draft)):
                    continue
                prose = formula_prose(block)
                names = identifiers.in_source(prose)
                issues = edition_language_problems(prose, draft, names) + terminology.problems(prose, draft)
                if len(issues) == 1 and issues[0].startswith("含未译英文") and residual_term_spans(prose, draft, names):
                    eligible_drafts[key] = saved_draft
            repair_drafts = eligible_drafts
        # A sentence split by a page break must not share a batch with its other
        # half: the model merges them and moves formula placeholders across the
        # boundary (DFPS p0001-b005 → p0002-b080), which the guard then rejects.
        continuation_right = {link.right.block_id
                              for link in continuation_links(context_doc)
                              if link.decision == "accepted"}
        def prompt_chars(block: ParsedBlock) -> int:
            context = unit_contexts.get(block.block_id)
            return len(block.text) + (len(_bytes(context.model_dump(mode="json"))) if context else 0)

        def pending_batches(blocks: list[ParsedBlock]) -> list[list[ParsedBlock]]:
            groups: list[list[ParsedBlock]] = []
            current: list[ParsedBlock] = []
            for block in blocks:
                # A previous output moved or invented a formula. Retrying the same
                # neighbouring units together invites the same cross-block transfer.
                if formula_repair_needed(repair_feedback.get(block.block_id, "")):
                    groups.append([block])
                    current = []
                    continue
                if (not current or block.block_id in continuation_right or len(current) >= 8
                        or ((current[0].block_id in repair_drafts) != (block.block_id in repair_drafts))
                        or sum(prompt_chars(b) for b in current) + prompt_chars(block) > 6000):
                    current = []
                    groups.append(current)
                current.append(block)
            return groups

        batches = pending_batches(pending)
        primary_batches = len(batches)
        for index, batch in enumerate(batches):
            ctx.ensure_not_cancelled()
            if index >= max_batches:
                stop_reason = "batch_budget"
                break
            try:
                # Keep the scoped source ledger for context validation; requested
                # IDs still restrict provider output to this pending batch.
                batch_sources = {block.block_id: block for block in parsed.blocks}
                batch_sources.update({block.block_id: block for block in batch})
                batch_doc = parsed.model_copy(update={"blocks": list(batch_sources.values())})
                if batch[0].block_id in repair_drafts:
                    result = self.translator.repair_edition_terms(paper_id, batch_doc, batch,
                        {b.block_id: repair_drafts[b.block_id]["translated"] for b in batch},
                        target_language, unit_contexts, require_chinese_parts=any(
                            "返回词" in repair_feedback.get(b.block_id, "") for b in batch))
                else:
                    result = self.translator.translate(paper_id, batch_doc, [b.block_id for b in batch],
                        target_language=target_language, max_blocks=len(batch), contexts=unit_contexts,
                        edition_feedback={b.block_id: repair_feedback[b.block_id] for b in batch
                                          if b.block_id in repair_feedback} if full_chinese else None,
                        edition_glossary=list(glossary.values()) if full_chinese else None)
            except (BudgetExhaustedError, RequestBudgetExceeded):
                stop_reason = "call_budget"
                break
            except ProviderError as exc:
                stop_reason = "provider_error"
                warnings.append(f"模型服务中断（{exc.code}）；已完成译文已保存，可重试剩余单元。")
                break
            # Save successful units immediately; a missing model response is retried next time.
            batch_completed = {}
            batch_drafts = {}
            rejected: dict[str, str] = {}
            for term in result.glossary:
                glossary[(term.source, term.target)] = term
            current_terms = EditionTerminology(corpus_text, glossary.keys()) if full_chinese else None
            for segment in result.segments:
                if current_terms:
                    prose = formula_prose(sources[segment.block_id])
                    names = identifiers.in_source(prose)
                    if segment.block_id in saved_reference_prefixes:
                        prefix, title = reference_prefix_and_title(segment.translated)
                        if not prefix:
                            rejected[segment.block_id] = repair_feedback[segment.block_id]
                            continue
                        segment = segment.model_copy(update={"translated": saved_reference_prefixes[segment.block_id] + title})
                    issues = edition_language_problems(prose, segment.translated, names) + current_terms.problems(prose, segment.translated)
                    if overlap := borrowed_reference_clause(segment.translated, next_clauses.get(segment.block_id, "")):
                        issues.append(overlap)
                    if issues:
                        rejected[segment.block_id] = "；".join(issues)
                        if (len(issues) == 1 and issues[0].startswith("含未译英文")
                                and residual_term_spans(prose, segment.translated, names)):
                            batch_drafts[segment.block_id] = {
                                "translated": segment.translated,
                                "context_sha256": context_hashes[segment.block_id],
                                "source_sha256": _digest(_bytes(sources[segment.block_id].model_dump(mode="json"))),
                            }
                        continue
                batch_completed[segment.block_id] = {
                    "translated": segment.translated,
                    "warnings": [w for w in result.warnings if w.startswith(segment.block_id + ":")],
                }
                if segment.block_id in identifier_repairs:
                    identifier_repairs[segment.block_id] = "retranslated"
                    batch_completed[segment.block_id]["identifier_repair"] = "retranslated"
                if segment.block_id in recovered_inputs:
                    batch_completed[segment.block_id]["recovered_input_sha256"] = recovered_inputs[segment.block_id]
                context = unit_contexts.get(segment.block_id)
                if context:
                    batch_completed[segment.block_id]["context_sha256"] = _digest(_bytes(context.model_dump(mode="json")))
            if chinese:
                for warning in result.warnings:
                    unit_id, _, reason = warning.partition(": ")
                    if unit_id in sources and "标识校验" in reason:
                        rejected[unit_id] = reason
                    if unit_id in rejected and "术语位置" in reason:
                        rejected[unit_id] += "；" + reason
                    if unit_id in sources and (formula_repair_needed(reason) or "地址占位符" in reason):
                        rejected[unit_id] = reason
                    if unit_id in sources and "姓名占位符" in reason:
                        rejected[unit_id] = repair_feedback.get(unit_id, "").split("；姓名占位符")[0] + "；" + reason
            repair_feedback.update(rejected)
            repair_drafts.update(batch_drafts)
            if rejected and index < primary_batches:
                # Save successful siblings before this bounded, budgeted repair.
                batches.extend(pending_batches([b for b in batch if b.block_id in rejected]))
            self.store.put_bytes(ctx.project_id, ArtifactKind.TRANSLATION_CHECKPOINT,
                                 _bytes({**metadata, "completed": batch_completed,
                                         "repair_feedback": rejected,
                                         "repair_drafts": batch_drafts,
                                         "glossary": [t.model_dump() for t in result.glossary]}),
                                 metadata=metadata, run_id=ctx.run_id)
            completed.update(batch_completed)
            warnings.extend(w for w in result.warnings if w.partition(": ")[0] not in rejected)
            for key, amount in result.usage.items():
                usage[key] = usage.get(key, 0) + amount
            manifest_id = save_manifest()
        remaining_surnames: set[str] = set()
        if full_chinese:
            check_saved_terms()
            if units and len(completed) == len(units) and not no_text_pages:
                author_index = EditionAuthorNames(corpus_text)
                needed = set().union(*(author_index.needed(formula_prose(sources[key]), value["translated"])
                                       for key, value in completed.items()))
                remaining_surnames = needed - author_names.keys()
                if remaining_surnames and max_batches > 0:
                    ctx.ensure_not_cancelled()
                    try:
                        # A single bounded batch per run participates in the physical provider budget.
                        recovered, name_usage = self.translator.translate_surnames(
                            sorted(remaining_surnames)[:96], publishers=author_index.publishers)
                        for key, amount in name_usage.items():
                            usage[key] = usage.get(key, 0) + amount
                        if recovered:
                            self.store.put_bytes(ctx.project_id, ArtifactKind.TRANSLATION_CHECKPOINT,
                                _bytes({**metadata, "completed": {}, "author_names": recovered}),
                                metadata=metadata, run_id=ctx.run_id)
                            author_names.update(recovered)
                            remaining_surnames.difference_update(recovered)
                    except (BudgetExhaustedError, RequestBudgetExceeded):
                        stop_reason = "call_budget"
                    except ProviderError as exc:
                        stop_reason = "provider_error"
                        warnings.append(f"书目名称翻译中断（{exc.code}）。")
                if remaining_surnames:
                    if stop_reason == "completed":
                        stop_reason = "missing_author_names" if max_batches > 0 else "batch_budget"
                    warnings.append(f"尚有 {len(remaining_surnames)} 个书目名称待翻译。原译文已保存，再次提交可继续。")
                for key, value in completed.items():
                    value["translated"] = author_index.apply(formula_prose(sources[key]), value["translated"], author_names)
        warnings.extend(f"{key}: {issue}" for key, issue in repair_feedback.items()
                        if key in sources and key not in completed)
        if len(completed) < len(units):
            if stop_reason == "completed":
                stop_reason = "missing_units"
            warnings.append(f"已翻译 {len(completed)}/{len(units)} 个单元；再次提交相同版本及范围可继续。")
        if no_text_pages:
            stop_reason = "needs_ocr"
        elif not units:
            # A scanned or CID-encoded paper has nothing translatable. Reporting
            # "completed" here would be a fake completion: no PDF is published.
            stop_reason = "no_translatable_text"
            warnings.append("该版本没有可翻译的正文（可能整篇为图像或 CID 编码），未发布排版 PDF；"
                            "请先 OCR 或确认原文可提取。")
        by_block: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for unit in units:
            value = completed.get(unit["unit_id"])
            if value:
                if full_chinese:
                    value["translated"] = position_note_reference(
                        sources[unit["unit_id"]], value["translated"], glossary.keys())
                by_block[unit["block_id"]].append((unit["start_char"], value["translated"]))
                warnings.extend(unit["unit_id"] + ": " + problem
                                for problem in guard_translation(sources[unit["unit_id"]], value["translated"]))
        translated = {key: "\n".join(value for _, value in sorted(parts))
                      for key, parts in by_block.items()}
        if full_chinese:
            for link in links:
                left, right = link.left.block_id, link.right.block_id
                if left in translated and right in translated and link.decision == "accepted":
                    translated[left] = _trim_split_word_overlap(
                        parsed.block(left).text, parsed.block(right).text, translated[left], translated[right])
        segments = []
        for block in parsed.blocks:
            if block.block_id in translated:
                text = translated[block.block_id]
                segments.append(AlignedSegment(block_id=block.block_id, page_index=block.page_index,
                                                original=block.text, translated=text, section_path=block.section_path))
        manifest_id = save_manifest()
        metadata["translations_sha256"] = _digest(_bytes({
            key: value["translated"] for key, value in sorted(completed.items())
        }))
        output = AlignedTranslation(
            paper_id=paper_id, document_version_id=parsed.document_version_id, target_language=target_language,
            operation_id=operation_id, manifest_artifact_id=manifest_id, segments=segments,
            glossary=list(glossary.values()),
            warnings=list(dict.fromkeys(warnings)), usage=usage,
            coverage={"total_units": len(units), "translated_units": len(completed), "reused_units": reused,
                      "identifier_repaired_units": sum(v == "restored" for v in identifier_repairs.values()),
                      "identifier_retranslated_units": sum(v == "retranslated" for v in identifier_repairs.values()),
                      "preserved_regions": sum(r["action"] == "preserve" for r in manifest),
                      "total_pages": len(parsed.pages), "needs_ocr_pages": len(no_text_pages),
                      "stop_reason": stop_reason},
        )
        if not units or len(completed) != len(units) or no_text_pages or remaining_surnames:
            return output
        if prior_publication and prior_publication.get("translations_sha256") == metadata["translations_sha256"]:
            # An unavailable publication can be rebuilt from valid saved text.
            try:
                self.store.resolve(ctx.project_id, prior_publication["pdf_artifact_id"])
                prior_mapping = self.store.read_json(ctx.project_id, prior_publication["alignment_artifact_id"])
            except (ArtifactNotFoundError, json.JSONDecodeError):
                pass
            else:
                output.pdf_artifact_id = prior_publication["pdf_artifact_id"]
                output.alignment_artifact_id = prior_publication["alignment_artifact_id"]
                if "review_items" in prior_mapping:
                    output.review_items = [TranslationReviewItem.model_validate(r) for r in prior_mapping["review_items"]]
                else:
                    output.review_items = build_translation_reviews(manifest, prior_mapping["anchors"], output.warnings, units)
                return output
        ctx.ensure_not_cancelled()
        if _digest(source.read_bytes()) != source_hash:
            raise ValueError("source PDF changed during translation")
        try:
            if full_chinese:
                items = edition_items(parsed, graphics, translated)
                pdf_bytes, alignment = render_edition(source, items, pair_adjacent=False)
            elif scoped_margins:
                pdf_bytes, alignment = render_translation(source, parsed, translated, publication_margins=scoped_margins)
            else:
                pdf_bytes, alignment = render_translation(source, parsed, translated)
        except LayoutUnsupported as exc:
            # Retrying cannot fix rotated/cropped page geometry: say so instead of
            # promising a re-render, and keep the saved translations.
            output.coverage["stop_reason"] = "layout_unsupported"
            output.warnings.append("译文已保存；该 PDF 的页面几何暂不支持排版，未发布 PDF：" + str(exc)[:200])
            return output
        except ValueError as exc:
            output.coverage["stop_reason"] = "layout_error"
            output.warnings.append("译文已保存，PDF 排版尚未发布：" + str(exc)[:160])
            return output
        from io import BytesIO

        from pypdf import PdfReader
        if len(PdfReader(BytesIO(pdf_bytes)).pages) != len(alignment["pages"]):
            raise ValueError("PDF and alignment page counts differ")
        anchored = {a["block_id"] for a in alignment["anchors"]}
        expected = {item.id for item in items} if full_chinese else set(translated)
        if full_chinese:
            expected.update(part for item in items for part in item.display_parts)
        if anchored != expected:
            raise ValueError("PDF alignment does not cover all translated blocks")
        pdf_descriptor = self.store.put_bytes(
            ctx.project_id, ArtifactKind.TRANSLATED_PDF, pdf_bytes,
            metadata=metadata, run_id=ctx.run_id, register=False)
        # Register the pair in one fenced DB transaction. Never expose a PDF without its map.
        with publication(self.database, project_id=ctx.project_id, run_id=ctx.run_id):
            pdf_descriptor = self.store.publish(pdf_descriptor)
            output.review_items = build_translation_reviews(manifest, alignment["anchors"], output.warnings, units)
            review_items = [review.model_dump(mode="json") for review in output.review_items]
            alignment.update({**metadata, "project_id": ctx.project_id, "pdf_artifact_id": pdf_descriptor.artifact_id,
                              "manifest_artifact_id": manifest_id, "review_items": review_items})
            aligned = self.store.put_bytes(
                ctx.project_id, ArtifactKind.TRANSLATION_ALIGNMENT, _bytes(alignment),
                metadata={**metadata, "pdf_artifact_id": pdf_descriptor.artifact_id,
                          "manifest_artifact_id": manifest_id, "review_items": review_items,
                          "status": "needs_review" if output.warnings else "completed"},
                run_id=ctx.run_id)
        output.pdf_artifact_id = pdf_descriptor.artifact_id
        output.alignment_artifact_id = aligned.artifact_id
        return output

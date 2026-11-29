"""Bounded model extraction and original-document validation for graph drafts."""

from __future__ import annotations

import json
import re
from typing import Any

from paper_assistant.core.errors import AppError
from paper_assistant.documents.service import DocumentService
from paper_assistant.providers.protocols import GenerationBudget, LLMProvider, ModelMessage
from paper_assistant.research.citations import CitationService
from paper_assistant.research.context import build_context
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.evidence import Claim, EvidenceRef
from paper_assistant.schemas.graph import GraphExtractionDraft
from paper_assistant.schemas.research import PaperAnalysis


def validate_extraction(
    draft: GraphExtractionDraft,
    *,
    paper_id: str,
    project_id: str,
    documents: DocumentService | None,
    retrieval: RetrievalService | None,
) -> GraphExtractionDraft:
    """Revalidate even manual IDs; never trust model-supplied source/quote fields."""
    allowed = retrieval.allowed_versions(project_id, [paper_id]) if retrieval else {}
    if documents and allowed:
        try:
            current = documents.get_parsed_document(paper_id)
            allowed = {
                key: value for key, value in allowed.items() if key == current.document_version_id
            }
        except AppError:
            allowed = {}
    refs = list(draft.evidence)
    known = {ref.evidence_id for ref in refs}
    warnings = list(draft.warnings)
    # Manual input historically contains IDs only. Resolve those against the stored
    # selected source, then apply exactly the same citation checks as explicit refs.
    for relation in draft.relations:
        for evidence_id in relation.evidence_ids:
            if evidence_id in known:
                continue
            match = re.fullmatch(r"([^:]+):([^:]+):(\d+)-(\d+)", evidence_id)
            if not match or not documents:
                continue
            version, block_id, start, end = match.groups()
            if allowed.get(version) != paper_id:
                continue
            try:
                parsed = documents.get_parsed_document(paper_id, version)
                block = parsed.block(block_id)
                start, end = int(start), int(end)
                if block is None or not 0 <= start < end <= len(block.text) or end - start > 2000:
                    continue
                refs.append(
                    EvidenceRef(
                        evidence_id=evidence_id,
                        source_id=paper_id,
                        document_version_id=version,
                        block_id=block_id,
                        page_index=block.page_index,
                        start_char=start,
                        end_char=end,
                        quote=block.text[start:end],
                        source_level="full_text",
                        support_status="supports",
                    )
                )
                known.add(evidence_id)
            except AppError:
                continue
    valid = []
    used = set()
    for index, relation in enumerate(draft.relations):
        claim = Claim(
            id=f"relation-{index}",
            text=f"{'paper' if relation.source == paper_id else relation.source} {relation.type} {'paper' if relation.target == paper_id else relation.target}",
            kind="reported_fact",
            evidence_ids=relation.evidence_ids,
            support_status="supported" if relation.evidence_ids else "unsupported",
        )
        check = CitationService(documents).validate(
            [claim], refs, corpus_version_ids=set(allowed), source_by_version=allowed
        )
        selected = [ref for ref in refs if ref.evidence_id in relation.evidence_ids]
        reason = None
        if claim.id not in check.valid_claim_ids or any(
            ref.source_id != paper_id for ref in selected
        ):
            reason = "evidence is invalid or outside the selected paper/version"
        elif any(ref.source_level != relation.source_level for ref in selected):
            reason = "evidence source level does not match the relation"
        elif relation.type == "CITES":
            # A matching quotation/similarity is insufficient. Only a stored reference
            # block explicitly naming the target can support this conservative path.
            reference = False
            for ref in selected:
                if ref.source_level != "full_text" or documents is None:
                    continue
                parsed = documents.get_parsed_document(paper_id, ref.document_version_id)
                block = parsed.block(ref.block_id or "")
                if block is None:
                    continue
                section = (
                    " ".join(block.section_path)
                    if isinstance(block.section_path, list)
                    else str(block.section_path or "")
                )
                if (
                    re.search(r"references|bibliography", section, re.I)
                    and relation.target.casefold() in ref.quote.casefold()
                ):
                    reference = True
            if not reference:
                reason = "CITES requires an explicit stored reference relationship"
        if reason:
            warnings.append(f"{relation.type}: {reason}")
        else:
            valid.append(relation)
            used.update(relation.evidence_ids)
    if not valid:
        warnings.append("no usable relations survived evidence validation")
    return draft.model_copy(
        update={
            "relations": valid,
            "evidence": [ref for ref in refs if ref.evidence_id in used],
            "warnings": list(dict.fromkeys(warnings)),
        }
    )


class GraphExtractionService:
    def __init__(
        self, retrieval: RetrievalService, provider: LLMProvider, documents: DocumentService
    ) -> None:
        self.retrieval, self.provider, self.documents = retrieval, provider, documents

    def extract(
        self, *, project_id: str, paper_id: str, analysis: PaperAnalysis | None = None
    ) -> tuple[GraphExtractionDraft, dict[str, int]]:
        allowed = self.retrieval.allowed_versions(project_id, [paper_id])
        context_warnings = []
        if analysis is not None:
            current = self.documents.get_parsed_document(paper_id)
            allowed = {
                version: source
                for version, source in allowed.items()
                if version == current.document_version_id
            }
            if (
                analysis.paper_id != paper_id
                or allowed.get(analysis.document_version_id) != paper_id
            ):
                raise ValueError("analysis does not belong to the selected paper/version")
            # Validate the complete bound evidence set before selecting a prompt subset;
            # otherwise conflicting/foreign refs outside the cap can contaminate context.
            all_refs = list(analysis.evidence)
            check = CitationService(self.documents).validate(
                [], all_refs, corpus_version_ids=set(allowed), source_by_version=allowed
            )
            invalid = set(check.report.invalid_evidence_ids)
            refs: list[EvidenceRef] = []
            seen = set()
            used_chars = 0
            for ref in all_refs:
                if (
                    ref.evidence_id in invalid
                    or ref.source_id != paper_id
                    or ref.source_level != "full_text"
                    or ref.evidence_id in seen
                ):
                    continue
                if len(refs) >= 40 or used_chars + len(ref.quote) > 20000:
                    continue
                refs.append(ref)
                seen.add(ref.evidence_id)
                used_chars += len(ref.quote)
            claims = [
                *analysis.contributions,
                *analysis.method_components,
                *analysis.experimental_findings,
                *analysis.author_limitations,
            ]
            check = CitationService(self.documents).validate(
                claims, refs, corpus_version_ids=set(allowed), source_by_version=allowed
            )
            valid_claims = set(check.valid_claim_ids)
            safe_claims: list[dict[str, Any]] = []
            for claim in claims:
                if (
                    claim.id not in valid_claims
                    or not claim.evidence_ids
                    or claim.kind != "reported_fact"
                    or claim.support_status != "supported"
                    or not set(claim.evidence_ids) <= seen
                ):
                    continue
                candidate = [*safe_claims, claim.model_dump(mode="json")]
                if len(json.dumps(candidate, ensure_ascii=False)) <= 8000:
                    safe_claims = candidate
            # Never forward uncited summary/research_question/paragraph prose. Context
            # consists solely of validated dependent claims, including scope/limitations.
            prompt = json.dumps({"validated_claims": safe_claims}, ensure_ascii=False)
            if invalid or len(safe_claims) != len(claims):
                context_warnings.append("bound analysis evidence/claims filtered before prompting")
        else:
            context = build_context(
                self.retrieval.search(
                    "proposed method dataset evaluation metric task",
                    project_id=project_id,
                    paper_ids=[paper_id],
                    top_k=12,
                    token_budget=6000,
                )
            )
            check = CitationService(self.documents).validate(
                [], context.evidence, corpus_version_ids=set(allowed), source_by_version=allowed
            )
            invalid = set(check.report.invalid_evidence_ids)
            refs = [ref for ref in context.evidence if ref.evidence_id not in invalid]
            prompt = "Validated original evidence only."
        if not refs:
            return GraphExtractionDraft(warnings=["no validated original evidence available"]), {}
        # Only the allowlisted original evidence is included; a bound analysis supplies
        # context, never additional citable IDs or relation facts.
        messages = [
            ModelMessage.system(
                "Extract entities and relations ONLY from the supplied original evidence. "
                "Use the exact evidence_ids. Paper source is the supplied paper_id. "
                "Preserve conditions and scope in entity labels; never generalize results. "
                "Do not infer CITES from similarity. Unsupported relations must be omitted. "
                "Return GraphExtractionDraft; do not generate evidence objects."
            ),
            ModelMessage.user(
                f"paper_id={paper_id}\nContext (not additional evidence):\n{prompt}\n"
                + "\nOriginal evidence:\n"
                + "\n".join(f"[{r.evidence_id}] {r.quote}" for r in refs)
            ),
        ]
        result = self.provider.generate_structured(
            messages,
            GraphExtractionDraft,
            budget=GenerationBudget(max_output_tokens=2500, max_repairs=1),
            schema_name="GraphExtractionDraft",
        )
        # Never allow a generated relation to cite evidence outside this extraction's
        # actual prompt, even when an ID would resolve elsewhere in the same paper.
        allowed_ids = {ref.evidence_id for ref in refs}
        draft = result.data
        rejected = [rel for rel in draft.relations if not set(rel.evidence_ids) <= allowed_ids]
        draft = draft.model_copy(
            update={
                "evidence": refs,
                "relations": [rel for rel in draft.relations if rel not in rejected],
                "warnings": [
                    *draft.warnings,
                    *context_warnings,
                    *(["relations cited evidence outside extraction context"] if rejected else []),
                ],
            }
        )
        return validate_extraction(
            draft,
            paper_id=paper_id,
            project_id=project_id,
            documents=self.documents,
            retrieval=self.retrieval,
        ), result.usage.model_dump()

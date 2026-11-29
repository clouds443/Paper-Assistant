"""Deterministic citation validation.

Checks that do not need a model:

* every referenced ``evidence_id`` exists in the supplied evidence set;
* every source belongs to the frozen corpus (version ids) of this run;
* ``full_text`` evidence really points at a block and a page, and the quote is
  present in that block's stored text;
* numbers written in a claim also appear in the cited quotes -- this is what
  catches "91.2%" turning into "92.1%".

A structurally valid citation is not proof of semantic support; the report records
that limitation instead of claiming it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from paper_assistant.core.errors import AppError
from paper_assistant.core.logging import get_logger
from paper_assistant.documents.service import DocumentService
from paper_assistant.research.equation_qa import qa_evidence_text
from paper_assistant.research.equation_sources import original_equation_sources
from paper_assistant.research.source_sentences import normalize_decimal_spacing
from paper_assistant.research.table_claims import check_table_relations, verified_difference_numbers
from paper_assistant.research.table_sources import original_table_sources
from paper_assistant.schemas.documents import ParsedDocument
from paper_assistant.schemas.evidence import Claim, EvidenceRef, ValidationReport

logger = get_logger(__name__)

# ASCII identifier prefixes (F1, SQuAD2.0) are not measurements. CJK text and
# unit suffixes may directly touch a value; never backtrack a decimal to an integer.
_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])-?\d+(?:[.,]\d+)*%?")
_SYMBOL_DEFINITION = re.compile(
    r"(?:[A-Za-zα-ωΑ-Ωϵθ}\d$]|符号|变量|参数)\s*(?:被?定义为|表示|代表|指的是)|"
    r"(?:文中|作者).{0,18}(?:定义|将.{1,20}称为)|"
    r"\b(?:denotes?|represents?|stands for|is defined as|authors? define)\b", re.I,
)


@dataclass
class CitationCheck:
    report: ValidationReport
    valid_claim_ids: list[str] = field(default_factory=list)
    invalid_claim_ids: list[str] = field(default_factory=list)
    value_mismatch_claim_ids: list[str] = field(default_factory=list)
    ungrounded_definition_ids: list[str] = field(default_factory=list)


class CitationService:
    def __init__(self, documents: DocumentService | None = None) -> None:
        self._documents = documents

    def validate(
        self,
        claims: list[Claim],
        evidence: list[EvidenceRef],
        *,
        corpus_version_ids: set[str] | None = None,
        parsed_documents: dict[str, ParsedDocument] | None = None,
        source_by_version: dict[str, str] | None = None,
        require_evidence_for_facts: bool = True,
        table_question: str = "",
    ) -> CitationCheck:
        by_id = {item.evidence_id: item for item in evidence}
        invalid_ids: list[str] = []
        cross_corpus: list[str] = []
        findings: list[str] = []
        valid: list[str] = []
        invalid: list[str] = []
        mismatched: list[str] = []
        ungrounded_definitions: list[str] = []
        originals: dict[tuple[str, str | None], ParsedDocument | None] = {}
        catalogues: dict[tuple[str,str | None], list[EvidenceRef]] = {}
        equations: dict[tuple[str, str | None], list[EvidenceRef]] = {}

        for evidence_id, item in by_id.items():
            problems: list[str] = []
            if any(other != item for other in evidence if other.evidence_id == evidence_id):
                problems.append("conflicting duplicate evidence id")
            if corpus_version_ids is not None and item.document_version_id not in corpus_version_ids:
                cross_corpus.append(evidence_id)
                problems.append("evidence is outside the frozen corpus")
            if source_by_version is not None and source_by_version.get(item.document_version_id or "") != item.source_id:
                problems.append("source does not own the document version")
            if item.source_level == "full_text":
                if self._documents is None and source_by_version is None:
                    problems.append("source ownership is unavailable; evidence cannot be verified")
                document = (parsed_documents or {}).get(item.document_version_id or "")
                if self._documents is not None:
                    key = (item.source_id, item.document_version_id)
                    if key not in originals:
                        try:
                            originals[key] = self._documents.get_parsed_document(item.source_id, item.document_version_id)
                        except AppError:
                            originals[key] = None
                    document = originals[key]
                    if document is None:
                        problems.append("source/version cannot be resolved from stored documents")
                if document is None:
                    problems.append("stored original is unavailable; evidence cannot be verified")
                else:
                    if document.document_version_id != item.document_version_id:
                        problems.append("stored document version does not match")
                    key = (item.source_id,item.document_version_id)
                    if item.equation_locator or item.evidence_id.startswith("eq:"):
                        if key not in equations:
                            equations[key] = original_equation_sources(self._documents, document, item.source_id)
                        if item not in equations[key]:
                            problems.append("equation locator differs from the original PDF")
                    if key not in catalogues and (item.table_locator or any(_numbers(c.text) for c in claims)):
                        catalogues[key] = original_table_sources(self._documents,document,item.source_id)
                    if item.table_locator and item not in catalogues.get(key,[]):
                        problems.append("table locator differs from the original PDF")
                    block = document.block(item.block_id or "")
                    if item.table_locator and item.table_locator.precision=="page":
                        pass  # A navigation-only fallback can never support a claim.
                    elif block is None:
                        problems.append("block does not exist in the stored version")
                    else:
                        if item.page_index != block.page_index:
                            problems.append("page does not match the stored block")
                        start, end = item.start_char, item.end_char
                        expected_id = f"{item.document_version_id}:{item.block_id}:{start}-{end}"
                        if not item.equation_locator and item.evidence_id != expected_id:
                            problems.append("evidence id does not resolve to the declared locator")
                        if start is None or end is None or not 0 <= start < end <= len(block.text):
                            problems.append("character span is missing or outside the stored block")
                        elif item.quote != block.text[start:end]:
                            problems.append("quote does not match the stored character span")
            if problems:
                invalid_ids.append(evidence_id)
                findings.extend(f"{evidence_id}: {problem}" for problem in problems)

        for claim in claims:
            cited = [by_id[eid] for eid in claim.evidence_ids if eid in by_id]
            if (claim.kind == "reported_fact" and cited and all(r.equation_locator for r in cited)
                    and _SYMBOL_DEFINITION.search(claim.text)):
                findings.append(f"{claim.id}: symbol definition requires a cited source in the surrounding prose")
                invalid.append(claim.id)
                ungrounded_definitions.append(claim.id)
                continue
            source_keys = {(ref.source_id, ref.document_version_id) for ref in cited}
            catalogue = [r for key in source_keys for r in catalogues.get(key, [])]
            if catalogue and _numbers(claim.text):
                prose = "。".join([claim.text,claim.scope,*claim.limitations])
                compatible, linked = check_table_relations(prose,cited,catalogue,table_question)
                if not compatible:
                    findings.append(f"{claim.id}: value disagrees with the cited table row, column or condition")
                    invalid.append(claim.id)
                    mismatched.append(claim.id)
                    continue
                for ref in linked:
                    if ref.evidence_id not in by_id:
                        evidence.append(ref)
                    elif not by_id[ref.evidence_id].table_locator:
                        evidence[evidence.index(by_id[ref.evidence_id])] = ref
                    by_id[ref.evidence_id] = ref
                    if ref.evidence_id not in claim.evidence_ids:
                        claim.evidence_ids.append(ref.evidence_id)
            missing = [item for item in claim.evidence_ids if item not in by_id]
            if missing:
                invalid_ids.extend(missing)
                findings.append(
                    f"{claim.id}: unknown evidence ids " + ", ".join(sorted(missing)[:5])
                )
            if (
                claim.kind == "reported_fact"
                and not claim.evidence_ids
                and require_evidence_for_facts
            ):
                findings.append(f"{claim.id}: reported fact has no evidence")
                invalid.append(claim.id)
                continue

            if claim.evidence_ids:
                quote_numbers: set[str] = set()
                for evidence_id in claim.evidence_ids:
                    cited = by_id.get(evidence_id)
                    if cited is None:
                        continue
                    quote_numbers.update(_numbers(qa_evidence_text(cited)))
                claim_numbers = _numbers(claim.text)
                verified_derived = verified_difference_numbers(claim.text,[by_id[eid] for eid in claim.evidence_ids if eid in by_id])
                quote_numbers.update(_numbers(" ".join(verified_derived)))
                changed = {number for number in claim_numbers if number not in quote_numbers}
                if changed:
                    findings.append(
                        f"{claim.id}: claim numbers absent from cited quotes: "
                        + ", ".join(sorted(changed))
                    )
                    mismatched.append(claim.id)
                    invalid.append(claim.id)
                    continue

            bad_evidence = any(item in invalid_ids for item in claim.evidence_ids)
            incompatible_support = any(
                by_id[item].support_status in {"contradicts", "unverified"}
                or (claim.support_status == "supported" and by_id[item].support_status == "partial")
                for item in claim.evidence_ids if item in by_id
            )
            if missing or bad_evidence or incompatible_support or claim.support_status in {"unsupported", "conflicting"}:
                invalid.append(claim.id)
            else:
                valid.append(claim.id)

        fully_supported = sum(
            claim.id in valid and claim.kind == "reported_fact" and claim.support_status == "supported"
            for claim in claims
        )
        report = ValidationReport(
            total_claims=len(claims),
            supported=fully_supported,
            unsupported=len(invalid),
            partial=sum(claim.id in valid and claim.support_status == "partial" for claim in claims),
            observations=sum(claim.id in valid and claim.kind != "reported_fact" and claim.support_status != "partial" for claim in claims),
            invalid_evidence_ids=sorted(set(invalid_ids)),
            cross_corpus_evidence_ids=sorted(set(cross_corpus)),
            findings=findings[:50],
        )
        logger.info(
            "citations_validated",
            extra={"event_type": "citation.validate", "tokens_in": len(claims)},
        )
        return CitationCheck(
            report=report,
            valid_claim_ids=valid,
            invalid_claim_ids=sorted(set(invalid)),
            value_mismatch_claim_ids=sorted(set(mismatched)),
            ungrounded_definition_ids=ungrounded_definitions,
        )


def _numbers(text: str) -> set[str]:
    """Normalise numeric tokens so 91.2 and 91.20 compare equal."""
    tokens: set[str] = set()
    for raw in _NUMBER.findall(normalize_decimal_spacing(text)):
        cleaned = raw.replace(",", "").rstrip("%")
        if "." in cleaned:
            cleaned = cleaned.rstrip("0").rstrip(".")
        tokens.add(cleaned)
    return tokens


def filter_supported_claims(check: CitationCheck, claims: list[Claim]) -> list[Claim]:
    keep = set(check.valid_claim_ids)
    return [claim for claim in claims if claim.id in keep]

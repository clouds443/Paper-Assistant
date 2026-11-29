"""Only accept explicit gap assessments that refer back to validated claims and source text."""

from typing import Any

from paper_assistant.research.citations import _numbers
from paper_assistant.research.equation_qa import qa_evidence_text
from paper_assistant.schemas.evidence import Claim, EvidenceRef
from paper_assistant.schemas.research import GapCheck


def recheck_sources(context: dict[str, Any] | None) -> dict[str, set[str]]:
    if not context or not context.get("decision_id") or not context.get("finding"):
        return {}
    return {context["finding"]: set(context.get("evidence_ids") or [])}


def _from_pinned_source(child: EvidenceRef, parent: EvidenceRef) -> bool:
    """A narrowed, independently validated locator may still refer to its parent finding."""
    if child.evidence_id == parent.evidence_id:
        return True
    if child.equation_locator or parent.equation_locator:
        return False
    if (child.source_id, child.document_version_id, child.page_index, child.block_id) != (
        parent.source_id,
        parent.document_version_id,
        parent.page_index,
        parent.block_id,
    ):
        return False
    if (
        child.start_char is None
        or child.end_char is None
        or parent.start_char is None
        or parent.end_char is None
    ):
        return False
    return (
        parent.start_char <= child.start_char < child.end_char <= parent.end_char
        and child.quote
        == parent.quote[child.start_char - parent.start_char : child.end_char - parent.start_char]
    )


def supported_gap_checks(
    gaps: list[str],
    checks: list[GapCheck],
    claims: list[Claim],
    evidence: list[EvidenceRef],
    required_sources: dict[str, set[str]] | None = None,
) -> list[GapCheck]:
    by_id = {e.evidence_id: e for e in evidence}
    supported = [c for c in claims if c.support_status == "supported" and c.kind == "reported_fact"]
    verified = []
    for gap in gaps:
        candidates = [c for c in checks if c.gap == gap]
        if len(candidates) != 1:
            continue
        check = candidates[0]
        if not check.resolved or not check.excerpts:
            continue
        excerpts = {e.evidence_id for e in check.excerpts}
        if not excerpts <= by_id.keys():
            continue
        if (
            required_sources
            and gap in required_sources
            and not any(
                _from_pinned_source(by_id[eid], by_id[pid])
                for eid in excerpts
                for pid in required_sources[gap]
                if pid in by_id
            )
        ):
            continue
        if not any(c.text == check.finding and excerpts <= set(c.evidence_ids) for c in supported):
            continue
        numeric_sources = [qa_evidence_text(by_id[e.evidence_id]) if (by_id[e.evidence_id].table_locator
                                                                     or by_id[e.evidence_id].equation_locator)
                           else e.quote for e in check.excerpts]
        if not _numbers(check.finding) <= _numbers(" ".join(numeric_sources)):
            continue
        if all(e.quote.strip() and e.quote in by_id[e.evidence_id].quote for e in check.excerpts):
            verified.append(check)
    return verified

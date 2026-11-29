"""Compact, request-local references for answers about one frozen reader context."""

from __future__ import annotations

import re
from typing import Annotated, Any, Self

from pydantic import Field, model_validator
from pydantic_core import PydanticCustomError

from paper_assistant.research.context import _terms, subspan
from paper_assistant.research.equation_qa import qa_evidence_text, region_notices
from paper_assistant.research.source_sentences import sentence_ends
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import (
    Claim,
    ClaimKind,
    EvidenceExcerpt,
    EvidenceRef,
    KeyQuote,
)
from paper_assistant.schemas.research import GapCheck


class CompactClaim(Contract):
    text: str = Field(min_length=1, max_length=900)
    kind: ClaimKind = "reported_fact"
    refs: list[Annotated[str, Field(pattern=r"^E[1-9][0-9]*$")]] = Field(min_length=1)


class CompactCheck(Contract):
    gap: str = Field(pattern=r"^G[1-9][0-9]*$")
    claim: str | None = Field(default=None, pattern=r"^C[1-9][0-9]*$")


class CompactAnswer(Contract):
    claims: list[CompactClaim] = Field(max_length=8)
    missing_information: list[Annotated[str, Field(min_length=1, max_length=400)]] = Field(
        default_factory=list, max_length=6
    )
    checks: list[CompactCheck] = Field(default_factory=list, max_length=4)


class CompactSources:
    def __init__(self, evidence: list[EvidenceRef]) -> None:
        self.region_notes = region_notices(evidence)
        self.refs: dict[str, EvidenceRef] = {}
        aliases: dict[str, str] = {}
        for ref in evidence:
            if (ref.table_locator or ref.equation_locator) and ref.support_status=="unverified":
                # Navigation-only anchors carry no citable measurements.
                continue
            # Keep table fragments and wrapped PDF lines together. Decimal points and
            # hyphenated line breaks are not sentence endings.
            bounds = [] if ref.table_locator or ref.equation_locator else sentence_ends(ref.quote)
            start = 0
            for end in [*bounds, len(ref.quote)]:
                while start < end and ref.quote[start].isspace():
                    start += 1
                if end > start:
                    child = subspan(ref, start, end)
                    key = aliases.get(child.evidence_id)
                    if key is None:
                        key = f"E{len(self.refs) + 1}"
                        self.refs[key] = child
                        aliases[child.evidence_id] = key
                start = end

    def prompt(self) -> str:
        lines = [
            f"[{key}] page={ref.page_index + 1}\n{qa_evidence_text(ref)}"
            for key, ref in self.refs.items() if ref.page_index is not None
        ]
        return "\n".join([*self.region_notes, *lines])

    def priority_ids(self, question: str) -> list[str]:
        terms = _terms(question)
        ordered = sorted(self.refs.values(), key=lambda r: len(terms & _terms(r.quote)), reverse=True)
        return [r.evidence_id for r in ordered]

    def pinned_children(self, parent_ids: set[str]) -> set[str]:
        """Only a child inside a previously verified native parent may resolve its gap."""
        parents = [m for eid in parent_ids if (m := re.fullmatch(r"([^:]+):([^:]+):(\d+)-(\d+)", eid))]
        return {
            ref.evidence_id for ref in self.refs.values()
            if ref.evidence_id in parent_ids or (ref.start_char is not None and ref.end_char is not None and any(
                p[1] == ref.document_version_id and p[2] == ref.block_id
                and int(p[3]) <= ref.start_char < ref.end_char <= int(p[4])
                for p in parents
            ))
        }

    def schema(self, gaps: list[str]) -> type[CompactAnswer]:
        # A fresh class captures immutable aliases for this one call, including its
        # repair. Concurrent reader calls cannot supply references from another set.
        available = frozenset(self.refs)
        assigned = {f"G{i}" for i in range(1, len(gaps) + 1)}
        aliases = list(self.refs)

        class ReaderCompactAnswer(CompactAnswer):
            @classmethod
            def model_json_schema(cls, *args: Any, **kwargs: Any) -> dict[str, Any]:
                schema = super().model_json_schema(*args, **kwargs)
                schema["$defs"]["CompactClaim"]["properties"]["refs"]["items"]["enum"] = aliases
                schema["properties"]["checks"]["maxItems"] = min(4, len(assigned))
                if assigned:
                    schema["$defs"]["CompactCheck"]["properties"]["gap"]["enum"] = sorted(assigned)
                return schema

            @model_validator(mode="after")
            def validate_references(self) -> Self:
                if not self.claims and not self.missing_information:
                    raise PydanticCustomError("empty_answer", "supply a grounded claim or state what is missing")
                if any(not set(claim.refs) <= available for claim in self.claims):
                    raise PydanticCustomError("unknown_evidence_reference", "use only E numbers listed in Evidence")
                claim_ids = {f"C{i}" for i in range(1, len(self.claims) + 1)}
                if any(c.gap not in assigned or (c.claim and c.claim not in claim_ids) for c in self.checks):
                    raise PydanticCustomError("invalid_gap_reference", "use an assigned G number and an existing C number or null")
                if len({c.gap for c in self.checks}) != len(self.checks):
                    raise PydanticCustomError("duplicate_gap", "provide at most one check per gap")
                return self

        return ReaderCompactAnswer

    def resolve(self, draft: CompactAnswer, gaps: list[str]) -> tuple[list[Claim], list[GapCheck]]:
        claims = []
        for i, claim in enumerate(draft.claims, 1):
            refs = [self.refs[key] for key in dict.fromkeys(claim.refs)]
            claims.append(Claim(
                id=f"qa-{i}", kind=claim.kind, text=claim.text, support_status="supported",
                evidence_ids=[r.evidence_id for r in refs],
                key_quotes=[KeyQuote(evidence_id=r.evidence_id, quote=r.quote, start_in_quote=0) for r in refs],
            ))
        checks = []
        for item in draft.checks:
            if item.claim:
                finding = claims[int(item.claim[1:]) - 1]
                checks.append(GapCheck(
                    gap=gaps[int(item.gap[1:]) - 1], resolved=True, finding=finding.text,
                    excerpts=[EvidenceExcerpt(evidence_id=q.evidence_id, quote=q.quote) for q in finding.key_quotes],
                ))
        return claims, checks

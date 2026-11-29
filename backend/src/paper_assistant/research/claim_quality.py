"""Claim quality checks for E04.

Rule-based *observation* of over-generalisation: a claim that uses absolute wording or
numbers which the cited quote does not contain is likely to state more than the evidence
supports. This module never drops a claim; callers use it to warn and to measure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from paper_assistant.research.source_sentences import normalize_decimal_spacing

# Absolute/universal wording. English and Chinese, because the corpus and prompts mix both.
GENERALIZATION_MARKERS: tuple[str, ...] = (
    "all ",
    "all of",
    "every ",
    "always ",
    "never ",
    "proves",
    "conclusively",
    "guarantees",
    "完全",
    "所有",
    "全部",
    "始终",
    "必然",
    "证明了",
)

# Words that legitimately narrow a claim to the studied setting.
SCOPE_MARKERS: tuple[str, ...] = (
    "in our",
    "in this",
    "on the",
    "under ",
    "for this",
    "in the experiments",
    "in simulation",
    "在该",
    "其中",
    "在本",
    "实验环境",
)

_NUMBER = re.compile(r"\d+(?:\.\d+)?%?")


@dataclass
class ClaimQuality:
    generalized: bool
    marker_hits: list[str] = field(default_factory=list)
    out_of_quote_numbers: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def severity(self) -> str:
        if not self.generalized:
            return "ok"
        return "high" if self.out_of_quote_numbers else "medium"


def assess(claim_text: str, quote: str) -> ClaimQuality:
    """Flag a claim that likely states more than ``quote`` supports."""
    lowered_claim = claim_text.lower()
    hits = [marker for marker in GENERALIZATION_MARKERS if marker in lowered_claim]
    scoped = any(marker in lowered_claim for marker in SCOPE_MARKERS)
    numeric_quote = normalize_decimal_spacing(quote)
    numbers = [value for value in _NUMBER.findall(normalize_decimal_spacing(claim_text)) if value not in numeric_quote]

    reasons: list[str] = []
    if hits and not scoped:
        reasons.append("absolute wording without a scope qualifier")
    if numbers:
        reasons.append("numbers absent from the cited quote")

    return ClaimQuality(
        generalized=bool(reasons),
        marker_hits=hits,
        out_of_quote_numbers=numbers,
        reasons=reasons,
    )


def summarize(claims: list[tuple[str, str]]) -> dict[str, float | int]:
    """Aggregate assessment over ``(claim_text, quote)`` pairs."""
    total = len(claims)
    flagged = [assess(text, quote) for text, quote in claims]
    bad = sum(1 for item in flagged if item.generalized)
    high = sum(1 for item in flagged if item.severity == "high")
    return {
        "claims": total,
        "flagged": bad,
        "flagged_ratio": round(bad / total, 4) if total else 0.0,
        "high_severity": high,
    }

"""Reading budget planning (E03 step 1).

Decides which sections to read and how much of each, from an input-token budget instead of
a fixed section count. It is pure: no provider calls, no I/O, so the policy can be tested
independently of the model.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Sections that carry the argument, in rough reading order (same idea as the chunker's
# selector, kept separate so reading policy can evolve without touching chunking).
SECTION_PRIORITY: tuple[str, ...] = (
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

# Conservative defaults: no bundled tokenizer, so we estimate from characters and say so.
CHARS_PER_TOKEN = 3.0
PER_CALL_OVERHEAD_TOKENS = 400
MIN_SECTION_CHARS = 200


@dataclass
class SectionPlan:
    section_id: str
    title: str
    source_chars: int
    allocated_chars: int = 0
    status: str = "skipped"  # full | partial | skipped
    reason: str = ""

    @property
    def ratio(self) -> float:
        return round(self.allocated_chars / self.source_chars, 3) if self.source_chars else 0.0


@dataclass
class BudgetPlan:
    sections: list[SectionPlan] = field(default_factory=list)
    stop_reason: str = "completed"  # completed | section_limit | token_budget | call_budget | no_sections
    estimated_input_tokens: int = 0

    @property
    def planned(self) -> list[SectionPlan]:
        return [section for section in self.sections if section.status != "skipped"]

    @property
    def processed_chars(self) -> int:
        return sum(section.allocated_chars for section in self.sections)

    @property
    def total_chars(self) -> int:
        return sum(section.source_chars for section in self.sections)


def _rank(title: str) -> int:
    lowered = title.lower()
    for position, keyword in enumerate(SECTION_PRIORITY):
        if keyword in lowered:
            return position
    return len(SECTION_PRIORITY)


def plan_reading(
    sections: list[tuple[str, str, int]],
    *,
    input_token_budget: int,
    max_llm_calls: int | None = None,
    max_sections: int | None = None,
    chars_per_token: float = CHARS_PER_TOKEN,
    per_call_overhead_tokens: int = PER_CALL_OVERHEAD_TOKENS,
    min_section_chars: int = MIN_SECTION_CHARS,
) -> BudgetPlan:
    """Plan sections/characters for one deep read.

    ``sections`` is ``(section_id, title, source_chars)`` in document order. The plan
    allocates by importance first (abstract/method/results/conclusion), then keeps the
    allocation in document order so the reading narrative still flows.
    """
    if not sections:
        return BudgetPlan(stop_reason="no_sections")

    plan = BudgetPlan(
        sections=[
            SectionPlan(section_id=section_id, title=title, source_chars=source_chars)
            for section_id, title, source_chars in sections
        ]
    )
    if input_token_budget <= 0:
        plan.stop_reason = "token_budget"
        for section in plan.sections:
            section.reason = "no budget"
        return plan

    capacity_chars = int(input_token_budget * chars_per_token)
    calls_left = max_llm_calls
    order = sorted(
        range(len(plan.sections)),
        key=lambda index: (_rank(plan.sections[index].title), index),
    )

    remaining = capacity_chars
    for index in order:
        section = plan.sections[index]
        if section.source_chars <= 0:
            section.reason = "empty section"
            continue
        if max_sections is not None and len(plan.planned) >= max_sections:
            if plan.stop_reason == "completed":
                plan.stop_reason = "section_limit"
            break
        if calls_left is not None and calls_left <= 0:
            plan.stop_reason = "call_budget"
            section.reason = "no calls left"
            continue
        if remaining <= 0:
            plan.stop_reason = "token_budget"
            section.reason = "no budget left"
            continue

        allocation = min(section.source_chars, remaining)
        if allocation < min_section_chars and section.source_chars >= min_section_chars:
            plan.stop_reason = "token_budget"
            section.reason = "budget below the smallest useful slice"
            continue

        section.allocated_chars = allocation
        section.status = "full" if allocation >= section.source_chars else "partial"
        if section.status == "partial":
            section.reason = "truncated by token budget"
            plan.stop_reason = "token_budget"
        remaining -= allocation
        if calls_left is not None:
            calls_left -= 1

    plan.estimated_input_tokens = int(plan.processed_chars / chars_per_token) + (
        per_call_overhead_tokens * max(1, len(plan.planned))
    )
    return plan

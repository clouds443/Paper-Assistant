"""Context budget arithmetic.

``B_retrieval = max(0, min(task_cap, C - O - S - H - Q - M))``

If the non-retrieval overhead already exceeds the window, the caller must split
the task or report a configuration problem; it must not silently retrieve nothing
and then answer "from memory".
"""

from __future__ import annotations

from dataclasses import dataclass

from paper_assistant.core.errors import BudgetExceededError

DEFAULT_TASK_CAP = 12_000
DEFAULT_HISTORY_CAP = 2_000


@dataclass(frozen=True)
class BudgetBreakdown:
    context_window: int
    reserved_output: int
    system: int
    history: int
    query: int
    margin: int
    task_cap: int
    retrieval_limit: int

    @property
    def overhead(self) -> int:
        return self.reserved_output + self.system + self.history + self.query + self.margin


class ContextBudget:
    @staticmethod
    def retrieval_limit(
        *,
        context_window: int,
        reserved_output: int,
        system: int,
        history: int,
        query: int,
        margin: int,
        task_cap: int = DEFAULT_TASK_CAP,
    ) -> int:
        available = context_window - reserved_output - system - history - query - margin
        return max(0, min(task_cap, available))

    @staticmethod
    def breakdown(
        *,
        context_window: int,
        reserved_output: int,
        system: int,
        history: int,
        query: int,
        margin: int,
        task_cap: int = DEFAULT_TASK_CAP,
    ) -> BudgetBreakdown:
        return BudgetBreakdown(
            context_window=context_window,
            reserved_output=reserved_output,
            system=system,
            history=history,
            query=query,
            margin=margin,
            task_cap=task_cap,
            retrieval_limit=ContextBudget.retrieval_limit(
                context_window=context_window,
                reserved_output=reserved_output,
                system=system,
                history=history,
                query=query,
                margin=margin,
                task_cap=task_cap,
            ),
        )

    @staticmethod
    def require_retrieval_room(breakdown: BudgetBreakdown) -> None:
        """Raise instead of pretending an empty retrieval is a valid answer."""
        if breakdown.retrieval_limit > 0:
            return
        raise BudgetExceededError(
            "no context left for retrieval: reduce the task, history or output budget",
            details={
                "context_window": breakdown.context_window,
                "overhead": breakdown.overhead,
                "task_cap": breakdown.task_cap,
            },
        )

    @staticmethod
    def trim(
        segments: list[tuple[str, int]],
        limit: int,
    ) -> list[tuple[str, int]]:
        """Trim ``(key, tokens)`` pairs to ``limit`` tokens, preserving order."""
        kept: list[tuple[str, int]] = []
        used = 0
        for key, tokens in segments:
            if used + tokens > limit:
                break
            kept.append((key, tokens))
            used += tokens
        return kept

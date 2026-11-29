"""Skill execution context and runner contract.

The context is the *only* door a skill has to the outside world: it carries the
project/run identity, repositories, provider, artefact store, budget and
cancellation flag. No shell, no arbitrary paths, no dynamic imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from paper_assistant.jobs.execution_guard import check_execution
from paper_assistant.providers.protocols import LLMProvider
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.evidence import ToolResult

InputT = TypeVar("InputT", bound=BaseModel)
OutputT = TypeVar("OutputT", bound=BaseModel)


@dataclass
class SkillContext:
    project_id: str
    run_id: str
    step_id: str
    llm: LLMProvider | None = None
    retrieval: RetrievalService | None = None
    # DocumentService, typed loosely to avoid an import cycle through jobs.
    documents: Any = None
    events: object | None = None
    llm_calls_left: int | None = 0
    llm_calls_used: int = field(default=0, init=False)
    artifacts: dict[str, str] = field(default_factory=dict)
    cancelled: bool = False
    research_context: dict[str, Any] | None = None
    research_gaps: list[str] | None = None

    def emit(self, event_type: str, payload: dict[str, object]) -> None:
        emitter = self.events
        append = getattr(emitter, "append", None)
        if append is None:
            return
        append(self.run_id, event_type, payload)

    def ensure_not_cancelled(self) -> None:
        check_execution()
        if self.cancelled:
            raise CancelledError(f"run {self.run_id} was cancelled")

    def consume_llm_call(self) -> None:
        self.ensure_not_cancelled()
        if self.llm_calls_left is not None and self.llm_calls_left <= 0:
            raise BudgetExhaustedError(
                f"skill exceeded its model call budget in run {self.run_id}"
            )
        if self.llm_calls_left is not None:
            self.llm_calls_left -= 1
        self.llm_calls_used += 1


class CancelledError(RuntimeError):
    pass


class BudgetExhaustedError(RuntimeError):
    pass


class NeedsUserInputError(RuntimeError):
    """Raised by a skill that cannot continue without a user answer.

    The graph turns this into a LangGraph ``interrupt``: the run moves to
    ``waiting_input``, the worker lease is released, and a later ``resume`` call
    re-enters the same step with the answer.
    """

    def __init__(self, question: str, *, input_schema: str = "Answer") -> None:
        self.question = question
        self.input_schema = input_schema
        super().__init__(question)


class SkillRunner(Protocol):
    def __call__(self, ctx: SkillContext, payload: InputT) -> ToolResult[OutputT]: ...


def empty_context(project_id: str, run_id: str, step_id: str) -> SkillContext:
    return SkillContext(project_id=project_id, run_id=run_id, step_id=step_id)

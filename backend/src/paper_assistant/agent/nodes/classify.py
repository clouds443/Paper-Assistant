"""Node: classify the request.

Deliberately cheap and deterministic: the task type comes from the run payload,
and the message only affects a small heuristic hint. A model call here would burn
budget before the plan exists.
"""

from __future__ import annotations

from typing import Any

from paper_assistant.agent.context import AgentDependencies
from paper_assistant.agent.state import AgentState
from paper_assistant.jobs.execution_guard import check_execution

_WRITING_HINTS = ("写", "draft", "compose", "revise")
_READING_HINTS = ("解释", "总结", "精读", "explain", "summarise", "summarize")
_QUESTION_HINTS = ("?", "\uff1f", "为什么", "how", "why", "what")


def classified_task_type(message: str, task_type: str) -> str:
    """Return the deterministic normalization used in saved classified state."""
    task_type = task_type.strip()
    if not task_type:
        lowered = message.lower()
        if any(hint in lowered for hint in _WRITING_HINTS):
            task_type = "literature_review"
        elif any(hint in lowered for hint in _READING_HINTS):
            task_type = "deep_read"
        elif any(hint in lowered for hint in _QUESTION_HINTS):
            task_type = "grounded_qa"
        else:
            task_type = "generic"
    return task_type


def classify(state: AgentState, *, deps: AgentDependencies) -> dict[str, Any]:
    check_execution()
    task_type = classified_task_type(str(state.get("message") or ""),
                                     str(state.get("task_type") or ""))

    deps.emit(
        str(state.get("run_id")),
        "step.started",
        {"step_id": "classify", "task_type": task_type},
    )
    return {"task_type": task_type, "status": "running"}

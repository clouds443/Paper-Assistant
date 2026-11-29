"""LangGraph state.

Only identities, refs and small structured values live here; parsed text,
artefacts and vectors stay in the store/database (design sections 6.1 and 9.1).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph.message import add_messages

RunState = Literal[
    "running",
    "waiting_input",
    "succeeded",
    "partial",
    "failed",
    "cancelled",
]


class AgentState(TypedDict, total=False):
    run_id: str
    project_id: str
    conversation_id: str
    task_type: str
    message: str
    selected_paper_ids: list[str]
    dataset_ids: list[str]
    corpus_snapshot_id: str | None
    options: dict[str, Any]
    citation_sources: list[dict[str, str]]
    research_review: dict[str, Any]
    research_status: Literal["needs_review", "checking", "succeeded", "partial"]

    plan: dict[str, Any] | None
    current_step_id: str | None
    completed_step_ids: list[str]
    step_attempts: dict[str, int]
    # Deprecated: kept for old checkpoints and `output_refs` readers; new code must use
    # `step_refs` (which always holds the `run_steps.id` of the committed attempt).
    result_refs: dict[str, str]
    step_results: dict[str, dict[str, Any]]
    step_refs: dict[str, str]

    evidence_ids: list[str]
    artifact_ids: list[str]

    repair_count: int
    replan_count: int
    usage: dict[str, int]
    pending_input_ref: str | None
    pending_interrupt_id: str | None
    last_error_code: str | None
    last_error_message: str | None
    messages: Annotated[list[Any], add_messages]
    status: RunState


INITIAL_STATE: AgentState = {
    "plan": None,
    "current_step_id": None,
    "completed_step_ids": [],
    "step_attempts": {},
    "result_refs": {},
    "step_results": {},
    "step_refs": {},
    "evidence_ids": [],
    "artifact_ids": [],
    "repair_count": 0,
    "replan_count": 0,
    "usage": {"llm_calls": 0, "input_tokens": 0, "output_tokens": 0},
    "pending_input_ref": None,
    "pending_interrupt_id": None,
    "last_error_code": None,
    "last_error_message": None,
    "status": "running",
}


def initial_state(**overrides: Any) -> AgentState:
    state: AgentState = dict(INITIAL_STATE)  # type: ignore[assignment]
    state.update(overrides)  # type: ignore[typeddict-item]
    return state

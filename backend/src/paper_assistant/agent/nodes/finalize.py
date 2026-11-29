"""Node: assemble the final result and status."""

from __future__ import annotations

from typing import Any

from paper_assistant.agent.context import AgentDependencies
from paper_assistant.agent.policy import TaskPlan
from paper_assistant.agent.state import AgentState
from paper_assistant.jobs.execution_guard import check_execution


def finalize(state: AgentState, *, deps: AgentDependencies) -> dict[str, Any]:
    check_execution()
    run_id = str(state.get("run_id"))
    status = str(state.get("status") or "running")
    completed = list(state.get("completed_step_ids") or [])
    raw_plan = state.get("plan")
    planned = []
    if raw_plan:
        planned = [step.id for step in TaskPlan.model_validate(raw_plan).steps]

    step_results = dict(state.get("step_results") or {})
    partial = any(result.get("status") == "partial" for result in step_results.values())

    if status in {"failed", "cancelled", "waiting_input"}:
        final_status = status
    elif state.get("task_type") == "research.question" and state.get("research_status") in {"partial", "succeeded"}:
        final_status = str(state["research_status"])
    elif planned and set(planned) <= set(completed):
        final_status = "partial" if partial else "succeeded"
    elif completed:
        final_status = "partial"
    else:
        final_status = "failed"

    event = {
        "succeeded": "run.finished",
        "partial": "run.finished",
        "failed": "run.failed",
        "cancelled": "run.cancelled",
        "waiting_input": "run.waiting_input",
    }.get(final_status, "run.finished")

    deps.emit(
        run_id,
        event,
        {
            "status": final_status,
            "completed_steps": completed,
            "planned_steps": planned,
            "artifact_ids": list(state.get("artifact_ids") or []),
            "evidence_count": len(state.get("evidence_ids") or []),
        },
    )
    if final_status == "running":  # pragma: no cover - defensive
        final_status = "failed"
    return {"status": final_status, "current_step_id": None}

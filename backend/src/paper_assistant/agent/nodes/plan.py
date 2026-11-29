"""Node: build a typed plan (a proposal, never an execution command)."""

from __future__ import annotations

from typing import Any

from paper_assistant.agent.context import AgentDependencies
from paper_assistant.agent.request_budget import agent_request_scope
from paper_assistant.agent.state import AgentState
from paper_assistant.infra.request_ledger import RequestScope
from paper_assistant.jobs.execution_guard import check_execution
from paper_assistant.providers.protocols import ProviderError


def plan(state: AgentState, *, deps: AgentDependencies) -> dict[str, Any]:
    check_execution()
    run_id = str(state.get("run_id"))
    deps.emit(run_id, "step.started", {"step_id": "plan"})

    try:
        with agent_request_scope(
            deps.request_ledger, RequestScope(run_id, deps.scope.project_id, "planner"),
            history_available=deps.request_history_available,
            uncapped_reader_eval=deps.budget.max_llm_calls is None,
            provider=getattr(deps.planner, "provider", None),
        ):
            proposal = deps.create_plan(state)
    except ProviderError as exc:
        return {
            "status": "failed",
            "last_error_code": exc.code,
            "last_error_message": exc.message[:500],
        }

    check_execution()
    return {
        "plan": proposal.model_dump(mode="json"),
        "status": "running",
        "current_step_id": None,
    }

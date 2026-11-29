"""Node: policy-validate the proposed plan before anything executes."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from paper_assistant.agent.context import AgentDependencies
from paper_assistant.agent.planner import research_tools
from paper_assistant.agent.policy import PlanPolicyError, PlanStep, TaskPlan, validate_plan
from paper_assistant.agent.request_budget import request_usage
from paper_assistant.agent.state import AgentState
from paper_assistant.infra.request_ledger import RequestScope
from paper_assistant.jobs.execution_guard import check_execution
from paper_assistant.research.gap_checks import recheck_sources


def _include_reader_answer(
    proposal: TaskPlan, question: str, state: AgentState, deps: AgentDependencies,
) -> TaskPlan:
    """Reserve the original-question QA before any optional surveys consume the allowance."""
    # Validate the entire proposed scope, bindings and inputs even for a survey that might
    # be omitted. The adjusted executable plan goes through all ordinary gates below.
    validate_plan(proposal, registry=deps.registry, scope=deps.scope, capabilities=deps.capabilities,
                  budget=replace(deps.budget, max_steps=32, max_llm_calls=None))
    qa = deps.registry.try_get("paper.grounded_qa")
    if qa is None:
        raise PlanPolicyError("RESEARCH_TOOL_INVALID: the reader answer requires paper.grounded_qa")
    available = deps.budget.max_llm_calls
    if available is not None:
        usage = state.get("usage") or {}
        if deps.request_ledger is not None and deps.request_history_available:
            usage = request_usage(deps.request_ledger, RequestScope(state["run_id"], state["project_id"], "planner"))
        available -= usage.get("llm_calls", 0) + qa.manifest.max_model_calls
        if available < 0:
            raise PlanPolicyError("PLAN_BUDGET_EXCEEDED: insufficient requests for the reader answer")
    surveys = []
    for step in proposal.steps:
        cost = deps.registry.get(step.skill_id).manifest.max_model_calls
        if len(surveys) + 1 >= min(deps.budget.max_steps, 32) or (available is not None and available < cost):
            break
        surveys.append(step)
        if available is not None:
            available -= cost
    ids = {s.id for s in surveys}
    answer_id = "reader_answer"
    suffix = 1
    while answer_id in ids:
        answer_id = f"reader_answer_{suffix}"
        suffix += 1
    # The search input has a 2,000-character limit. The full frozen turn is supplied separately
    # to the answer model by reader_dialogue even for longer research-mode questions.
    answer = PlanStep(id=answer_id, skill_id="paper.grounded_qa",
                      input={"question": question[:2000], "paper_ids": list(deps.scope.paper_ids)})
    return TaskPlan(goal=question[:2000], steps=[*surveys, answer])


def validate_planned_plan(state: AgentState, *, deps: AgentDependencies) -> dict[str, Any]:
    check_execution()
    if state.get("status") in {"failed", "cancelled", "waiting_input"}:
        return {}
    run_id = str(state.get("run_id"))
    raw_plan = state.get("plan")
    if not raw_plan:
        return {
            "status": "failed",
            "last_error_code": "PLAN_EMPTY",
            "last_error_message": "no plan was produced",
        }

    try:
        proposal = TaskPlan.model_validate(raw_plan)
    except Exception as exc:
        deps.emit(
            run_id,
            "plan.ready",
            {"step_id": "validate", "valid": False, "reason": type(exc).__name__},
        )
        return _replan_or_fail(state, deps, "PLAN_INVALID", "the plan is not a valid TaskPlan")

    try:
        # This option authorizes a durable standalone task. A model selecting
        # a reading tool as part of ordinary QA cannot grant itself its budget.
        if not deps.full_document_read:
            for step in proposal.steps:
                if step.skill_id == "paper.deep_read" and step.input.get("reading_mode") == "full_document":
                    step.input.pop("reading_mode")
        if state.get("task_type") == "research.question":
            allowed = research_tools(state)
            if any(step.skill_id not in allowed for step in proposal.steps):
                raise PlanPolicyError("RESEARCH_TOOL_INVALID: select a scoped research reading tool")
            frozen = recheck_sources(deps.research_context)
            if frozen:
                if len(proposal.steps) != 1:
                    raise PlanPolicyError("RESEARCH_RECHECK_INVALID: recheck only the supplied finding")
                # The planner's search wording cannot replace the user-selected claim.
                proposal.steps[0].input["question"] = "请依据原文核对这条发现。\n" + next(iter(frozen))
                proposal.steps[0].input["paper_ids"] = list(deps.scope.paper_ids)
            for step in proposal.steps:
                if step.skill_id == "paper.grounded_qa" and not step.input.get("paper_ids"):
                    step.input["paper_ids"] = list(deps.scope.paper_ids)
            turn = (deps.research_context or {}).get("reader_turn") or {}
            survey_only = proposal.steps and all(
                s.skill_id in {"paper.deep_read", "paper.screen"} for s in proposal.steps
            )
            if turn.get("mode") == "research" and not frozen and survey_only:
                proposal = _include_reader_answer(proposal, turn.get("question") or state["message"], state, deps)
        validated = validate_plan(
            proposal,
            registry=deps.registry,
            scope=deps.scope,
            capabilities=deps.capabilities,
            budget=deps.budget,
        )
    except PlanPolicyError as exc:
        code = exc.message.split(":", 1)[0]
        deps.emit(
            run_id,
            "plan.ready",
            {"step_id": "validate", "valid": False, "reason": code},
        )
        return _replan_or_fail(state, deps, code, exc.message)

    accepted = validated.plan.model_dump(mode="json")
    payload = {
        "step_id": "validate",
        "valid": True,
        "steps": [step.id for step in validated.plan.steps],
        "llm_calls": validated.llm_calls,
    }
    publish_plan = getattr(deps.events, "publish_plan", None)
    if state.get("task_type") == "research.question" and publish_plan is not None:
        publish_plan(run_id, accepted, payload)
    else:
        deps.emit(run_id, "plan.ready", payload)
    return {
        "plan": accepted,
        "status": "running",
        "last_error_code": None,
        "last_error_message": None,
        "usage": {
            **dict(state.get("usage") or {}),
            "planned_llm_calls": validated.llm_calls,
        },
    }


def _replan_or_fail(
    state: AgentState, deps: AgentDependencies, code: str, message: str
) -> dict[str, Any]:
    replans = int(state.get("replan_count") or 0)
    if replans < deps.budget.max_replans:
        deps.emit(
            str(state.get("run_id")),
            "step.progress",
            {"step_id": "validate", "message": "replanning", "replans": replans + 1},
        )
        return {
            "plan": None,
            "replan_count": replans + 1,
            "last_error_code": code,
            "last_error_message": message[:500],
            "status": "running",
        }
    return {
        "plan": None,
        "status": "failed",
        "last_error_code": code,
        "last_error_message": message[:500],
    }

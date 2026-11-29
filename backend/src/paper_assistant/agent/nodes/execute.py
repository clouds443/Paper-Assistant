"""Node: execute one validated step through the skill registry.

The node is the only place that calls a skill runner, and it is replay-safe: a
step that already succeeded for the same arguments reuses its recorded result
instead of running again.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from langgraph.errors import GraphInterrupt
from langgraph.types import interrupt

from paper_assistant.agent.binding import BindingError, resolve_inputs
from paper_assistant.agent.context import AgentDependencies, args_hash
from paper_assistant.agent.execution_log import ToolInvocationStore, invocation_key
from paper_assistant.agent.policy import (
    PlanPolicyError,
    PlanStep,
    TaskPlan,
    assert_resource_scope,
    full_read_call_limit,
    translation_call_limit,
)
from paper_assistant.agent.request_budget import agent_request_scope, request_usage
from paper_assistant.agent.state import AgentState
from paper_assistant.agent.step_repository import (
    StepRepository,
    merge_replayed_step,
    persisted_step_status,
)
from paper_assistant.infra.request_ledger import RequestScope
from paper_assistant.jobs.execution_guard import (
    ExecutionStopped,
    check_execution,
    current_execution_guard,
)
from paper_assistant.providers.request_budget import RequestAccountingError, RequestBudgetExceeded
from paper_assistant.research.answer_failure import ANSWER_FORMAT_INVALID, ReaderAnswerFormatError
from paper_assistant.research.gap_checks import recheck_sources
from paper_assistant.schemas.evidence import ToolResult
from paper_assistant.skills.runner import (
    BudgetExhaustedError,
    CancelledError,
    NeedsUserInputError,
    SkillContext,
)


def next_step(state: AgentState) -> PlanStep | None:
    raw_plan = state.get("plan")
    if not raw_plan:
        return None
    plan = TaskPlan.model_validate(raw_plan)
    completed = set(state.get("completed_step_ids") or [])
    for step in plan.steps:
        if step.id in completed:
            continue
        if all(dependency in completed for dependency in step.depends_on):
            return step
    return None


def execute(state: AgentState, *, deps: AgentDependencies) -> dict[str, Any]:
    check_execution()
    run_id = str(state.get("run_id"))
    project_id = str(state.get("project_id"))
    step = next_step(state)
    if step is None:
        return {"current_step_id": None, "status": str(state.get("status") or "running")}

    skill = deps.registry.get(step.skill_id)
    payload = dict(step.input)
    binding_refs: dict[str, str] = {}
    if deps.steps is not None:
        try:
            payload, binding_refs = resolve_inputs(
                step.input,
                lookup=lambda step_id: deps.steps.latest_for_step(run_id, step_id),
                kind_lookup=(deps.store.kind_of if deps.store is not None else None),
            )
        except BindingError as exc:
            row = deps.steps.begin(
                run_id=run_id,
                project_id=project_id,
                step_id=step.id,
                attempt=int((state.get("step_attempts") or {}).get(step.id, 0)) + 1,
                skill_id=skill.manifest.id,
                skill_version=skill.manifest.version,
                args_hash=args_hash(dict(step.input)),
                input_payload=dict(step.input),
            )
            deps.steps.finish(
                row,
                status="failed",
                error_code="BINDING_UNRESOLVED",
                error_message=exc.message[:500],
            )
            deps.emit(
                run_id,
                "step.failed",
                {"step_id": step.id, "code": "BINDING_UNRESOLVED", "pointer": exc.pointer},
            )
            return {
                "status": "failed",
                "last_error_code": "BINDING_UNRESOLVED",
                "last_error_message": exc.message[:500],
            }
    try:
        assert_resource_scope(payload, scope=deps.scope, step_id=step.id, skill_id=step.skill_id)
    except PlanPolicyError as exc:
        if deps.steps is not None:
            prior = deps.steps.latest_for_step(run_id, step.id)
            attempt = (
                max(
                    int((state.get("step_attempts") or {}).get(step.id, 0)),
                    prior.attempt if prior is not None else 0,
                )
                + 1
            )
            row = deps.steps.begin(
                run_id=run_id,
                project_id=project_id,
                step_id=step.id,
                attempt=attempt,
                skill_id=skill.manifest.id,
                skill_version=skill.manifest.version,
                args_hash=args_hash(payload),
                input_payload=payload,
                input_refs=binding_refs,
            )
            deps.steps.finish(
                row,
                status="failed",
                error_code="PLAN_SCOPE_VIOLATION",
                error_message=exc.message[:500],
            )
        deps.emit(run_id, "step.failed", {"step_id": step.id, "code": "PLAN_SCOPE_VIOLATION"})
        return {
            "status": "failed",
            "last_error_code": "PLAN_SCOPE_VIOLATION",
            "last_error_message": exc.message[:500],
        }
    digest = args_hash(payload)
    key = invocation_key(
        run_id=run_id,
        step_id=step.id,
        tool_id=skill.manifest.id,
        tool_version=skill.manifest.version,
        args_hash=digest,
    )

    attempts = dict(state.get("step_attempts") or {})
    current_attempt = int(attempts.get(step.id, 0))
    completed = list(state.get("completed_step_ids") or [])
    step_results = dict(state.get("step_results") or {})
    step_refs = dict(state.get("step_refs") or {})
    result_refs = dict(state.get("result_refs") or {})
    evidence_ids = list(state.get("evidence_ids") or [])
    artifact_ids = list(state.get("artifact_ids") or [])
    usage = dict(state.get("usage") or {})

    store = deps.invocations
    if store is not None:
        previous = store.find(key)
        if previous and previous.get("status") == "succeeded":
            # Replay: reuse the committed result, do not run the skill again. The state
            # delta must be rebuilt from the persisted row, otherwise artifacts/step
            # results are lost when the crash happened after commit but before checkpoint.
            replayed = None
            if deps.steps is not None:
                replayed = deps.steps.latest_for_step(run_id, step.id)
            if replayed is not None:
                merged = merge_replayed_step(state, replayed)
                deps.emit(
                    run_id,
                    "tool.finished",
                    {"step_id": step.id, "replayed": True, "result_ref": replayed.id},
                )
                return merged
            completed.append(step.id)
            result_refs[step.id] = str(previous.get("result_ref") or "")
            deps.emit(
                run_id,
                "tool.finished",
                {"step_id": step.id, "replayed": True, "result_ref": result_refs[step.id]},
            )
            return {
                "completed_step_ids": completed,
                "result_refs": result_refs,
                "current_step_id": None,
                "status": "running",
            }

    # The attempt number must not regress after a crash that lost the checkpoint: state
    # may restart at 0 while the database already holds attempt 1. Take the higher value
    # so a retry becomes attempt 2 instead of silently overwriting attempt 1.
    attempt_no = current_attempt + 1
    if deps.steps is not None:
        prior = deps.steps.latest_for_step(run_id, step.id)
        if prior is not None:
            if prior.status == "failed" and (
                prior.attempt >= deps.budget.max_step_attempts or prior.error_code == ANSWER_FORMAT_INVALID
            ):
                # The durable last failure may lead the checkpoint. Rebuild it
                # before starting another attempt or reserving another request.
                merged = merge_replayed_step(state, prior)
                attempts[step.id] = prior.attempt
                return {**merged, "completed_step_ids": completed, "step_attempts": attempts,
                        "status": "failed", "last_error_code": prior.error_code or "STEP_FAILED",
                        "last_error_message": prior.error_message or "step failed"}
            if prior.status == "running":
                # Resume of a paused step: continue the same attempt instead of opening a
                # second row for the same execution.
                attempt_no = prior.attempt
            else:
                attempt_no = max(current_attempt + 1, prior.attempt + 1)

    start_scope = (
        deps.steps.start_publication(run_id=run_id, project_id=project_id)
        if isinstance(deps.steps, StepRepository) and isinstance(store, ToolInvocationStore)
        else nullcontext()
    )
    step_row: str | None = None
    with start_scope:
        if deps.steps is not None:
            step_row = deps.steps.begin(
                run_id=run_id,
                project_id=project_id,
                step_id=step.id,
                attempt=attempt_no,
                skill_id=skill.manifest.id,
                skill_version=skill.manifest.version,
                args_hash=digest,
                input_payload=payload,
                input_refs=binding_refs,
            )
        if store is not None and hasattr(store, "begin"):
            store.begin(
                key,
                run_id=run_id,
                step_id=step.id,
                tool_id=skill.manifest.id,
                tool_version=skill.manifest.version,
                args_hash=digest,
            )
        deps.emit(
            run_id,
            "step.started",
            {"step_id": step.id, "skill_id": skill.manifest.id, "attempt": attempt_no},
        )

    research_context = None
    research_gaps = None
    if state.get("task_type") == "research.question":
        research_context = deps.research_context
        research_gaps = list(recheck_sources(research_context))
        if research_context and "_answer_replay" in research_context:
            research_gaps = list(research_context["_answer_replay"]["gaps"])
        if state.get("research_status") == "checking":
            research_gaps = state["research_review"]["focus_gaps"]
        if skill.manifest.id == "paper.grounded_qa" and research_context and deps.steps:
            source_ids = []
            shown_ids = []
            for completed_id in state.get("completed_step_ids", []):
                prior = deps.steps.latest_for_step(run_id, completed_id)
                if prior and prior.status in {"succeeded", "partial"} and isinstance(prior.result, dict):
                    source_ids.extend(prior.result.get("retrieved_source_ids", []))
                    source_ids.extend(prior.evidence_ids)
                    if research_gaps and prior.skill_id == "paper.grounded_qa":
                        shown_ids.extend(prior.evidence_ids)
            research_context = {
                **research_context,
                "review_source_ids": list(dict.fromkeys(source_ids)),
                "shown_source_ids": list(dict.fromkeys(shown_ids)),
            }
    ctx = SkillContext(
        project_id=project_id,
        run_id=run_id,
        step_id=step.id,
        llm=deps.llm,
        retrieval=deps.retrieval,
        documents=deps.documents,
        events=deps.events,
        llm_calls_left=skill.manifest.max_model_calls if deps.budget.max_llm_calls is not None else None,
        cancelled=bool(state.get("status") == "cancelled"),
        research_context=research_context,
        research_gaps=research_gaps,
    )

    request_scope = RequestScope(run_id, project_id, "step", step.id, attempt_no)
    step_limit = skill.manifest.max_model_calls
    if skill.manifest.id == "paper.translate":
        step_limit = translation_call_limit(payload, step_limit, deps.budget.max_llm_calls)
    elif skill.manifest.id == "paper.deep_read":
        if full_limit := full_read_call_limit(payload):
            step_limit = full_limit
        elif type(payload.get("max_llm_calls")) is int:
            step_limit = min(step_limit, int(payload["max_llm_calls"]))

    def _step_usage(result_payload: Any = None) -> dict[str, int] | None:
        if deps.request_ledger is not None:
            if not deps.request_history_available:
                return None  # Do not replace legacy reported usage with a fabricated zero.
            return request_usage(deps.request_ledger, request_scope)
        return _persisted_usage(
            {"llm_calls": ctx.llm_calls_used}, result_payload,
        )

    def _call_skill() -> ToolResult[Any]:
        check_execution()
        try:
            with agent_request_scope(
                deps.request_ledger, request_scope,
                history_available=deps.request_history_available, step_limit=step_limit,
                uncapped_reader_eval=deps.budget.max_llm_calls is None,
                provider=deps.llm,
            ):
                result: ToolResult[Any] = skill.runner(ctx, skill.input_model.model_validate(payload))
                check_execution()
                return result
        finally:
            # Also covers interrupts and BaseException crash windows. Persist only
            # usage here; do not mark a paused attempt finished or erase its result.
            if (deps.request_ledger is not None and deps.request_history_available
                    and deps.steps is not None and step_row is not None):
                try:
                    guard = current_execution_guard()
                    if guard is not None:
                        # Billing was already recorded independently. This is
                        # a mutable step snapshot owned by the current worker.
                        guard.check_lease()
                    deps.steps.update_usage(step_row, _step_usage())
                except ExecutionStopped:
                    raise
                except Exception:
                    raise RequestAccountingError("step usage could not be persisted") from None

    def _request_failure(exc: RequestAccountingError | RequestBudgetExceeded) -> dict[str, Any]:
        _finish_step(status="failed", error_code=exc.code, error_message=exc.message[:500])
        if store is not None and hasattr(store, "fail"):
            store.fail(key, error_code=exc.code)
        return {"status": "failed", "last_error_code": exc.code,
                "last_error_message": exc.message[:500]}

    def _finish_step(
        *,
        status: str,
        result_payload: Any = None,
        produced_artifacts: list[str] | None = None,
        produced_evidence: list[str] | None = None,
        step_warnings: list[str] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        check_execution()
        if deps.steps is None or step_row is None:
            return
        diagnostics = getattr(result_payload, "_generation_diagnostics", None)
        deps.steps.finish(
            step_row,
            status=status,
            result=result_payload,
            artifact_ids=produced_artifacts,
            evidence_ids=produced_evidence,
            warnings=step_warnings,
            usage=_step_usage(result_payload),
            error_code=error_code,
            error_message=error_message,
            invocation_key=key if store is not None else None,
            events=([("tool.finished", {
                "step_id": step.id, "skill_id": skill.manifest.id,
                "status": "ok" if status == "succeeded" else status,
                "artifact_ids": list(produced_artifacts or [])[:20],
                "evidence_ids": list(produced_evidence or [])[:20],
                **({"answer_format": diagnostics} if diagnostics else {}),
            })] + ([("evidence.added", {"step_id": step.id, "count": len(produced_evidence)})]
                   if produced_evidence else [])) if status in {"succeeded", "partial"} else [],
        )

    def _bind_answer(question: dict[str, Any]) -> None:
        nonlocal payload
        # Reenter the saved interrupt sites before any expensive call. LangGraph
        # returns prior answers in order and suspends at the first unanswered site.
        answer = interrupt({key: value for key, value in question.items()
                            if key not in {"receipt", "checkpoint_id"}})
        payload = {**payload, **(answer if isinstance(answer, dict) else {"answer": answer})}
        assert_resource_scope(payload, scope=deps.scope, step_id=step.id, skill_id=step.skill_id)

    answered = False
    try:
        questions = (deps.inputs.questions(run_id, step.id, attempt_no)
                     if deps.inputs is not None else [])
        for question in questions:
            _bind_answer(question)
            answered = True
        while True:
            try:
                result: ToolResult[Any] = _call_skill()
                break
            except NeedsUserInputError as exc:
                check_execution()
                question = (deps.inputs.ask(
                    run_id, step_id=step.id, attempt=attempt_no, question=exc.question,
                    input_schema={"title": exc.input_schema},
                ) if deps.inputs is not None else {
                    "step_id": step.id, "question": exc.question, "input_schema": exc.input_schema,
                })
                _bind_answer(question)
                answered = True
    except (GraphInterrupt, ExecutionStopped):
        raise
    except PlanPolicyError as scope_error:
        _finish_step(status="failed", error_code="PLAN_SCOPE_VIOLATION",
                     error_message=scope_error.message[:500])
        return {"status": "failed", "last_error_code": "PLAN_SCOPE_VIOLATION",
                "last_error_message": scope_error.message[:500]}
    except (RequestAccountingError, RequestBudgetExceeded) as request_error:
        return _request_failure(request_error)
    except ReaderAnswerFormatError as error:
        receipt = error.receipt(research_context or {}, deps.documents)
        _finish_step(status="failed", result_payload=receipt, error_code=ANSWER_FORMAT_INVALID,
                     produced_evidence=[quote["evidence_id"] for quote in receipt["quotes"]],
                     error_message=str(error))
        deps.emit(run_id, "step.failed", {"step_id": step.id, "code": ANSWER_FORMAT_INVALID})
        return {"step_attempts": {**attempts, step.id: attempt_no}, "status": "failed",
                "last_error_code": ANSWER_FORMAT_INVALID, "last_error_message": str(error)}
    except CancelledError:
        _finish_step(status="cancelled", error_code="CANCELLED")
        return {"status": "cancelled"}
    except BudgetExhaustedError as budget_error:
        _finish_step(
            status="failed",
            error_code="BUDGET_EXCEEDED",
            error_message=str(budget_error)[:500],
        )
        return {
            "status": "failed",
            "last_error_code": "BUDGET_EXCEEDED",
            "last_error_message": str(budget_error)[:500],
        }
    except Exception as exc:
        attempts[step.id] = attempt_no
        details = getattr(exc, "details", None) or {}
        reason = details.get("reason") if isinstance(details, dict) else None
        message = f"{type(exc).__name__}: {exc}" + (f" | {reason}" if reason else "")
        message = message[:500]
        _finish_step(status="failed", error_code="STEP_FAILED", error_message=message)
        if answered:
            raise
        if attempts[step.id] >= deps.budget.max_step_attempts:
            if store is not None and hasattr(store, "fail"):
                store.fail(key, error_code="STEP_FAILED")
            return {
                "step_attempts": attempts,
                "status": "failed",
                "last_error_code": "STEP_FAILED",
                "last_error_message": message,
            }
        return {
            "step_attempts": attempts,
            "status": "running",
            "last_error_code": "STEP_RETRY",
            "last_error_message": message,
        }

    check_execution()
    ref = step_row or f"{run_id}:{step.id}"
    step_results[step.id] = {
        "status": result.status,
        "warnings": list(result.warnings),
        "evidence_ids": list(result.evidence_ids),
        "artifact_ids": list(result.artifact_ids),
        "result_ref": ref,
    }
    if step_row is not None:
        step_refs[step.id] = step_row
    evidence_ids.extend(result.evidence_ids)
    artifact_ids.extend(result.artifact_ids)
    if deps.request_ledger is not None and deps.request_history_available:
        usage = {**usage, **request_usage(
            deps.request_ledger, RequestScope(run_id, project_id, "planner"),
        )}
    else:
        usage["llm_calls"] = int(usage.get("llm_calls", 0)) + ctx.llm_calls_used

    if result.status == "error":
        _finish_step(
            status="failed",
            produced_artifacts=list(result.artifact_ids),
            produced_evidence=list(result.evidence_ids),
            step_warnings=list(result.warnings),
            error_code=(result.error.code if result.error else "STEP_FAILED"),
            error_message=(result.error.message if result.error else "step failed")[:500],
        )
        if store is not None and hasattr(store, "fail"):
            store.fail(key, error_code=(result.error.code if result.error else "STEP_FAILED"))
        attempts[step.id] = attempt_no
        terminal = attempts[step.id] >= deps.budget.max_step_attempts or (
            result.error is not None and result.error.code in {
                "REQUEST_BUDGET_EXHAUSTED", "REQUEST_ACCOUNTING_FAILED", "REQUEST_HISTORY_UNAVAILABLE",
            }
        )
        return {
            "step_attempts": attempts,
            "step_results": step_results,
            "step_refs": step_refs,
            "status": "failed" if terminal else "running",
            "last_error_code": (result.error.code if result.error else "STEP_FAILED"),
            "last_error_message": (result.error.message if result.error else "step failed")[:500],
        }

    _finish_step(
        status=persisted_step_status(result.status),
        result_payload=result.data,
        produced_artifacts=list(result.artifact_ids),
        produced_evidence=list(result.evidence_ids),
        step_warnings=list(result.warnings),
        error_code=None,
        error_message=None,
    )
    if deps.steps is None and store is not None and hasattr(store, "succeed"):
        store.succeed(key, result_ref=ref)
    completed.append(step.id)
    result_refs[step.id] = ref

    if deps.steps is None:
        deps.emit(
            run_id,
            "tool.finished",
            {
                "step_id": step.id,
                "skill_id": skill.manifest.id,
                "status": result.status,
                "evidence_ids": list(result.evidence_ids)[:20],
                "artifact_ids": list(result.artifact_ids)[:20],
            },
        )
        if result.evidence_ids:
            deps.emit(
                run_id,
                "evidence.added",
                {"step_id": step.id, "count": len(result.evidence_ids)},
            )

    return {
        "completed_step_ids": completed,
        "step_results": step_results,
        "step_refs": step_refs,
        "result_refs": result_refs,
        "evidence_ids": evidence_ids,
        "artifact_ids": artifact_ids,
        "usage": usage,
        "current_step_id": None,
        "status": "running",
        "last_error_code": None,
        "last_error_message": None,
    }


def has_more_steps(state: AgentState) -> bool:
    return next_step(state) is not None


__all__ = ["ToolResult", "execute", "has_more_steps", "next_step"]


def _persisted_usage(base: dict[str, int], payload: Any) -> dict[str, int]:
    """Add the tokens a skill reports on its output model to the persisted step usage.

    Only the DB row is affected: run-state usage keeps its budget-based ``llm_calls`` so
    replay behaviour is untouched.
    """
    usage = dict(base)
    reported = getattr(payload, "usage", None)
    if isinstance(reported, dict):
        for key, value in reported.items():
            try:
                usage[key] = int(usage.get(key, 0)) + int(value)
            except (TypeError, ValueError):
                continue
    return usage

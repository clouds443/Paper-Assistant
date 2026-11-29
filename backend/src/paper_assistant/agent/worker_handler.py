"""Worker handler that drives the LangGraph agent for one run.

The handler only orchestrates: the graph does planning/execution, the queue owns
leases, and ``waiting_input`` gives the lease back instead of blocking a worker.
"""

from __future__ import annotations

from paper_assistant.agent.runner import AgentRunner
from paper_assistant.core.logging import get_logger
from paper_assistant.jobs.execution_guard import execution_guard_scope
from paper_assistant.worker import JobContext, JobHandler, JobOutcome, WaitingForInput

AGENT_OPERATION = "agent.run"

logger = get_logger(__name__)


def make_agent_handler(runner: AgentRunner) -> JobHandler:
    def handler(ctx: JobContext) -> JobOutcome:
        if ctx.execution_guard is None:
            raise RuntimeError("formal Agent handler requires a claimed execution guard")
        with execution_guard_scope(ctx.execution_guard):
            result = runner.run_claimed(ctx.run_id)
            ctx.execution_guard.check()

        if result.interrupted:
            raise WaitingForInput(
                str((result.interrupt_payload or {}).get("question") or "user input required")
            )

        state = result.state
        return JobOutcome(
            status="succeeded" if result.status == "succeeded" else (
                "partial" if result.status == "partial" else "failed"
            ),
            output_refs={
                "artifact_ids": list(state.get("artifact_ids") or []),
                "artifacts_by_step": {
                    step_id: list(step.get("artifact_ids") or [])
                    for step_id, step in (state.get("step_results") or {}).items()
                },
                "steps": {
                    step_id: {
                        "status": step.get("status"),
                        "result_ref": step.get("result_ref"),
                        "artifact_ids": list(step.get("artifact_ids") or []),
                        "evidence_ids": list(step.get("evidence_ids") or []),
                    }
                    for step_id, step in (state.get("step_results") or {}).items()
                },
                "evidence_ids": list(state.get("evidence_ids") or []),
            },
            usage=runner.merge_usage(ctx.run_id, state),
            code=state.get("last_error_code"),
            message=state.get("last_error_message"),
        )

    return handler

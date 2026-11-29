"""Agent run orchestration: start, resume, cancel and persist the outcome.

``thread_id = run_id``: retrying the same run must reuse the same checkpoint
thread (design section 9.1).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from langgraph.types import Command
from sqlalchemy import select

from paper_assistant.agent.binding import BindingError, resolve_inputs
from paper_assistant.agent.builder import GRAPH_VERSION, build_graph, graph_config
from paper_assistant.agent.context import AgentDependencies, args_hash
from paper_assistant.agent.execution_log import ToolInvocationStore, invocation_key
from paper_assistant.agent.input_protocol import (
    InputProtocol,
    active_question,
    read_checkpoint,
    save_snapshot,
    snapshot_of,
)
from paper_assistant.agent.nodes.classify import classified_task_type
from paper_assistant.agent.planner import DeterministicPlanner, Planner
from paper_assistant.agent.policy import AgentBudget, AgentScope, PlanStep, TaskPlan
from paper_assistant.agent.recovery import (
    EnvironmentFingerprint,
    IncompatibleCheckpointError,
    ensure_resumable,
)
from paper_assistant.agent.request_budget import request_usage
from paper_assistant.agent.research_requests import (
    check_legacy_reader_plan,
    worker_research_context,
)
from paper_assistant.agent.state import AgentState, initial_state
from paper_assistant.agent.step_repository import StepRepository, persisted_step_status
from paper_assistant.core.config import Settings
from paper_assistant.core.errors import NotFoundError, ValidationFailedError
from paper_assistant.core.logging import get_logger
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Artifact, Job, Run, RunStep, ToolInvocation
from paper_assistant.infra.request_ledger import BudgetLedger, BudgetNotDeclared, RequestScope
from paper_assistant.jobs.execution_guard import (
    LeaseLostError,
    check_execution,
    current_execution_guard,
)
from paper_assistant.jobs.publication import publication
from paper_assistant.jobs.repository import RunRepository
from paper_assistant.providers.protocols import LLMProvider
from paper_assistant.providers.request_budget import RequestAccountingError
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.resource_lookup import SKILL as RESOURCE_SKILL
from paper_assistant.schemas.resource_lookup import STEP as RESOURCE_STEP
from paper_assistant.schemas.resource_lookup import TASK as RESOURCE_TASK
from paper_assistant.skills.registry import SkillRegistry, build_registry

logger = get_logger(__name__)


@dataclass
class AgentResult:
    run_id: str
    status: str
    state: dict[str, Any] = field(default_factory=dict)
    interrupted: bool = False
    interrupt_payload: dict[str, Any] | None = None


class AgentRunner:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        registry: SkillRegistry,
        planner: Planner,
        provider: LLMProvider | None = None,
        retrieval: RetrievalService | None = None,
        documents: Any = None,
        events: Any = None,
        store: Any = None,
        checkpoint_path: Path | None = None,
        capabilities: set[str] | None = None,
    ) -> None:
        self._database = database
        self._settings = settings
        self._registry = registry
        self._planner = planner
        self._provider = provider
        self._retrieval = retrieval
        self._documents = documents
        self._events = events
        self._store = store
        self._ledger = BudgetLedger(database)
        self._steps = StepRepository(self._database, self._store)
        self._checkpoint_path = checkpoint_path or settings.paths.checkpoints_db
        self._capabilities = capabilities or {
            "document.read",
            "artifact.write",
            "retrieval.index",
            "retrieval.search",
            "user.input",
        }

    # --- public API --------------------------------------------------------
    def run_claimed(self, run_id: str) -> AgentResult:
        """Continue a validated durable graph before considering fresh execution."""
        check_execution()
        run = self._load_run(run_id)
        if snapshot_of(run).get("_reading_generation"):
            # A terminal graph cannot be resumed with invoke(None). Each explicit
            # continuation has its own deterministic step/invocation identity.
            # Batch checkpoints and receipts are the durable replay boundary.
            return self.start(run_id)
        checkpoint = read_checkpoint(self._checkpoint_path, run_id)
        if checkpoint is not None:
            return self._recover(run, checkpoint)
        guard = current_execution_guard()
        if active_question(snapshot_of(run)) is not None or (guard and guard.lease.attempt > 1):
            raise IncompatibleCheckpointError("saved checkpoint is unavailable; start a new run",
                                              details={"reason": "checkpoint_unavailable"})
        return self.start(run_id)

    def _recover(self, run: Run, checkpoint: Any) -> AgentResult:
        payload = snapshot_of(run)
        environment = payload.get("environment")
        ensure_resumable(environment if isinstance(environment, dict) else None, self._fingerprint(run.task_type))
        values = checkpoint.checkpoint.get("channel_values", {})
        config = checkpoint.config.get("configurable", {})
        valid = (config.get("thread_id") == run.id and config.get("checkpoint_ns", "") == ""
                 and values.get("run_id") == run.id and values.get("project_id") == run.project_id
                 and values.get("selected_paper_ids", []) == payload.get("paper_ids", [])
                 and values.get("dataset_ids", []) == payload.get("dataset_ids", []))
        question = active_question(payload)
        command: Command[Any] | None = None
        if question is not None:
            prior = self._steps.latest_for_step(run.id, question["step_id"])
            plan_steps = (values.get("plan") or {}).get("steps", [])
            valid = valid and prior is not None and prior.attempt == question["attempt"]
            valid = valid and any(step.get("id") == question["step_id"] for step in plan_steps)
            anchor = question.get("checkpoint_id")
            if anchor:
                ancestor = checkpoint
                seen = set()
                while ancestor is not None and ancestor.checkpoint["id"] != anchor:
                    parent = (ancestor.parent_config or {}).get("configurable", {}).get("checkpoint_id")
                    if not parent or parent in seen:
                        ancestor = None
                        break
                    seen.add(parent)
                    ancestor = read_checkpoint(self._checkpoint_path, run.id, parent)
                valid = valid and ancestor is not None
            elif question.get("receipt"):
                valid = False
            receipt = question.get("receipt")
            if receipt and checkpoint.checkpoint["id"] == anchor:
                command = Command(resume=receipt["answer"])
            # A saved interrupt already has immutable question bytes. Associate
            # only that same question; a durable snapshot cannot silently change
            # the question/schema while keeping the checkpoint identity.
            for _, channel, interrupts in checkpoint.pending_writes or []:
                if channel == "__interrupt__":
                    for saved_interrupt in interrupts:
                        saved_question = getattr(saved_interrupt, "value", None)
                        valid = valid and isinstance(saved_question, dict) and all(
                            saved_question.get(key) == question.get(key)
                            for key in ("interrupt_id", "step_id", "attempt", "question", "input_schema")
                        )
        if not valid:
            raise IncompatibleCheckpointError("checkpoint identities do not match durable run facts",
                                              details={"reason": "checkpoint_unavailable"})
        self._validate_recovery_facts(run, values)
        # Task writes may commit before the next complete checkpoint. invoke(None)
        # applies them, so their effective result identities need the same checks.
        pending_values = dict(values)
        for _, channel, value in checkpoint.pending_writes or []:
            if channel in {"run_id", "project_id", "selected_paper_ids", "dataset_ids",
                           "plan", "step_attempts", "completed_step_ids", "step_results",
                           "step_refs", "result_refs", "artifact_ids", "evidence_ids",
                           "message", "task_type", "options", "conversation_id"}:
                pending_values[channel] = value
        if (pending_values.get("run_id") != run.id
                or pending_values.get("project_id") != run.project_id
                or pending_values.get("selected_paper_ids", []) != payload.get("paper_ids", [])
                or pending_values.get("dataset_ids", []) != payload.get("dataset_ids", [])):
            raise IncompatibleCheckpointError("pending checkpoint writes changed run scope")
        self._validate_recovery_facts(run, pending_values)
        deps = self._dependencies(run, payload)
        from paper_assistant.infra.checkpointer import sqlite_checkpointer
        try:
            with sqlite_checkpointer(self._checkpoint_path) as saver:
                graph = build_graph(deps, checkpointer=saver)
                legacy_hint = (payload.get("_research_context") or {}).get("selected_text")
                if legacy_hint and graph.get_state(graph_config(run.id)).next:
                    check_legacy_reader_plan(payload, deps.research_context, checkpoint)
                return self._invoke(graph, initial_state(run_id=run.id, project_id=run.project_id),
                                    run, resume_command=command, recover=True)
        except LeaseLostError:
            raise
        except Exception:
            self._persist_usage(run.id)
            raise

    def _validate_recovery_facts(self, run: Run, values: dict[str, Any]) -> None:
        """Bind saved results to the exact durable attempt and invocation receipt.

        A checkpoint can lag the atomic result commit. In that window the durable
        success must have its receipt before execute may replay it; absence must
        never turn a committed model result into another request.
        """
        try:
            accepted = _accepted_state(run, snapshot_of(run))
            if (any(values.get(key) != accepted[key]
                    for key in ("message", "options", "conversation_id"))
                    or values.get("task_type") not in {
                        accepted["task_type"], classified_task_type(accepted["message"], accepted["task_type"]),
                    }):
                raise ValueError("saved instructions differ from accepted run input")
            plan = TaskPlan.model_validate(values["plan"]) if values.get("plan") else None
            planned = {step.id: step for step in plan.steps} if plan else {}
            with self._database.session() as session:
                rows = list(session.scalars(select(RunStep).where(RunStep.run_id == run.id)))
                receipts = {item.idempotency_key: item for item in session.scalars(
                    select(ToolInvocation).where(ToolInvocation.run_id == run.id))}
            by_id = {row.id: row for row in rows}
            latest = {row.step_id: row for row in sorted(rows, key=lambda item: item.attempt)}
            for completed_receipt in receipts.values():
                if completed_receipt.status == "succeeded":
                    committed = by_id.get(completed_receipt.result_ref or "")
                    if (committed is None or committed.project_id != run.project_id
                            or committed.step_id != completed_receipt.step_id
                            or committed.status not in {"succeeded", "partial"}):
                        raise ValueError("invocation receipt has no matching committed attempt")
            for row in latest.values():
                retrying = row.status == "failed" and values.get("status") == "running"
                if (row.status == "running" or retrying) and row.step_id not in planned:
                    raise ValueError("active attempt is missing from the saved plan")
                if ((row.status not in {"running", "succeeded", "partial"} and not retrying)
                        or row.step_id not in planned):
                    continue
                step = planned[row.step_id]
                registered = self._registry.try_get(step.skill_id)
                if registered is None:
                    raise ValueError("saved attempt references an unregistered skill")
                resolved, _ = resolve_inputs(
                    step.input, lookup=lambda step_id: self._steps.latest_for_step(run.id, step_id),
                    kind_lookup=self._store.kind_of if self._store is not None else None,
                )
                key = invocation_key(run_id=run.id, step_id=row.step_id, tool_id=row.skill_id,
                                     tool_version=row.skill_version, args_hash=row.args_hash)
                receipt = receipts.get(key)
                receipt_status = "started" if row.status == "running" else "failed" if retrying else "succeeded"
                if (row.project_id != run.project_id or row.skill_id != step.skill_id
                        or row.skill_version != registered.manifest.version
                        or args_hash(json.loads(row.input_json)) != row.args_hash
                        or args_hash(resolved) != row.args_hash
                        or receipt is None
                        or receipt.status != receipt_status
                        or (retrying and receipt.result_ref not in {None, row.id})
                        or (row.status in {"succeeded", "partial"} and receipt.result_ref != row.id)
                        or receipt.step_id != row.step_id
                        or receipt.tool_id != row.skill_id or receipt.tool_version != row.skill_version
                        or receipt.args_hash != row.args_hash):
                    raise ValueError("saved attempt input or invocation binding is inconsistent")
            for step_id, attempt in values.get("step_attempts", {}).items():
                if (step_id not in planned or type(attempt) is not int or attempt < 0
                        or step_id not in latest or attempt > latest[step_id].attempt):
                    raise ValueError("saved attempt does not match durable attempts")
            for refs in (values.get("step_refs", {}), values.get("result_refs", {})):
                for step_id, row_id in refs.items():
                    referenced = by_id.get(row_id)
                    if (referenced is None or step_id not in planned or referenced.step_id != step_id
                            or referenced.project_id != run.project_id):
                        raise ValueError("saved result reference does not belong to this step")
            saved_results = values.get("step_results", {})
            for step_id, result in saved_results.items():
                saved_row = by_id.get(result.get("result_ref"))
                if (saved_row is None or step_id not in planned or saved_row.step_id != step_id
                        or saved_row.project_id != run.project_id
                        or saved_row.skill_id != planned[step_id].skill_id
                        or persisted_step_status(result.get("status")) != saved_row.status
                        or result.get("artifact_ids", []) != json.loads(saved_row.artifact_ids_json)
                        or result.get("evidence_ids", []) != json.loads(saved_row.evidence_ids_json)):
                    raise ValueError("saved result does not match its durable attempt")
            for step_id in values.get("completed_step_ids", []):
                if step_id not in saved_results or saved_results[step_id].get("status") not in {
                    "ok", "succeeded", "partial",
                }:
                    raise ValueError("saved completion has no committed result")
            # Output channels may retain references from earlier failed/partial
            # attempts. Validate contribution and ownership without replacing
            # those channels with a success-only union or changing their order.
            for channel, column in (("artifact_ids", "artifact_ids_json"),
                                    ("evidence_ids", "evidence_ids_json")):
                aggregate = values.get(channel, [])
                contributed = {reference for row in rows if row.project_id == run.project_id
                               for reference in json.loads(getattr(row, column))}
                if (not isinstance(aggregate, list)
                        or not all(isinstance(reference, str) for reference in aggregate)
                        or not set(aggregate) <= contributed):
                    raise ValueError("aggregate output is not supported by durable attempts")
            with self._database.session() as session:
                for artifact_id in values.get("artifact_ids", []):
                    artifact = session.get(Artifact, artifact_id)
                    if artifact is not None and artifact.project_id != run.project_id:
                        raise ValueError("aggregate artifact belongs to another project")
        except (ValueError, TypeError, KeyError, AttributeError, BindingError) as exc:
            raise IncompatibleCheckpointError(
                "checkpoint results do not match durable attempts and receipts",
                details={"reason": "checkpoint_unavailable"},
            ) from exc

    def start(self, run_id: str) -> AgentResult:
        check_execution()
        run = self._load_run(run_id)
        payload = _payload_of(run)
        state = _accepted_state(run, payload)
        deps = self._dependencies(run, payload)
        if deps.request_history_available:
            check_execution()
            with publication(self._database, run_id=run_id, project_id=run.project_id) as session:
                current = session.get(Run, run_id)
                assert current is not None
                snapshot = snapshot_of(current)
                if not snapshot.get("environment"):
                    snapshot["environment"] = self._fingerprint(run.task_type).as_dict()
                    save_snapshot(current, snapshot)

        from paper_assistant.infra.checkpointer import memory_checkpointer, sqlite_checkpointer

        try:
            if self._checkpoint_path is None or payload.get("_reading_generation"):
                graph = build_graph(deps, checkpointer=memory_checkpointer())
                return self._invoke(graph, state, run)

            with sqlite_checkpointer(self._checkpoint_path) as saver:
                graph = build_graph(deps, checkpointer=saver)  # type: ignore[arg-type]
                return self._invoke(graph, state, run)
        except LeaseLostError:
            raise
        except Exception:
            # A crash must not lose the tokens already spent: the worker marks the run
            # failed, but only this layer knows about the per-step usage rows.
            self._persist_usage(run.id)
            raise

    def resume(self, run_id: str, answer: dict[str, Any] | None = None) -> AgentResult:
        check_execution()
        run = self._load_run(run_id)
        payload = _payload_of(run)
        fingerprint = self._fingerprint(run.task_type)
        stored = run.input_snapshot_json and json.loads(run.input_snapshot_json).get(
            "environment"
        )
        ensure_resumable(stored if isinstance(stored, dict) else None, fingerprint)

        checkpoint = read_checkpoint(self._checkpoint_path, run_id)
        question = active_question(payload)
        if (checkpoint is None or question is None or not question.get("checkpoint_id")
                or checkpoint.config["configurable"]["checkpoint_id"] != question["checkpoint_id"]):
            raise IncompatibleCheckpointError("saved checkpoint is unavailable; start a new run",
                                              details={"reason": "checkpoint_unavailable"})

        deps = self._dependencies(run, payload)
        check_legacy_reader_plan(payload, deps.research_context, checkpoint)
        state = initial_state(run_id=run.id, project_id=run.project_id)

        from paper_assistant.infra.checkpointer import memory_checkpointer, sqlite_checkpointer

        try:
            command: Any = Command(resume=answer or {})
            if self._checkpoint_path is None:
                graph = build_graph(deps, checkpointer=memory_checkpointer())
                return self._invoke(graph, state, run, resume_command=command)

            with sqlite_checkpointer(self._checkpoint_path) as saver:
                graph = build_graph(deps, checkpointer=saver)  # type: ignore[arg-type]
                return self._invoke(graph, state, run, resume_command=command)
        except LeaseLostError:
            raise
        except Exception:
            self._persist_usage(run.id)
            raise

    # --- internals ---------------------------------------------------------
    def accepted_answer(self, run_id: str) -> dict[str, Any] | None:
        return InputProtocol(self._database).pending_answer(run_id)

    def _dependencies(self, run: Run, payload: dict[str, Any]) -> AgentDependencies:
        citation_papers: tuple[str, ...] = ()
        if payload.get("_citation_policy") is not None:
            from paper_assistant.citations.access import CitationReadPolicy
            policy = CitationReadPolicy.model_validate(payload["_citation_policy"])
            if (policy.project_id != run.project_id or
                    set(policy.root_paper_ids) != set(payload.get("paper_ids") or [])):
                raise ValidationFailedError("saved citation policy does not match run scope")
            citation_papers = tuple(grant.paper_id for grant in policy.grants)
        scope = AgentScope(
            project_id=run.project_id,
            paper_ids=tuple(str(item) for item in payload.get("paper_ids") or []),
            dataset_ids=tuple(str(item) for item in payload.get("dataset_ids") or []),
            citation_paper_ids=citation_papers,
        )
        reading_scope = (payload.get("_reading_request") or {}).get("scope") or {}
        configured_limit = self._settings.llm_max_calls
        if run.task_type == RESOURCE_TASK:
            configured_limit = 0
        if run.task_type == "translate" and reading_scope.get("kind") == "document":
            configured_limit = self._settings.translation_max_calls
        if run.task_type == "deep_read" and (payload.get("_reading_request") or {}).get("reading_mode") == "full_document":
            configured_limit = (payload["_reading_request"].get("max_llm_calls") or 80)
        turn = (payload.get("_research_context") or {}).get("reader_turn") or {}
        uncapped_reader_eval = (
            self._settings.app_env == "test"
            and self._settings.reader_qa_eval_uncapped_requests
            and run.task_type == "research.question"
            and bool(scope.paper_ids)
            and turn.get("mode") in {"quick", "research"}
        )
        history_available, run_limit = self._request_history(run, configured_limit, uncapped_reader_eval)
        budget = AgentBudget(
            max_llm_calls=run_limit,
            max_steps=self._settings.max_plan_steps,
            max_replans=self._settings.max_replans,
            max_step_attempts=2,
            deadline_seconds=int(self._settings.llm_timeout_seconds * 10),
        )
        planner = self._planner
        replay = (payload.get("_research_context") or {}).get("_answer_replay")
        if run.task_type == "research.question" and (turn.get("mode") == "quick" or replay is not None):
            question = replay["question"] if replay is not None else payload["message"]
            planner = DeterministicPlanner(goal=question, steps=[PlanStep(
                id="answer", skill_id="paper.grounded_qa",
                input={"question": question, "paper_ids": list(scope.paper_ids)},
            )])
            budget = replace(budget, max_replans=0, max_step_attempts=1)
        registry = self._run_registry(run.task_type)
        reading_version = None
        if payload.get("_reading_request") is not None:
            from paper_assistant.agent.reading_requests import reading_planner
            accepted = dict(payload["_reading_request"])
            if payload.get("_reading_generation"):
                accepted["max_llm_calls"] = payload["_reading_grant"]
            if accepted.get("scope") is not None:
                planner = reading_planner(run.task_type, list(scope.paper_ids), accepted,
                                          generation=payload.get("_reading_generation", 0))
            else:
                # A version-only link leaves the natural-language request to the planner.
                # Restrict it to the selected task's version-aware skill.
                if run.task_type not in {"deep_read", "translate"} or len(scope.paper_ids) != 1:
                    raise ValidationFailedError("invalid stored reading version")
                reading_version = accepted["document_version_id"]
                skill = registry.try_get(f"paper.{run.task_type}")
                registry = build_registry([skill] if skill is not None else [])
        capabilities = set(self._capabilities)
        if run.task_type == RESOURCE_TASK:
            grant = payload.get("_resource_request") or {}
            if not (grant.get("document_version_id") and tuple(scope.paper_ids) == (grant.get("paper_id"),)):
                raise ValidationFailedError("缺少明确的资料查找授权")
            planner = DeterministicPlanner(goal="查找当前论文的公开资料", steps=[PlanStep(
                id=RESOURCE_STEP, skill_id=RESOURCE_SKILL,
                input={field: grant[field] for field in ("paper_id", "document_version_id")})])
            budget = replace(budget, max_replans=0, max_step_attempts=1)
        else:
            capabilities.discard("resources.lookup")
        return AgentDependencies(
            registry=registry,
            planner=planner,
            reading_version=reading_version,
            scope=scope,
            budget=budget,
            capabilities=capabilities,
            llm=self._provider,
            retrieval=self._retrieval,
            documents=self._documents,
            events=self._events,
            invocations=ToolInvocationStore(self._database),
            steps=self._steps,
            store=self._store,
            request_ledger=self._ledger,
            request_history_available=history_available,
            inputs=InputProtocol(self._database),
            full_document_read=(run.task_type == "deep_read" and
                                (payload.get("_reading_request") or {}).get("reading_mode") == "full_document"),
            research_context=worker_research_context(payload.get("_research_context"), self._documents),
        )

    def _request_history(
        self, run: Run, configured_limit: int, uncapped_reader_eval: bool,
    ) -> tuple[bool, int | None]:
        """Only a pristine run may establish its first durable allowance.

        A first worker claim changes queued to running before entering AgentRunner.
        Claim attempt >1, prior steps/invocations/plan/usage, or a resumed/terminal
        status without a declaration cannot prove complete request history.
        """
        scope = RequestScope(run.id, run.project_id, "planner")
        try:
            limits = self._ledger.limits(scope)
            return True, None if uncapped_reader_eval and limits.uncapped_reader_eval else limits.run_limit
        except BudgetNotDeclared:
            pass
        except Exception:
            raise RequestAccountingError("run budget could not be read") from None
        with self._database.session() as session:
            job = session.scalar(select(Job).where(Job.run_id == run.id))
            prior_steps = session.scalar(select(RunStep.id).where(RunStep.run_id == run.id).limit(1))
            prior_tools = session.scalar(select(ToolInvocation.id).where(
                ToolInvocation.run_id == run.id).limit(1))
        prior = (
            run.status not in {"queued", "running"}
            or bool(run.plan_json or run.output_refs_json or run.error_code)
            or bool(json.loads(run.usage_json or "{}"))
            or prior_steps is not None or prior_tools is not None
            or (job is not None and job.attempt > 1)
        )
        if prior:
            return False, configured_limit
        try:
            limits = self._ledger.declare(
                scope, run_limit=configured_limit, uncapped_reader_eval=uncapped_reader_eval,
            )
            return True, None if limits.uncapped_reader_eval else limits.run_limit
        except Exception:
            raise RequestAccountingError("run budget could not be persisted") from None

    def _invoke(
        self,
        graph: Any,
        state: AgentState,
        run: Run,
        *,
        resume_command: Any | None = None,
        recover: bool = False,
    ) -> AgentResult:
        from langgraph.errors import GraphInterrupt

        config = graph_config(run.id)
        check_execution()
        try:
            if resume_command is not None:
                result = graph.invoke(resume_command, config=config)
            elif recover:
                result = graph.invoke(None, config=config)
            else:
                result = graph.invoke(state, config=config)
        except GraphInterrupt as exc:
            check_execution()
            payload = _interrupt_payload(exc)
            self._persist_usage(run.id)
            self._persist_wait(run.id, graph, payload)
            return AgentResult(
                run_id=run.id,
                status="waiting_input",
                interrupted=True,
                interrupt_payload=payload,
            )

        check_execution()
        final_state = dict(result)
        interrupts = final_state.get("__interrupt__")
        if interrupts:
            payload = _interrupt_payload_from_state(interrupts)
            self._persist_usage(run.id)
            self._persist_wait(run.id, graph, payload)
            return AgentResult(
                run_id=run.id,
                status="waiting_input",
                state=final_state,
                interrupted=True,
                interrupt_payload=payload,
            )

        status = str(final_state.get("status") or "failed")
        self._persist_plan(run.id, final_state)
        merged_usage = self.merge_usage(run.id, final_state)
        self._mark_run(
            run.id,
            status,
            output_refs={
                "artifact_ids": list(final_state.get("artifact_ids") or []),
                "artifacts_by_step": {
                    step_id: list(result.get("artifact_ids") or [])
                    for step_id, result in (final_state.get("step_results") or {}).items()
                },
                "steps": {
                    step_id: {
                        "status": result.get("status"),
                        "result_ref": result.get("result_ref"),
                        "artifact_ids": list(result.get("artifact_ids") or []),
                        "evidence_ids": list(result.get("evidence_ids") or []),
                    }
                    for step_id, result in (final_state.get("step_results") or {}).items()
                },
                "evidence_ids": list(final_state.get("evidence_ids") or []),
            },
            usage=merged_usage,
            error_code=final_state.get("last_error_code"),
            error_message=final_state.get("last_error_message"),
        )
        return AgentResult(run_id=run.id, status=status, state=final_state)

    def _persist_wait(self, run_id: str, graph: Any, payload: dict[str, Any]) -> None:
        check_execution()
        checkpoint = graph.get_state(graph_config(run_id))
        state = dict(checkpoint.values)
        with publication(self._database, run_id=run_id) as session:
            run = session.get(Run, run_id)
            assert run is not None
            snapshot = snapshot_of(run)
            pending = active_question(snapshot)
            if pending is None or pending["interrupt_id"] != payload.get("interrupt_id"):
                raise IncompatibleCheckpointError("interrupt metadata could not be persisted")
            pending["checkpoint_id"] = checkpoint.config["configurable"]["checkpoint_id"]
            save_snapshot(run, snapshot)
            run.status = "waiting_input"
            if state.get("plan"):
                run.plan_json = json.dumps(state["plan"], ensure_ascii=False, sort_keys=True)
            run.output_refs_json = json.dumps({
                "artifact_ids": list(state.get("artifact_ids") or []),
                "steps": {key: {name: value.get(name) for name in (
                    "status", "result_ref", "artifact_ids", "evidence_ids",
                )} for key, value in (state.get("step_results") or {}).items()},
                "evidence_ids": list(state.get("evidence_ids") or []),
            }, ensure_ascii=False, sort_keys=True)

    def _load_run(self, run_id: str) -> Run:
        with self._database.session() as session:
            run = RunRepository(session).get(run_id)
            if run is None:
                raise NotFoundError("run not found", details={"run_id": run_id})
            return run

    def merge_usage(self, run_id: str, final_state: dict[str, Any]) -> dict[str, int]:
        """Return all authoritative requests once, or preserve untouched legacy usage."""
        run = self._load_run(run_id)
        scope = RequestScope(run_id, run.project_id, "planner")
        try:
            self._ledger.limits(scope)
        except BudgetNotDeclared:
            # Old reported values remain untouched; unknown history is not a zero.
            return dict(json.loads(run.usage_json or "{}"))
        usage = request_usage(self._ledger, scope)
        prior = json.loads(run.usage_json or "{}")
        planned = (final_state.get("usage") or {}).get("planned_llm_calls")
        if planned is None:
            planned = prior.get("planned_llm_calls")
        if planned is not None:
            usage["planned_llm_calls"] = int(planned)
        return usage

    def _persist_usage(self, run_id: str) -> None:
        """Write the usage accumulated by the steps so far, even if the run crashes."""
        guard = current_execution_guard()
        if guard is not None:
            # The ledger is independent accounting; a Run snapshot is mutable
            # business state and must not clobber the next owner's snapshot.
            guard.check_lease()
        usage = self.merge_usage(run_id, {})
        if not usage:
            return
        with publication(self._database, run_id=run_id, check_cancel=False) as session:
            run = session.get(Run, run_id)
            if run is not None:
                run.usage_json = json.dumps(usage, ensure_ascii=False, sort_keys=True)

    def _persist_plan(self, run_id: str, final_state: dict[str, Any]) -> None:
        """Store the accepted plan so a failed run can still be inspected later."""
        check_execution()
        plan = final_state.get("plan")
        if not plan:
            return
        with publication(self._database, run_id=run_id) as session:
            run = session.get(Run, run_id)
            if run is None:  # pragma: no cover
                return
            run.plan_json = json.dumps(plan, ensure_ascii=False, sort_keys=True)

    def _mark_run(
        self,
        run_id: str,
        status: str,
        *,
        output_refs: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        check_execution()
        with publication(self._database, run_id=run_id) as session:
            run = session.get(Run, run_id)
            if run is None:  # pragma: no cover
                return
            run.status = status
            if output_refs is not None:
                run.output_refs_json = json.dumps(output_refs, ensure_ascii=False, sort_keys=True)
            if usage is not None:
                run.usage_json = json.dumps(usage, ensure_ascii=False, sort_keys=True)
            if error_code:
                run.error_code = error_code
                run.error_message = (error_message or error_code)[:2000]
            if status in {"succeeded", "partial", "failed", "cancelled", "waiting_input"}:
                run.cancel_requested = run.cancel_requested if status != "cancelled" else True

    def _run_registry(self, task_type: str) -> SkillRegistry:
        if RESOURCE_SKILL not in self._registry.ids():
            return self._registry
        ids = {RESOURCE_SKILL} if task_type == RESOURCE_TASK else self._registry.ids() - {RESOURCE_SKILL}
        return build_registry([self._registry.get(key) for key in sorted(ids)])

    def _fingerprint(self, task_type: str = "") -> EnvironmentFingerprint:
        scoped = self._run_registry(task_type)
        registry = [{"manifest": scoped.get(key).manifest.model_dump(mode="json"),
                     "input": scoped.get(key).input_model.model_json_schema(),
                     "output": scoped.get(key).output_model.model_json_schema()}
                    for key in sorted(scoped.ids())]
        digest = hashlib.sha256(json.dumps(registry, sort_keys=True).encode("utf-8")).hexdigest()
        return EnvironmentFingerprint(
            graph_version=GRAPH_VERSION + ":" + str(getattr(self._planner, "catalogue_version", "base")),
            registry_fingerprint=digest,
            model_id=(f"{getattr(self._provider, 'provider_name', type(self._provider).__name__)}:"
                      f"{getattr(self._provider, 'model', 'none')}" if self._provider else "none"),
        )


def _accepted_state(run: Run, payload: dict[str, Any]) -> AgentState:
    """Build initial immutable inputs identically for first execution and recovery."""
    citation_sources = []
    if payload.get("_citation_policy") is not None:
        from paper_assistant.citations.access import CitationReadPolicy
        policy = CitationReadPolicy.model_validate(payload["_citation_policy"])
        citation_sources = [{"paper_id": grant.paper_id,
            "document_version_id": grant.document_version_id, "snapshot_id": grant.snapshot_id}
            for grant in policy.grants if grant.snapshot_id is not None]
    return initial_state(
        run_id=run.id, project_id=run.project_id, conversation_id=run.conversation_id or "",
        task_type=str(payload.get("task_type") or run.task_type),
        message=str(payload.get("message") or ""),
        selected_paper_ids=[str(item) for item in payload.get("paper_ids") or []],
        dataset_ids=[str(item) for item in payload.get("dataset_ids") or []],
        options=({"research_context": payload["_research_context"]} if "_research_context" in payload
                 else dict(payload.get("options") or {})),
        citation_sources=citation_sources,
    )


def _payload_of(run: Run) -> dict[str, Any]:
    if not run.input_snapshot_json:
        return {}
    try:
        parsed = json.loads(run.input_snapshot_json)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _interrupt_payload(exc: BaseException) -> dict[str, Any]:
    interrupts = getattr(exc, "args", ())
    if interrupts and isinstance(interrupts[0], list) and interrupts[0]:
        first = interrupts[0][0]
        value = getattr(first, "value", None)
        if isinstance(value, dict):
            return value
    return {"question": "additional input required"}


def _interrupt_payload_from_state(interrupts: Any) -> dict[str, Any]:
    """LangGraph surfaces pending interrupts in the final state."""
    items = interrupts if isinstance(interrupts, (list, tuple)) else [interrupts]
    for item in items:
        value = getattr(item, "value", None)
        if isinstance(value, dict):
            return value
    return {"question": "additional input required"}

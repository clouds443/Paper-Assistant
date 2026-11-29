"""Durable run submission with idempotency keys."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, text

from paper_assistant.agent.input_protocol import (
    active_question,
    protocol_of,
    recovery_reason,
    save_snapshot,
    snapshot_of,
)
from paper_assistant.core.config import Settings
from paper_assistant.core.errors import ConflictError, IdempotencyConflictError, NotFoundError
from paper_assistant.core.time import Clock, SystemClock, as_utc
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Project, Run, RunEvent
from paper_assistant.jobs.events import EventRepository
from paper_assistant.jobs.publication import publication
from paper_assistant.jobs.repository import JobRepository, RunRepository
from paper_assistant.schemas.runs import (
    AcceptedRunInput,
    PendingRunInput,
    ResumeRunResponse,
    RunDetail,
    RunError,
    RunOutputStep,
    RunPlan,
    RunPlanStep,
    RunSummary,
)


def request_fingerprint(operation: str, task_type: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"operation": operation, "task_type": task_type, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def to_run_summary(run: Run) -> RunSummary:
    artifact_ids: list[str] = []
    if run.output_refs_json:
        try:
            parsed = json.loads(run.output_refs_json)
        except json.JSONDecodeError:
            parsed = {}
        if isinstance(parsed, dict):
            raw = parsed.get("artifact_ids")
            if isinstance(raw, list):
                artifact_ids = [str(item) for item in raw]

    error = None
    if run.error_code:
        error = RunError(
            code=run.error_code,
            message=run.error_message or run.error_code,
            retryable=False,
        )

    usage = json.loads(run.usage_json or "{}")
    ledger_usage = usage.get("accounting_version") == 1
    return RunSummary(
        run_id=run.id,
        project_id=run.project_id,
        task_type=run.task_type,
        operation=run.operation,
        status=run.status,  # type: ignore[arg-type]
        cancel_requested=run.cancel_requested,
        parent_run_id=run.parent_run_id,
        artifact_ids=artifact_ids,
        usage=usage,
        usage_source=("request_ledger_v1" if ledger_usage else
                      "legacy_reported" if usage else "unavailable"),
        usage_scope=("run_all_requests" if ledger_usage else "legacy" if usage else "unavailable"),
        error=error,
        created_at=as_utc(run.created_at),
        updated_at=as_utc(run.updated_at),
    )


class JobService:
    """Application service for submitting and inspecting durable runs."""

    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        clock: Clock | None = None,
        events: EventRepository | None = None,
    ) -> None:
        self._database = database
        self._settings = settings
        self._clock = clock or SystemClock()
        self._events = events or EventRepository(database)

    @property
    def events(self) -> EventRepository:
        return self._events

    def has_submission(self, project_id: str, operation: str, idempotency_key: str | None) -> bool:
        """Allow receipt confirmation before mutable source prerequisites are checked."""
        if not idempotency_key:
            return False
        with self._database.session() as session:
            return session.scalar(select(Run.id).where(Run.project_id == project_id,
                Run.operation == operation, Run.idempotency_key == idempotency_key)) is not None

    def submit(
        self,
        *,
        project_id: str,
        operation: str,
        task_type: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
        budget: dict[str, Any] | None = None,
        conversation_id: str | None = None,
        parent_run_id: str | None = None,
    ) -> RunSummary:
        fingerprint = request_fingerprint(operation, task_type, payload)
        now = as_utc(self._clock.now())

        # Existing publication scope serializes before ownership/receipt reads and
        # composes with a same-engine active execution publication, if present.
        # All mutable source/index validation happens before this short scope.
        with publication(self._database, project_id=project_id) as session:
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found", details={"project_id": project_id})

            if idempotency_key:
                existing = session.execute(
                    select(Run).where(
                        Run.project_id == project_id,
                        Run.operation == operation,
                        Run.idempotency_key == idempotency_key,
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    if existing.request_hash != fingerprint:
                        raise IdempotencyConflictError(
                            "the same Idempotency-Key was used with a different payload",
                            details={
                                "idempotency_key": idempotency_key,
                                "existing_run_id": existing.id,
                            },
                        )
                    return to_run_summary(existing)

            run_repo = RunRepository(session)
            run = run_repo.add(
                project_id=project_id,
                task_type=task_type,
                operation=operation,
                idempotency_key=idempotency_key,
                request_hash=fingerprint,
                input_snapshot=payload,
                budget=budget,
                conversation_id=conversation_id,
                parent_run_id=parent_run_id,
            )
            run.created_at = now
            run.updated_at = now
            JobRepository(session).add(run_id=run.id)
            self._events.append_in_session(
                session,
                run.id,
                "run.queued",
                {
                    "operation": operation,
                    "task_type": task_type,
                    "idempotency_key": idempotency_key,
                },
            )
            return to_run_summary(run)

    def get_run(self, run_id: str) -> RunDetail:
        with self._database.session() as session:
            # sqlite3 legacy transaction mode otherwise does not BEGIN for SELECT.
            session.execute(text("BEGIN"))
            run = RunRepository(session).get(run_id)
            if run is None:
                raise NotFoundError("run not found", details={"run_id": run_id})
            snapshot = snapshot_of(run)
            pending = active_question(snapshot) if run.status == "waiting_input" else None
            reason = (recovery_reason(snapshot, self._settings.paths.checkpoints_db, run_id)
                      if run.status == "waiting_input" else None)
            plan = json.loads(run.plan_json or "null")
            if plan and run.task_type == "research.question" and run.status == "failed":
                # Older workers persisted the last proposal even if validation rejected it.
                verdict = session.scalar(select(func.json_extract(RunEvent.payload_json, "$.valid")).where(
                    RunEvent.run_id == run_id, RunEvent.event_type == "plan.ready",
                    func.json_extract(RunEvent.payload_json, "$.step_id") == "validate",
                ).order_by(RunEvent.seq.desc()).limit(1))
                if verdict == 0:
                    plan = None
            outputs = json.loads(run.output_refs_json or "{}")
            return RunDetail(
                **to_run_summary(run).model_dump(),
                pending_input=PendingRunInput.model_validate({
                    key: pending[key] for key in PendingRunInput.model_fields if key in pending
                }) if pending else None,
                recovery_unavailable_reason=reason,  # type: ignore[arg-type]
                accepted_input=AcceptedRunInput(
                    message=str(snapshot.get("message") or ""),
                    paper_ids=list(snapshot.get("paper_ids") or []),
                    dataset_ids=list(snapshot.get("dataset_ids") or []),
                    document_version_id=(snapshot.get("_reading_request") or {}).get("document_version_id"),
                    scope=(snapshot.get("_reading_request") or {}).get("scope"),
                    delivery_options=(snapshot.get("options") if run.task_type.startswith("delivery.") else None),
                ) if snapshot else None,
                plan=RunPlan(goal=plan["goal"], steps=[RunPlanStep(
                    step_id=s["id"], skill_id=s["skill_id"], depends_on=s.get("depends_on", []),
                ) for s in plan.get("steps", [])]) if isinstance(plan, dict) else None,
                output_steps={key: RunOutputStep.model_validate(value)
                              for key, value in outputs.get("steps", {}).items()},
                last_event_seq=session.scalar(select(func.max(RunEvent.seq)).where(
                    RunEvent.run_id == run_id)) or 0,
            )

    def list_runs(
        self, project_id: str, limit: int = 50, operation: str | None = None
    ) -> list[RunSummary]:
        with self._database.session() as session:
            runs = RunRepository(session).list_for_project(
                project_id, limit=limit, operation=operation
            )
            return [to_run_summary(run) for run in runs]

    def request_cancel(self, run_id: str, *, reason: str | None = None) -> RunSummary:
        from paper_assistant.jobs.queue import Queue

        Queue(self._database, events=self._events).request_cancel(run_id, reason=reason)
        return self.get_run(run_id)

    def resume(self, run_id: str, answer: dict[str, Any], *, interrupt_id: str,
               resume_nonce: str) -> ResumeRunResponse:
        """Atomically accept one immutable answer and queue it once, across restarts."""
        fingerprint = request_fingerprint("resume", interrupt_id, answer)
        with self._database.session() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            run = RunRepository(session).get(run_id)
            if run is None:
                raise NotFoundError("run not found", details={"run_id": run_id})
            snapshot = snapshot_of(run)
            for question in protocol_of(snapshot).get("questions", []):
                receipt = question.get("receipt")
                if receipt is not None and receipt["resume_nonce"] == resume_nonce:
                    if (question["interrupt_id"] != interrupt_id
                            or receipt["answer_fingerprint"] != fingerprint):
                        raise IdempotencyConflictError(
                            "resume nonce was already used for another answer or question",
                            details={"reason": "nonce_reused"},
                        )
                    return ResumeRunResponse(**to_run_summary(run).model_dump(),
                                             accepted_interrupt_id=interrupt_id,
                                             resume_nonce=resume_nonce)
            pending = active_question(snapshot)
            if pending is not None and pending.get("receipt"):
                raise ConflictError("this question already has an accepted answer",
                                    details={"reason": "interrupt_already_answered"})
            if run.status != "waiting_input" or run.cancel_requested:
                raise ConflictError(
                    "run is not waiting for input",
                    details={"run_id": run_id, "status": run.status, "reason": "not_waiting"},
                )
            if pending is None or pending["interrupt_id"] != interrupt_id:
                raise ConflictError("answer does not identify the current question",
                                    details={"reason": "wrong_interrupt"})
            reason = recovery_reason(snapshot, self._settings.paths.checkpoints_db, run_id)
            if reason:
                raise ConflictError("saved run cannot safely resume; start a new run",
                                    details={"reason": reason})
            job = JobRepository(session).get_by_run(run_id)
            if job is None:
                raise ConflictError("run has no durable job", details={"reason": "job_unavailable"})
            pending["receipt"] = {"resume_nonce": resume_nonce,
                                  "answer_fingerprint": fingerprint, "answer": answer}
            save_snapshot(run, snapshot)
            run.status = "queued"
            run.updated_at = as_utc(self._clock.now())
            # The graph has persisted its wait even if the old worker never released.
            # Invalidate that worker before allowing its answered continuation.
            job.status = "queued"
            job.lease_owner = None
            job.lease_until = None
            job.fencing_token += 1
            job.next_attempt_at = None
            self._events.append_in_session(
                session, run_id, "run.queued", {"reason": "resume"}
            )
            return ResumeRunResponse(**to_run_summary(run).model_dump(),
                                     accepted_interrupt_id=interrupt_id, resume_nonce=resume_nonce)

    def list_events(self, run_id: str, *, after_seq: int = 0, limit: int = 200):  # type: ignore[no-untyped-def]
        # Existence check surfaces a 404 instead of an empty stream.
        self.get_run(run_id)
        return self._events.list_after(run_id, after_seq=after_seq, limit=limit)

    def count_queued(self, project_id: str) -> int:
        with self._database.session() as session:
            return len(
                [
                    run
                    for run in RunRepository(session).list_for_project(project_id, limit=500)
                    if run.status in {"queued", "running"}
                ]
            )

    def now(self) -> datetime:
        return as_utc(self._clock.now())

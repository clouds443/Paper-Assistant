"""Persisted step results: write on every attempt, read back for replay and for the API.

Contract (see docs/design/stage-b-step-persistence-and-binding.md):

* one row per (run, step, attempt); a retry creates a new attempt row, a replay updates
  the existing one through ``merge_replayed_step``;
* the result payload goes to the artifact store when one is available (keeps the row
  small); without a store it falls back to ``result_json`` so nothing is lost;
* ``get``/``list_for_run`` return plain dicts so nodes and routes do not depend on ORM rows.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select

from paper_assistant.core.time import utcnow
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Artifact, RunStep, ToolInvocation
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.jobs.events import EventRepository
from paper_assistant.jobs.publication import check_target, publication
from paper_assistant.schemas.common import ArtifactKind

MAX_INLINE_RESULT_BYTES = 256 * 1024


def persisted_step_status(tool_status: str) -> str:
    """Normalize serialized ToolResult statuses to durable attempt statuses."""
    return {"ok": "succeeded", "partial": "partial", "error": "failed"}.get(
        tool_status, tool_status
    )


@dataclass
class StepRecord:
    id: str
    run_id: str
    project_id: str
    step_id: str
    attempt: int
    seq: int
    skill_id: str
    status: str
    input: dict[str, Any] = field(default_factory=dict)
    input_refs: dict[str, str] = field(default_factory=dict)
    artifact_ids: list[str] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    result: Any = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    elapsed_ms: int | None = None


class StepRepository:
    def __init__(self, database: Database, store: ArtifactStore | None = None) -> None:
        self._database = database
        self._store = store

    # --- writes -----------------------------------------------------------
    @contextmanager
    def start_publication(self, *, run_id: str, project_id: str) -> Iterator[None]:
        """Publish the Step, Invocation and start event as one short transaction."""
        with publication(self._database, run_id=run_id, project_id=project_id):
            yield

    def begin(
        self,
        *,
        run_id: str,
        project_id: str,
        step_id: str,
        attempt: int,
        skill_id: str,
        skill_version: str,
        args_hash: str,
        input_payload: dict[str, Any],
        input_refs: dict[str, str] | None = None,
    ) -> str:
        """Insert (or reuse) the row for this attempt; returns the row id."""
        with publication(self._database, run_id=run_id, project_id=project_id) as session:
            existing = session.execute(
                select(RunStep).where(
                    RunStep.run_id == run_id,
                    RunStep.step_id == step_id,
                    RunStep.attempt == attempt,
                )
            ).scalar_one_or_none()
            if existing is not None:
                existing.status = "running"
                existing.started_at = existing.started_at or _now()
                existing.input_json = _dump(input_payload)
                existing.input_refs_json = _dump(dict(input_refs or {}))
                return existing.id
            seq = (
                session.execute(
                    select(func.coalesce(func.max(RunStep.seq), 0)).where(
                        RunStep.run_id == run_id
                    )
                ).scalar_one()
                or 0
            )
            row = RunStep(
                run_id=run_id,
                project_id=project_id,
                step_id=step_id,
                attempt=attempt,
                seq=int(seq) + 1,
                skill_id=skill_id,
                skill_version=skill_version,
                args_hash=args_hash,
                status="running",
                input_json=_dump(input_payload),
                input_refs_json=_dump(dict(input_refs or {})),
                artifact_ids_json="[]",
                evidence_ids_json="[]",
                warnings_json="[]",
                usage_json="{}",
                started_at=_now(),
            )
            session.add(row)
            session.flush()
            return row.id

    def finish(
        self,
        row_id: str,
        *,
        status: str,
        result: Any = None,
        artifact_ids: list[str] | None = None,
        evidence_ids: list[str] | None = None,
        warnings: list[str] | None = None,
        usage: dict[str, int] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        invocation_key: str | None = None,
        events: list[tuple[str, dict[str, Any]]] | None = None,
    ) -> None:
        payload = _payload_bytes(result)
        staged = None
        if payload is not None and self._store is not None:
            with self._database.session() as read_session:
                source = read_session.get(RunStep, row_id)
                if source is None:
                    return
                check_target(run_id=source.run_id, project_id=source.project_id)
                if len(payload) <= MAX_INLINE_RESULT_BYTES or source.skill_id == "paper.deep_read":
                    staged = self._store.put_bytes(
                        source.project_id, ArtifactKind.RUN_STEP_RESULT, payload,
                        metadata={"run_id": source.run_id, "step_id": source.step_id}, register=False,
                    )
        with publication(self._database) as session:
            row = session.get(RunStep, row_id)
            if row is None:  # pragma: no cover - the row is created by begin()
                return
            check_target(run_id=row.run_id, project_id=row.project_id)
            for artifact_id in artifact_ids or []:
                artifact = session.get(Artifact, artifact_id)
                if artifact is not None:
                    check_target(project_id=artifact.project_id)
            row.status = status
            row.artifact_ids_json = _dump(list(artifact_ids or []))
            row.evidence_ids_json = _dump(list(evidence_ids or []))
            row.warnings_json = _dump(list(warnings or []))
            if usage is not None:
                row.usage_json = _dump(dict(usage))
            row.error_code = error_code
            row.error_message = (error_message or None) and error_message[:2000]
            row.finished_at = _now()
            if staged is not None and self._store is not None:
                descriptor = self._store.publish(staged)
                row.result_artifact_id = descriptor.artifact_id
                row.result_json = None
            elif payload is not None and len(payload) <= MAX_INLINE_RESULT_BYTES:
                row.result_json = payload.decode("utf-8")
            elif payload is not None:
                # Too large to inline: keep the row small even without a store.
                row.result_json = None
                row.error_message = (row.error_message or "") + " [result omitted: too large]"

            if invocation_key is not None:
                invocation = session.scalar(select(ToolInvocation).where(
                    ToolInvocation.idempotency_key == invocation_key))
                if invocation is None or invocation.run_id != row.run_id or invocation.step_id != row.step_id:
                    raise ValueError("step publication does not match its invocation")
                invocation.status = "succeeded" if status in {"succeeded", "partial"} else "failed"
                invocation.result_ref = row.id
                invocation.error_code = error_code
            for event_type, event_payload in events or []:
                EventRepository(self._database).append_in_session(
                    session, row.run_id, event_type, event_payload)

    def update_usage(self, row_id: str, usage: dict[str, int] | None) -> None:
        """Refresh accounting without changing paused/crashed attempt metadata."""
        if usage is None:
            return
        with publication(self._database, check_cancel=False) as session:
            row = session.get(RunStep, row_id)
            if row is not None:
                check_target(run_id=row.run_id, project_id=row.project_id)
                row.usage_json = _dump(usage)

    # --- reads ------------------------------------------------------------
    def get(self, row_id: str) -> StepRecord | None:
        with self._database.session() as session:
            row = session.get(RunStep, row_id)
            if row is None:
                return None
            return self._to_record(row, session)

    def list_for_run(self, run_id: str) -> list[StepRecord]:
        with self._database.session() as session:
            rows = (
                session.execute(
                    select(RunStep).where(RunStep.run_id == run_id).order_by(RunStep.seq)
                )
                .scalars()
                .all()
            )
            return [self._to_record(row, session) for row in rows]

    def latest_for_step(self, run_id: str, step_id: str) -> StepRecord | None:
        with self._database.session() as session:
            row = session.execute(
                select(RunStep)
                .where(RunStep.run_id == run_id, RunStep.step_id == step_id)
                .order_by(RunStep.attempt.desc())
                .limit(1)
            ).scalar_one_or_none()
            if row is None:
                return None
            return self._to_record(row, session)

    def for_attempt(self, run_id: str, step_id: str, attempt: int) -> StepRecord | None:
        """Read exactly one scoped attempt; missing history never falls back to latest."""
        with self._database.session() as session:
            row = session.scalar(select(RunStep).where(
                RunStep.run_id == run_id, RunStep.step_id == step_id,
                RunStep.attempt == attempt,
            ))
            return self._to_record(row, session) if row is not None else None

    # --- internals --------------------------------------------------------
    def _to_record(self, row: RunStep, session: Any) -> StepRecord:
        result: Any = None
        if row.result_artifact_id and self._store is not None:
            try:
                raw = self._store.read_bytes(row.project_id, row.result_artifact_id)
                result = json.loads(raw.decode("utf-8"))
            except Exception:  # a missing payload must not break the read
                result = None
        elif row.result_json:
            try:
                result = json.loads(row.result_json)
            except json.JSONDecodeError:
                result = None
        elapsed = None
        if row.started_at and row.finished_at:
            elapsed = int((row.finished_at - row.started_at).total_seconds() * 1000)
        return StepRecord(
            id=row.id,
            run_id=row.run_id,
            project_id=row.project_id,
            step_id=row.step_id,
            attempt=row.attempt,
            seq=row.seq,
            skill_id=row.skill_id,
            status=row.status,
            input=json.loads(row.input_json or "{}"),
            input_refs=json.loads(row.input_refs_json or "{}"),
            artifact_ids=json.loads(row.artifact_ids_json or "[]"),
            evidence_ids=json.loads(row.evidence_ids_json or "[]"),
            warnings=json.loads(row.warnings_json or "[]"),
            usage=json.loads(row.usage_json or "{}"),
            result=result,
            error_code=row.error_code,
            error_message=row.error_message,
            started_at=row.started_at.isoformat() if row.started_at else None,
            finished_at=row.finished_at.isoformat() if row.finished_at else None,
            elapsed_ms=elapsed,
        )


def merge_replayed_step(state: Mapping[str, Any], record: StepRecord) -> dict[str, Any]:
    """Rebuild the state delta of a step whose result was already committed.

    Without this, a crash between "result committed" and "checkpoint advanced" loses the
    step's artifacts: the replay branch used to return only ``completed_step_ids``.
    """
    completed = list(state.get("completed_step_ids") or [])
    if record.step_id not in completed:
        completed.append(record.step_id)
    step_results = dict(state.get("step_results") or {})
    step_results[record.step_id] = {
        "status": record.status,
        "warnings": list(record.warnings),
        "evidence_ids": list(record.evidence_ids),
        "artifact_ids": list(record.artifact_ids),
        "result_ref": record.id,
    }
    step_refs = dict(state.get("step_refs") or {})
    step_refs[record.step_id] = record.id
    artifact_ids = list(state.get("artifact_ids") or [])
    for artifact_id in record.artifact_ids:
        if artifact_id not in artifact_ids:
            artifact_ids.append(artifact_id)
    evidence_ids = list(state.get("evidence_ids") or [])
    for evidence_id in record.evidence_ids:
        if evidence_id not in evidence_ids:
            evidence_ids.append(evidence_id)
    return {
        "completed_step_ids": completed,
        "step_results": step_results,
        "step_refs": step_refs,
        "artifact_ids": artifact_ids,
        "evidence_ids": evidence_ids,
        "current_step_id": None,
        "status": "running",
    }


def _dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def prune_run_steps(database: Database, retention_days: int = 90, *, dry_run: bool = False) -> int:
    """Delete finished step rows older than the window; running rows are never removed.

    Result artifacts are not deleted here: the artifact registry has no purge API yet, so
    this function only removes rows. The CLI prints how many rows would go.
    """
    cutoff = utcnow() - timedelta(days=retention_days)
    with database.session() as session:
        stale = (
            session.execute(
                select(RunStep.id).where(
                    RunStep.created_at < cutoff,
                    RunStep.status != "running",
                )
            )
            .scalars()
            .all()
        )
        if stale and not dry_run:
            session.execute(delete(RunStep).where(RunStep.id.in_(stale)))
        return len(stale)


def prune_orphan_step_artifacts(
    database: Database,
    store: ArtifactStore,
    *,
    older_than_hours: int = 24,
    dry_run: bool = False,
) -> list[str]:
    """Delete ``run_step_result`` artifacts that no step row references.

    A crash between "artifact written" and "row updated" leaves such files behind; they
    are invisible through the API and only consume disk.
    """
    cutoff = utcnow() - timedelta(hours=older_than_hours)
    with database.session() as session:
        referenced = set(
            session.execute(
                select(RunStep.result_artifact_id).where(RunStep.result_artifact_id.is_not(None))
            )
            .scalars()
            .all()
        )
        candidates = [
            row
            for row in session.execute(select(Artifact).where(Artifact.created_at < cutoff))
            .scalars()
            .all()
            if row.kind == ArtifactKind.RUN_STEP_RESULT.value and row.id not in referenced
        ]
        ids = [row.id for row in candidates]
        projects = {row.id: row.project_id for row in candidates}
    if not dry_run:
        for artifact_id in ids:
            project_id = projects.get(artifact_id)
            if project_id:
                store.delete(project_id, artifact_id)
    return ids


def _payload_bytes(result: Any) -> bytes | None:
    if result is None:
        return None
    try:
        model_dump = getattr(result, "model_dump", None)
        payload = model_dump(mode="json") if callable(model_dump) else result
        return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    except (TypeError, ValueError):
        return None


def _now() -> datetime:
    return utcnow()

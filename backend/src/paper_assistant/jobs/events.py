"""Durable run events with per-run sequence numbers.

Events are written *before* they are streamed, so a client that reconnects can
replay from ``Last-Event-ID`` and never miss a state transition.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from paper_assistant.core.time import as_utc
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Run, RunEvent
from paper_assistant.jobs.execution_guard import current_execution_guard
from paper_assistant.jobs.publication import fence_session, publication
from paper_assistant.schemas.runs import RunEventOut

MAX_EVENT_PAYLOAD_BYTES = 64 * 1024
_QUEUE_EVENT = object()


@contextmanager
def _queue_event_authorization(session: Session, run_id: str) -> Iterator[None]:
    """Private authorization for one event in an already mutated Queue transaction."""
    connection = session.connection().connection.driver_connection
    if not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
        raise RuntimeError("queue event requires its physical write transaction")
    previous = session.info.get(_QUEUE_EVENT)
    session.info[_QUEUE_EVENT] = (session.get_transaction(), run_id)
    try:
        yield
    finally:
        if previous is None:
            session.info.pop(_QUEUE_EVENT, None)
        else:
            session.info[_QUEUE_EVENT] = previous



def _next_seq(session: Session, run_id: str) -> int:
    current = session.execute(
        select(func.coalesce(func.max(RunEvent.seq), 0)).where(RunEvent.run_id == run_id)
    ).scalar_one()
    return int(current) + 1


def to_out(event: RunEvent) -> RunEventOut:
    payload: dict[str, object] = {}
    if event.payload_json:
        try:
            parsed = json.loads(event.payload_json)
        except json.JSONDecodeError:
            parsed = {"raw": event.payload_json}
        if isinstance(parsed, dict):
            payload = parsed
    return RunEventOut(
        run_id=event.run_id,
        seq=event.seq,
        event_type=event.event_type,  # type: ignore[arg-type]
        payload=payload,
        schema_version=event.schema_version,
        timestamp=as_utc(event.created_at),
    )


class EventRepository:
    """Appends and reads run events, optionally within a caller's transaction."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def append_research_decision(self, run_id: str, payload: dict[str, Any]) -> None:
        # Replay can revisit a graph node after its event has been committed.
        # The write fence serializes this lookup with insertion for the run.
        with publication(self._database, run_id=run_id) as session:
            existing = session.scalar(select(RunEvent.id).where(
                RunEvent.run_id == run_id, RunEvent.event_type == "research.decision",
                func.json_extract(RunEvent.payload_json, "$.decision_id") == payload["decision_id"],
            ).limit(1))
            if existing is None:
                self.append_in_session(session, run_id, "research.decision", payload)

    def publish_plan(self, run_id: str, plan: dict[str, Any], payload: dict[str, Any]) -> None:
        """Readers observing plan.ready can read the same accepted plan immediately."""
        with publication(self._database, run_id=run_id) as session:
            run = session.get(Run, run_id)
            if run is None:
                raise ValueError("plan publication requires an existing run")
            run.plan_json = json.dumps(plan, ensure_ascii=False, sort_keys=True)
            self.append_in_session(session, run_id, "plan.ready", payload)

    def research_extension(self, run_id: str, review_key: str,
                           plan: dict[str, Any] | None = None,
                           accepted_plan: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Keep the accepted review plan across a worker crash before its graph checkpoint."""
        with publication(self._database, run_id=run_id) as session:
            previous = session.scalar(select(RunEvent.payload_json).where(
                RunEvent.run_id == run_id, RunEvent.event_type == "plan.ready",
                func.json_extract(RunEvent.payload_json, "$.review_key") == review_key,
            ).limit(1))
            if previous is not None:
                return json.loads(previous)["extension"]  # type: ignore[no-any-return]
            if plan is not None:
                payload = {
                    "step_id": "evidence_review", "valid": True, "review_key": review_key,
                    "extension": plan, "steps": [step["id"] for step in plan["steps"]],
                }
                if accepted_plan is not None:
                    self.publish_plan(run_id, accepted_plan, payload)
                else:
                    self.append_in_session(session, run_id, "plan.ready", payload)
            return plan

    def append(self, run_id: str, event_type: str, payload: dict[str, Any] | None = None) -> RunEventOut:
        last_error: IntegrityError | None = None
        for _ in range(3):
            try:
                with publication(self._database, run_id=run_id, serialize_unguarded=False) as session:
                    event = self.append_in_session(session, run_id, event_type, payload)
                    return to_out(event)
            except IntegrityError as exc:  # concurrent append on the same run
                # This method owns the whole transaction, so replaying it is safe.
                last_error = exc
        raise RuntimeError("could not allocate an event sequence") from last_error

    def append_in_session(
        self,
        session: Session,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
    ) -> RunEvent:
        """Append without committing, rolling back or retrying caller-owned work.

        A flush failure must escape so the owner rolls back the entire operation.
        Retrying only this event would silently discard other pending state/events.
        """
        if (current_execution_guard() is not None
                and session.info.get(_QUEUE_EVENT) != (session.get_transaction(), run_id)):
            fence_session(session, run_id=run_id)
        body = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
        if len(body.encode("utf-8")) > MAX_EVENT_PAYLOAD_BYTES:
            raise ValueError("event payload too large")

        event = RunEvent(
            run_id=run_id,
            seq=_next_seq(session, run_id),
            event_type=event_type,
            payload_json=body,
        )
        session.add(event)
        session.flush()
        return event

    def list_after(self, run_id: str, after_seq: int = 0, limit: int = 200) -> list[RunEventOut]:
        with self._database.session() as session:
            events = (
                session.execute(
                    select(RunEvent)
                    .where(RunEvent.run_id == run_id, RunEvent.seq > after_seq)
                    .order_by(RunEvent.seq)
                    .limit(limit)
                )
                .scalars()
                .all()
            )
            return [to_out(event) for event in events]

    def latest_seq(self, run_id: str) -> int:
        with self._database.session() as session:
            return int(
                session.execute(
                    select(func.coalesce(func.max(RunEvent.seq), 0)).where(
                        RunEvent.run_id == run_id
                    )
                ).scalar_one()
            )

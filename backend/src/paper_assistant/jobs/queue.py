"""SQLite-backed durable job queue with leased claims and fencing tokens.

Guarantees (design section 12.2):

* ``submit`` writes run + job + first event in a single transaction;
* ``claim`` atomically moves one queued (or lease-expired) job to running and
  increments ``fencing_token``;
* ``heartbeat``/``complete``/``fail``/``cancel`` only succeed while
  ``(lease_owner, fencing_token)`` still matches, so a slow worker can never
  overwrite the result of the worker that took over;
* no network or model call happens while a transaction is open.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.orm import Session

from paper_assistant.core.errors import ConflictError, NotFoundError
from paper_assistant.core.time import as_utc
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import FullReadCheckpoint, Job, Run, RunStep
from paper_assistant.jobs.events import EventRepository, _queue_event_authorization
from paper_assistant.jobs.lease import JobLease
from paper_assistant.jobs.repository import RunRepository
from paper_assistant.schemas.runs import RUN_TERMINAL_STATUSES

DEFAULT_LEASE_SECONDS = 60
MAX_ATTEMPTS = 3


def _cancel_reading_step(session: Session, run: Run, now: datetime) -> None:
    if run.task_type == "deep_read" and session.get(FullReadCheckpoint, run.id) is not None:
        # The cancelled guard intentionally prevents the skill itself from
        # publishing a result. Close its running attempt with the queue's fence.
        session.execute(update(RunStep).where(RunStep.run_id == run.id, RunStep.skill_id == "paper.deep_read",
                                               RunStep.status == "running").values(
            status="cancelled", error_code="CANCELLED", finished_at=now))


class Queue:
    def __init__(
        self,
        database: Database,
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        max_attempts: int = MAX_ATTEMPTS,
        events: EventRepository | None = None,
    ) -> None:
        self._database = database
        self._lease_seconds = lease_seconds
        self._max_attempts = max_attempts
        self._events = events or EventRepository(database)

    @property
    def events(self) -> EventRepository:
        return self._events

    def _append_event(self, session: Session, run_id: str, event_type: str,
                      payload: dict[str, Any] | None = None) -> Any:
        # Every caller is after a successful Queue CAS or an administrative
        # mutation under BEGIN IMMEDIATE. Authorization is for this transaction
        # and this run only, and expires before returning to any business caller.
        with _queue_event_authorization(session, run_id):
            return self._events.append_in_session(session, run_id, event_type, payload)

    # --- claim -------------------------------------------------------------
    def claim(self, worker_id: str, now: datetime) -> JobLease | None:
        now = as_utc(now)
        lease_until = now + timedelta(seconds=self._lease_seconds)
        claimable = or_(
            and_(
                Job.status == "queued",
                # Older releases left waiting runs queued. Keep those parked too.
                Run.status != "waiting_input",
                or_(Job.next_attempt_at.is_(None), Job.next_attempt_at <= now),
            ),
            and_(
                Job.status == "running",
                Job.lease_until.is_not(None),
                # A lease is expired *at* its deadline, matching JobLease.is_expired.
                Job.lease_until <= now,
            ),
        )
        candidate = (
            select(Job.id)
            .join(Run, Run.id == Job.run_id)
            .where(claimable, Run.status.not_in((*RUN_TERMINAL_STATUSES, "waiting_input")))
            .order_by(Job.created_at)
            .limit(1)
            .scalar_subquery()
        )

        with self._database.session() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            # A Run publication can commit before its final queue CAS. An expired
            # owner must be retired without rerunning a completed/parked graph.
            retired = session.execute(select(Job, Run).join(Run, Run.id == Job.run_id).where(
                Job.status == "running", Job.lease_until <= now,
                Run.status.in_((*RUN_TERMINAL_STATUSES, "waiting_input")),
            )).all()
            for stale_job, terminal_run in retired:
                stale_job.status = "succeeded" if terminal_run.status == "partial" else terminal_run.status
                stale_job.lease_owner = None
                stale_job.lease_until = None
                stale_job.next_attempt_at = None
                stale_job.fencing_token += 1
            session.flush()
            row = session.execute(
                update(Job)
                .where(Job.id == candidate)
                .values(
                    status="running",
                    lease_owner=worker_id,
                    lease_until=lease_until,
                    fencing_token=Job.fencing_token + 1,
                    attempt=Job.attempt + 1,
                    last_error=None,
                )
                .returning(Job.id, Job.run_id, Job.fencing_token, Job.attempt)
            ).first()
            if row is None:
                return None

            job_id, run_id, fencing_token, attempt = row
            run = session.get(Run, run_id)
            if run is None:  # pragma: no cover - foreign key guarantees this
                raise NotFoundError("run for claimed job is missing", details={"run_id": run_id})
            run.status = "running"
            run.updated_at = now
            self._append_event(
                session,
                run_id,
                "run.started",
                {
                    "worker_id": worker_id,
                    "attempt": attempt,
                    "fencing_token": fencing_token,
                },
            )
            return JobLease(
                job_id=job_id,
                run_id=run_id,
                project_id=run.project_id,
                worker_id=worker_id,
                fencing_token=fencing_token,
                attempt=attempt,
                expires_at=lease_until,
            )

    # --- lease maintenance --------------------------------------------------
    def heartbeat(self, lease: JobLease, now: datetime) -> bool:
        now = as_utc(now)
        with self._database.session() as session:
            row = session.execute(
                self._lease_cas(lease, now)
                .values(lease_until=now + timedelta(seconds=self._lease_seconds))
                .returning(Job.id)
            ).first()
            return row is not None

    def _lease_cas(self, lease: JobLease, now: datetime) -> Any:
        return (
            update(Job)
            .where(
                Job.id == lease.job_id,
                Job.run_id == lease.run_id,
                Job.run_id.in_(select(Run.id).where(Run.project_id == lease.project_id)),
                Job.lease_until > now,
                Job.status == "running",
                Job.lease_owner == lease.worker_id,
                Job.fencing_token == lease.fencing_token,
            )
            .execution_options(synchronize_session=False)
        )

    # --- terminal transitions ----------------------------------------------
    def complete(
        self,
        lease: JobLease,
        now: datetime,
        *,
        run_status: str = "succeeded",
        output_refs: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
        message: str | None = None,
    ) -> bool:
        now = as_utc(now)
        if run_status not in {"succeeded", "partial"}:
            raise ValueError(f"complete() does not accept run_status={run_status!r}")
        job_status = "succeeded"

        with self._database.session() as session:
            row = session.execute(
                self._lease_cas(lease, now)
                .values(status=job_status, lease_owner=None, lease_until=None)
                .returning(Job.id)
            ).first()
            if row is None:
                return False

            run = session.get(Run, lease.run_id)
            if run is None:  # pragma: no cover
                return False
            if run.cancel_requested:
                session.execute(update(Job).where(Job.id == lease.job_id).values(status="cancelled"))
                run.status = "cancelled"
                run.updated_at = now
                _cancel_reading_step(session, run, now)
                self._append_event(session, lease.run_id, "run.cancelled",
                                   {"reason": "cancel requested by user", "attempt": lease.attempt})
                return True
            run.status = run_status
            run.updated_at = now
            if output_refs is not None:
                run.output_refs_json = json.dumps(output_refs, ensure_ascii=False, sort_keys=True)
            if usage is not None:
                run.usage_json = json.dumps(usage, ensure_ascii=False, sort_keys=True)
            event_type = "run.finished"
            self._append_event(
                session,
                lease.run_id,
                event_type,
                {
                    "status": run_status,
                    "attempt": lease.attempt,
                    "message": message,
                },
            )
            return True

    def fail(
        self,
        lease: JobLease,
        now: datetime,
        *,
        code: str,
        message: str,
        retryable: bool = False,
    ) -> bool:
        now = as_utc(now)
        remaining = lease.attempt < self._max_attempts
        will_retry = retryable and remaining
        next_attempt_at = (
            now + timedelta(seconds=min(2 ** max(lease.attempt, 0), 300)) if will_retry else None
        )

        with self._database.session() as session:
            row = session.execute(
                self._lease_cas(lease, now).values(
                    status="queued" if will_retry else "failed",
                    lease_owner=None,
                    lease_until=None,
                    next_attempt_at=next_attempt_at,
                    last_error=f"{code}: {message}"[:2000],
                ).returning(Job.id)
            ).first()
            if row is None:
                return False

            run = session.get(Run, lease.run_id)
            if run is None:  # pragma: no cover
                return False
            run.updated_at = now
            if will_retry:
                run.status = "queued"
                self._append_event(
                    session,
                    lease.run_id,
                    "run.queued",
                    {
                        "reason": "retry",
                        "attempt": lease.attempt,
                        "code": code,
                        "retry_in_seconds": min(2 ** max(lease.attempt, 0), 300),
                    },
                )
            else:
                run.status = "failed"
                run.error_code = code
                run.error_message = message
                self._append_event(
                    session,
                    lease.run_id,
                    "run.failed",
                    {"code": code, "message": message, "attempt": lease.attempt},
                )
            return True

    def cancel(self, lease: JobLease, now: datetime, *, reason: str | None = None) -> bool:
        now = as_utc(now)
        with self._database.session() as session:
            row = session.execute(
                self._lease_cas(lease, now)
                .values(status="cancelled", lease_owner=None, lease_until=None)
                .returning(Job.id)
            ).first()
            if row is None:
                return False

            run = session.get(Run, lease.run_id)
            if run is None:  # pragma: no cover
                return False
            run.status = "cancelled"
            run.cancel_requested = True
            run.updated_at = now
            _cancel_reading_step(session, run, now)
            self._append_event(
                session,
                lease.run_id,
                "run.cancelled",
                {"reason": reason, "attempt": lease.attempt},
            )
            return True

    # --- cancellation requests --------------------------------------------
    def release(
        self,
        lease: JobLease,
        now: datetime,
        *,
        run_status: str = "waiting_input",
        reason: str | None = None,
    ) -> bool:
        """Give the job back without finishing it (used by waiting_input).

        The run keeps its status, the lease is dropped, and a later resume puts the
        job back in the queue. The worker is then free to take other work.
        """
        now = as_utc(now)
        with self._database.session() as session:
            row = session.execute(
                self._lease_cas(lease, now)
                .values(
                    status="waiting_input" if run_status == "waiting_input" else "queued",
                    lease_owner=None,
                    lease_until=None,
                    next_attempt_at=None,
                )
                .returning(Job.id)
            ).first()
            if row is None:
                return False
            run = session.get(Run, lease.run_id)
            if run is not None:
                run.updated_at = now
                if run.cancel_requested:
                    # A request can arrive while the handler is returning its wait.
                    # We still own the fenced release, and no work remains active.
                    session.execute(
                        update(Job).where(Job.id == lease.job_id).values(status="cancelled")
                    )
                    run.status = "cancelled"
                    self._append_event(
                        session,
                        lease.run_id,
                        "run.cancelled",
                        {"reason": "cancel requested by user", "attempt": lease.attempt},
                    )
                    return True
                run.status = run_status
            self._append_event(
                session,
                lease.run_id,
                "run.waiting_input",
                {"reason": reason, "attempt": lease.attempt},
            )
            return True

    def request_cancel(self, run_id: str, *, reason: str | None = None) -> tuple[str, bool]:
        """Request cancellation; finish an idle wait without dispatching a worker."""
        with self._database.session() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            run = RunRepository(session).get(run_id)
            if run is None:
                raise NotFoundError("run not found", details={"run_id": run_id})
            if run.status in RUN_TERMINAL_STATUSES:
                return run.status, False
            changed = not run.cancel_requested
            if changed:
                run.cancel_requested = True
                self._append_event(
                    session, run_id, "run.cancel_requested", {"reason": reason}
                )
            if run.status == "waiting_input":
                parked = session.execute(
                    update(Job)
                    .where(
                        Job.run_id == run_id,
                        or_(
                            and_(Job.status.in_(("waiting_input", "queued")),
                                 Job.lease_owner.is_(None), Job.lease_until.is_(None)),
                            Job.status == "running",
                        ),
                    )
                    .values(status="cancelled", next_attempt_at=None,
                            lease_owner=None, lease_until=None, fencing_token=Job.fencing_token + 1)
                    .returning(Job.attempt)
                ).first()
                if parked is not None:
                    run.status = "cancelled"
                    self._append_event(
                        session, run_id, "run.cancelled",
                        {"reason": reason, "attempt": parked.attempt},
                    )
                    changed = True
            return run.status, changed

    def is_cancel_requested(self, run_id: str) -> bool:
        with self._database.session() as session:
            run = session.get(Run, run_id)
            return bool(run and run.cancel_requested)

    def require_run(self, run_id: str) -> Run:
        with self._database.session() as session:
            run = RunRepository(session).get(run_id)
            if run is None:
                raise NotFoundError("run not found", details={"run_id": run_id})
            return run

    def assert_not_terminal(self, run_id: str) -> None:
        status = self.require_run(run_id).status
        if status in RUN_TERMINAL_STATUSES:
            raise ConflictError(
                "run already finished",
                details={"run_id": run_id, "status": status},
            )

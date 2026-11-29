"""Persistent execution preflights; these are not atomic business-write fences.

The immutable claimed identity is also available to publication transactions.
Never keep a session/transaction open while a provider or skill executes.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from paper_assistant.core.time import Clock, as_utc
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Job, Run
from paper_assistant.jobs.lease import JobLease


class ExecutionStopped(RuntimeError):
    """Control flow which must escape ordinary failure/retry handlers."""


class LeaseLostError(ExecutionStopped):
    """The durable job no longer belongs to this live lease."""


class CancelledError(ExecutionStopped):
    """Cancellation was observed at an execution boundary."""


@dataclass(frozen=True, slots=True)
class ExecutionGuard:
    database: Database
    lease: JobLease
    clock: Clock

    def check_in_session(self, session: Session, *, check_cancel: bool = True) -> None:
        """Validate current DB facts, avoiding ORM identity-map snapshots.

        For atomic publication the caller must first acquire a write transaction
        and perform its business write in that same transaction. Calling this
        method or ``check`` alone cannot close a later check/write race.
        """
        lease = self.lease
        row = session.execute(select(
            Job.status, Job.lease_owner, Job.fencing_token, Job.lease_until,
            Run.cancel_requested,
        ).join(Run, Run.id == Job.run_id).where(
            Job.id == lease.job_id, Job.run_id == lease.run_id,
            Run.project_id == lease.project_id,
        )).one_or_none()
        if (row is None or row.status != "running" or row.lease_owner != lease.worker_id
                or row.fencing_token != lease.fencing_token or row.lease_until is None
                or as_utc(row.lease_until) <= as_utc(self.clock.now())):
            raise LeaseLostError(f"lease for run {lease.run_id} was lost or expired")
        if check_cancel and row.cancel_requested:
            raise CancelledError(f"run {lease.run_id} was cancelled")

    def check(self) -> None:
        with self.database.session() as session:
            self.check_in_session(session)

    def check_lease(self) -> None:
        with self.database.session() as session:
            self.check_in_session(session, check_cancel=False)


_guard: ContextVar[ExecutionGuard | None] = ContextVar("execution_guard", default=None)


def current_execution_guard() -> ExecutionGuard | None:
    return _guard.get()


def check_execution() -> None:
    guard = current_execution_guard()
    if guard is not None:
        guard.check()


@contextmanager
def execution_guard_scope(guard: ExecutionGuard) -> Iterator[None]:
    token = _guard.set(guard)
    try:
        guard.check()
        yield
    finally:
        _guard.reset(token)

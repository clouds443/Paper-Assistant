"""Durable worker: claim a job, execute a registered handler, commit the outcome.

The worker never performs database work inside a model call and never holds a
lease without heartbeating. A crashed worker simply stops renewing its lease, so
another worker can take over after ``WORKER_LEASE_SECONDS``.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from paper_assistant import __version__
from paper_assistant.core.config import Settings
from paper_assistant.core.logging import get_logger
from paper_assistant.core.time import Clock, SystemClock
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Run
from paper_assistant.jobs.events import EventRepository
from paper_assistant.jobs.execution_guard import CancelledError, ExecutionGuard, LeaseLostError
from paper_assistant.jobs.heartbeat import WorkerHeartbeatRepository
from paper_assistant.jobs.lease import JobLease
from paper_assistant.jobs.queue import Queue

logger = get_logger(__name__)


class WaitingForInput(RuntimeError):
    """Raised when a handler needs a user answer; the lease is released."""


@dataclass
class JobOutcome:
    status: str = "succeeded"
    output_refs: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    code: str | None = None
    message: str | None = None


@dataclass
class JobContext:
    """Everything a handler may touch; no filesystem or shell escapes."""

    run_id: str
    project_id: str
    operation: str
    attempt: int
    worker_id: str
    payload: dict[str, Any]
    events: EventRepository
    is_cancel_requested: Callable[[], bool]
    is_lease_lost: Callable[[], bool]
    execution_guard: ExecutionGuard | None = None

    def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append(self.run_id, event_type, payload)

    def ensure_lease(self) -> None:
        if self.execution_guard is not None:
            self.execution_guard.check_lease()
        if self.is_lease_lost():
            raise LeaseLostError(f"lease for job of run {self.run_id} was lost")

    def ensure_not_cancelled(self) -> None:
        if self.execution_guard is not None:
            self.execution_guard.check()
        if self.is_cancel_requested():
            raise CancelledError(f"run {self.run_id} was cancelled")


class JobHandler(Protocol):
    def __call__(self, ctx: JobContext) -> JobOutcome: ...


class LeaseKeeper:
    """Renews the lease in a background thread so long jobs stay owned."""

    def __init__(self, queue: Queue, lease: JobLease, clock: Clock, interval_seconds: float) -> None:
        self._queue = queue
        self._lease = lease
        self._clock = clock
        self._interval = max(interval_seconds, 0.05)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.lost = False

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="lease-keeper", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                alive = self._queue.heartbeat(self._lease, self._clock.now())
            except Exception:
                alive = False
            if not alive:
                self.lost = True
                logger.warning(
                    "lease_lost",
                    extra={"run_id": self._lease.run_id, "event_type": "worker.lease_lost"},
                )
                return

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


class Worker:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        handlers: dict[str, JobHandler] | None = None,
        clock: Clock | None = None,
        worker_id: str | None = None,
        version: str = __version__,
    ) -> None:
        self._database = database
        self._settings = settings
        self._clock = clock or SystemClock()
        self._queue = Queue(
            database,
            lease_seconds=settings.worker_lease_seconds,
            events=EventRepository(database),
        )
        self._heartbeats = WorkerHeartbeatRepository(database)
        self._handlers: dict[str, JobHandler] = dict(handlers or {})
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self._version = version
        self._stop = threading.Event()

    # --- registration -------------------------------------------------------
    def register(self, operation: str, handler: JobHandler) -> None:
        self._handlers[operation] = handler

    @property
    def queue(self) -> Queue:
        return self._queue

    # --- lifecycle ----------------------------------------------------------
    def touch(self, status: str = "idle", current_job_id: str | None = None) -> None:
        self._heartbeats.touch(
            self.worker_id,
            now=self._clock.now(),
            status=status,
            current_job_id=current_job_id,
            version=self._version,
        )

    def stop(self) -> None:
        """Ask the loop to exit after the current job; no new jobs are claimed."""
        self._stop.set()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def run_forever(self, *, poll_interval: float = 0.5) -> None:
        logger.info(
            "worker_started",
            extra={"event_type": "worker.started", "job_id": None, "worker_id": self.worker_id},
        )
        self.touch(status="idle")
        try:
            while not self._stop.is_set():
                executed = self.run_once()
                if not executed:
                    self.touch(status="idle")
                    self._stop.wait(poll_interval)
        finally:
            self.touch(status="stopped")
            logger.info("worker_stopped", extra={"event_type": "worker.stopped"})

    def run_once(self) -> bool:
        """Claim and execute at most one job. Returns False when the queue is empty."""
        lease = self._queue.claim(self.worker_id, self._clock.now())
        if lease is None:
            return False
        self._execute(lease)
        return True

    # --- execution ----------------------------------------------------------
    def _load_run(self, run_id: str) -> Run:
        run = self._queue.require_run(run_id)
        return run

    def _execute(self, lease: JobLease) -> None:
        run = self._load_run(lease.run_id)
        payload = _load_payload(run)
        handler = self._handlers.get(run.operation)
        keeper = LeaseKeeper(
            self._queue,
            lease,
            self._clock,
            self._settings.worker_heartbeat_seconds,
        )
        keeper.start()
        self.touch(status="busy", current_job_id=lease.job_id)
        ctx = JobContext(
            run_id=lease.run_id,
            project_id=lease.project_id,
            operation=run.operation,
            attempt=lease.attempt,
            worker_id=self.worker_id,
            payload=payload,
            events=self._queue.events,
            is_cancel_requested=lambda: self._queue.is_cancel_requested(lease.run_id),
            is_lease_lost=lambda: keeper.lost,
            execution_guard=ExecutionGuard(self._database, lease, self._clock),
        )

        try:
            if handler is None:
                outcome = JobOutcome(
                    status="failed",
                    code="CAPABILITY_UNAVAILABLE",
                    message=f"no handler registered for operation {run.operation!r}",
                )
            else:
                outcome = handler(ctx)
        except CancelledError:
            keeper.stop()
            self._queue.cancel(lease, self._clock.now(), reason="cancel requested by user")
            self.touch(status="idle")
            return
        except LeaseLostError:
            keeper.stop()
            logger.warning(
                "abandoning_job_after_lease_loss",
                extra={"run_id": lease.run_id, "job_id": lease.job_id},
            )
            self.touch(status="idle")
            return
        except WaitingForInput as wait:
            keeper.stop()
            # Release the lease instead of blocking a worker on a human answer.
            self._queue.release(lease, self._clock.now(), reason=str(wait)[:500])
            self.touch(status="idle")
            return
        except Exception as exc:
            keeper.stop()
            self._queue.fail(
                lease,
                self._clock.now(),
                code=_error_code(exc),
                message=str(exc)[:1000],
                retryable=isinstance(exc, TimeoutError | ConnectionError),
            )
            self.touch(status="idle")
            return
        finally:
            keeper.stop()

        if keeper.lost:
            # Another worker owns the job now: never overwrite its result.
            self.touch(status="idle")
            return

        if outcome.status == "failed":
            self._queue.fail(
                lease,
                self._clock.now(),
                code=outcome.code or "RUN_FAILED",
                message=outcome.message or "job failed",
                retryable=False,
            )
        else:
            self._queue.complete(
                lease,
                self._clock.now(),
                run_status=outcome.status,
                output_refs=outcome.output_refs,
                usage=outcome.usage,
                message=outcome.message,
            )
        self.touch(status="idle")


def _load_payload(run: Run) -> dict[str, Any]:
    if not run.input_snapshot_json:
        return {}
    try:
        parsed = json.loads(run.input_snapshot_json)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _error_code(exc: Exception) -> str:
    from paper_assistant.core.errors import AppError

    if isinstance(exc, AppError):
        return exc.code.value
    if isinstance(exc, TimeoutError):
        return "TIMEOUT"
    if isinstance(exc, ConnectionError):
        return "NETWORK_ERROR"
    return "INTERNAL_ERROR"


def sleep_forever_until_stopped(worker: Worker) -> None:  # pragma: no cover - CLI helper
    try:
        while not worker.stopping:
            time.sleep(0.5)
    except KeyboardInterrupt:
        worker.stop()

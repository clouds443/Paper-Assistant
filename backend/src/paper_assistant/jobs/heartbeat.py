"""Worker liveness records used by the readiness probe."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from paper_assistant.core.time import as_utc
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import WorkerHeartbeat

STALE_AFTER_SECONDS = 90


class WorkerHeartbeatRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def touch(
        self,
        worker_id: str,
        *,
        now: datetime,
        status: str = "idle",
        current_job_id: str | None = None,
        version: str | None = None,
    ) -> None:
        now = as_utc(now)
        with self._database.session() as session:
            row = session.get(WorkerHeartbeat, worker_id)
            if row is None:
                session.add(
                    WorkerHeartbeat(
                        worker_id=worker_id,
                        status=status,
                        current_job_id=current_job_id,
                        version=version,
                        last_seen_at=now,
                    )
                )
            else:
                row.status = status
                row.current_job_id = current_job_id
                row.version = version
                row.last_seen_at = now

    def latest(self) -> WorkerHeartbeat | None:
        with self._database.session() as session:
            return session.execute(
                select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_seen_at.desc()).limit(1)
            ).scalar_one_or_none()


def worker_readiness(
    database: Database,
    *,
    now: datetime,
    stale_after_seconds: int = STALE_AFTER_SECONDS,
) -> tuple[str, str]:
    """Return ``(status, detail)`` for the readiness payload."""
    heartbeat = WorkerHeartbeatRepository(database).latest()
    if heartbeat is None:
        return "not_started", "no worker heartbeat registered"
    age = (as_utc(now) - as_utc(heartbeat.last_seen_at)).total_seconds()
    if age > stale_after_seconds:
        return (
            "unavailable",
            f"last heartbeat {int(age)}s ago (worker may be stopped or crashed)",
        )
    return "ok", f"worker {heartbeat.worker_id} {heartbeat.status} ({int(age)}s ago)"


def stale_threshold(heartbeat_seconds: int) -> timedelta:
    return timedelta(seconds=max(heartbeat_seconds * 3, 30))

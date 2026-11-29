"""Lease value object returned by :class:`~paper_assistant.jobs.queue.Queue`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class JobLease:
    """Proof that one worker owns a job for a bounded period.

    ``fencing_token`` increases on every claim: a worker whose token is no longer
    current cannot heartbeat, complete or fail the job.
    """

    job_id: str
    run_id: str
    project_id: str
    worker_id: str
    fencing_token: int
    attempt: int
    expires_at: datetime

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at

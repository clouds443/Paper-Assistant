"""Run and job persistence helpers used by the queue and services."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from paper_assistant.infra.models import Job, Run


class RunRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(
        self,
        *,
        project_id: str,
        task_type: str,
        operation: str,
        idempotency_key: str | None,
        request_hash: str | None,
        input_snapshot: dict[str, Any],
        budget: dict[str, Any] | None = None,
        conversation_id: str | None = None,
        parent_run_id: str | None = None,
    ) -> Run:
        run = Run(
            project_id=project_id,
            conversation_id=conversation_id,
            parent_run_id=parent_run_id,
            task_type=task_type,
            operation=operation,
            status="queued",
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            input_snapshot_json=json.dumps(input_snapshot, ensure_ascii=False, sort_keys=True),
            budget_json=json.dumps(budget or {}, ensure_ascii=False, sort_keys=True),
            cancel_requested=False,
        )
        self._session.add(run)
        self._session.flush()
        return run

    def get(self, run_id: str) -> Run | None:
        return self._session.get(Run, run_id)

    def get_by_idempotency(
        self, *, project_id: str, operation: str, idempotency_key: str
    ) -> Run | None:
        return self._session.execute(
            select(Run).where(
                Run.project_id == project_id,
                Run.operation == operation,
                Run.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()

    def list_for_project(self, project_id: str, limit: int = 50, operation: str | None = None) -> list[Run]:
        statement = select(Run).where(Run.project_id == project_id)
        if operation is not None:
            statement = statement.where(Run.operation == operation)
        return list(
            self._session.execute(
                statement
                .order_by(Run.created_at.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )


class JobRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, *, run_id: str) -> Job:
        job = Job(run_id=run_id, status="queued", fencing_token=0, attempt=0)
        self._session.add(job)
        self._session.flush()
        return job

    def get(self, job_id: str) -> Job | None:
        return self._session.get(Job, job_id)

    def get_by_run(self, run_id: str) -> Job | None:
        return self._session.execute(
            select(Job).where(Job.run_id == run_id)
        ).scalar_one_or_none()

"""Tool-invocation log: replay-safe step execution.

A step that already succeeded for the same (run, step, args hash, tool version)
is not executed again; its stored result reference is reused. This is what makes
"business output committed but checkpoint not advanced" recoverable (design 12.3).
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from paper_assistant.infra.database import Database
from paper_assistant.infra.models import RunStep, ToolInvocation
from paper_assistant.jobs.publication import check_target, publication


def invocation_key(
    *, run_id: str, step_id: str, tool_id: str, tool_version: str, args_hash: str
) -> str:
    return f"{run_id}:{step_id}:{tool_id}:{tool_version}:{args_hash}"


class ToolInvocationStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def find(self, key: str) -> dict[str, Any] | None:
        with self._database.session() as session:
            row = session.execute(
                select(ToolInvocation).where(ToolInvocation.idempotency_key == key)
            ).scalar_one_or_none()
            if row is None:
                return None
            return {
                "status": row.status,
                "result_ref": row.result_ref,
                "error_code": row.error_code,
            }

    def begin(
        self,
        key: str,
        *,
        run_id: str,
        step_id: str,
        tool_id: str,
        tool_version: str,
        args_hash: str,
    ) -> None:
        with publication(self._database, run_id=run_id) as session:
            existing = session.execute(
                select(ToolInvocation).where(ToolInvocation.idempotency_key == key)
            ).scalar_one_or_none()
            if existing is not None:
                check_target(run_id=existing.run_id)
                existing.status = "started"
                return
            session.add(
                ToolInvocation(
                    run_id=run_id,
                    step_id=step_id,
                    tool_id=tool_id,
                    tool_version=tool_version,
                    args_hash=args_hash,
                    idempotency_key=key,
                    status="started",
                )
            )

    def succeed(self, key: str, *, result_ref: str) -> None:
        with publication(self._database) as session:
            row = session.execute(
                select(ToolInvocation).where(ToolInvocation.idempotency_key == key)
            ).scalar_one_or_none()
            if row is None:
                return
            check_target(run_id=row.run_id)
            result = session.get(RunStep, result_ref)
            if result is not None:
                check_target(run_id=result.run_id, project_id=result.project_id)
            row.status = "succeeded"
            row.result_ref = result_ref
            row.error_code = None

    def fail(self, key: str, *, error_code: str, result_ref: str | None = None) -> None:
        with publication(self._database) as session:
            row = session.execute(
                select(ToolInvocation).where(ToolInvocation.idempotency_key == key)
            ).scalar_one_or_none()
            if row is None:
                return
            check_target(run_id=row.run_id)
            result = session.get(RunStep, result_ref) if result_ref is not None else None
            if result is not None:
                check_target(run_id=result.run_id, project_id=result.project_id)
            row.status = "failed"
            row.error_code = error_code
            row.result_ref = result_ref


def dump_result(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)

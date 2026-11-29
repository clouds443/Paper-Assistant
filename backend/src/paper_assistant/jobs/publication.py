"""Short, opt-in SQLite business publication transactions.

The write lock precedes every ownership read. Billing intentionally does not use
this module. Files are staged before entering; no provider runs inside a scope.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import text
from sqlalchemy.orm import Session

from paper_assistant.infra.database import Database
from paper_assistant.jobs.execution_guard import (
    ExecutionGuard,
    LeaseLostError,
    current_execution_guard,
)

_active: ContextVar[tuple[Database, Session] | None] = ContextVar("publication", default=None)


def check_target(*, run_id: str | None = None, project_id: str | None = None,
                 guard: ExecutionGuard | None = None) -> None:
    guard = guard or current_execution_guard()
    if guard is not None and (
        (run_id is not None and run_id != guard.lease.run_id)
        or (project_id is not None and project_id != guard.lease.project_id)
    ):
        raise LeaseLostError("publication target does not belong to the claimed run/project")


def fence_session(session: Session, *, run_id: str | None = None,
                  project_id: str | None = None, check_cancel: bool = True,
                  guard: ExecutionGuard | None = None) -> None:
    guard = guard or current_execution_guard()
    check_target(run_id=run_id, project_id=project_id, guard=guard)
    if guard is not None and session.connection().engine is not guard.database.engine:
        raise LeaseLostError("publication database does not belong to the execution guard")
    # SQLAlchemy autobegin is logical; sqlite SELECT alone has no write lock.
    connection = session.connection().connection.driver_connection
    if not isinstance(connection, sqlite3.Connection):
        raise TypeError("publication requires a SQLite connection")
    if not connection.in_transaction:
        session.execute(text("BEGIN IMMEDIATE"))
    if guard is not None:
        guard.check_in_session(session, check_cancel=check_cancel)


@contextmanager
def publication(database: Database, *, run_id: str | None = None,
                project_id: str | None = None, check_cancel: bool = True,
                guard: ExecutionGuard | None = None,
                serialize_unguarded: bool = True) -> Iterator[Session]:
    guard = guard or current_execution_guard()
    active = _active.get()
    if active is not None:
        owner, session = active
        if owner.engine is not database.engine:
            raise LeaseLostError("nested publication uses a different database")
        if guard is not None or serialize_unguarded:
            fence_session(session, run_id=run_id, project_id=project_id,
                          check_cancel=check_cancel, guard=guard)
        yield session
        return
    with database.session() as session:
        if guard is not None or serialize_unguarded:
            fence_session(session, run_id=run_id, project_id=project_id,
                          check_cancel=check_cancel, guard=guard)
        token = _active.set((database, session))
        try:
            yield session
            if guard is not None:
                guard.check_in_session(session, check_cancel=check_cancel)
        finally:
            _active.reset(token)

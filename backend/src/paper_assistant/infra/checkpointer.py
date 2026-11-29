"""SQLite checkpointer for LangGraph runs.

One database file (``data/checkpoints.db``) next to the fact store. The
checkpointer only stores graph state (ids and refs), never document text.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver

from paper_assistant.core.logging import get_logger
from paper_assistant.jobs.execution_guard import (
    ExecutionGuard,
    LeaseLostError,
    current_execution_guard,
)
from paper_assistant.jobs.publication import check_target, publication

logger = get_logger(__name__)


@contextmanager
def sqlite_checkpointer(path: Path) -> Iterator[object]:
    """Yield a ``SqliteSaver`` bound to ``path`` and close it afterwards."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    path.parent.mkdir(parents=True, exist_ok=True)
    with SqliteSaver.from_conn_string(str(path)) as saver:
        logger.info("checkpointer_opened", extra={"event_type": "checkpoint.open"})
        guard = current_execution_guard()
        if guard is not None:
            saver = FencedSqliteSaver(saver.conn, guard)
        yield saver


def memory_checkpointer() -> object:
    """In-process checkpointer used by unit/integration tests."""
    from langgraph.checkpoint.memory import MemorySaver

    return MemorySaver()


class FencedSqliteSaver(SqliteSaver):
    """Capture the claim, including for callbacks on context-free background threads.

    Always acquire fact-store write ownership before checkpoint IO. Checkpoints
    commit first; a crash may leave a newer checkpoint than Run metadata. Recovery
    validates that checkpoint instead of pretending the two databases commit atomically.
    """
    def __init__(self, connection: Any, guard: ExecutionGuard) -> None:
        super().__init__(connection)
        self.guard = guard

    def _target(self, config: Any) -> None:
        values = config.get("configurable", {})
        check_target(run_id=str(values.get("thread_id", "")), guard=self.guard)
        if values.get("checkpoint_ns", "") != "":
            raise LeaseLostError("checkpoint namespace is outside the claimed root graph")

    def put(self, config: Any, checkpoint: Any, metadata: Any, new_versions: Any) -> Any:
        self._target(config)
        values = checkpoint.get("channel_values", {})
        check_target(run_id=values.get("run_id"), project_id=values.get("project_id"),
                     guard=self.guard)
        with publication(self.guard.database, run_id=self.guard.lease.run_id, guard=self.guard):
            return super().put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config: Any, writes: Any, task_id: str, task_path: str = "") -> None:
        self._target(config)
        with publication(self.guard.database, run_id=self.guard.lease.run_id, guard=self.guard):
            super().put_writes(config, writes, task_id, task_path)

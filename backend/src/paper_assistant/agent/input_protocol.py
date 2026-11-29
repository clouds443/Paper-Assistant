"""Durable question continuations stored beside the existing run snapshot.

All mutations use a short SQLite write transaction. No graph/provider runs inside
one. Receipts live for the run lifetime, so response loss never requeues a task.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import uuid4

from paper_assistant.core.errors import ConflictError
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Run
from paper_assistant.jobs.publication import publication


def snapshot_of(run: Run) -> dict[str, Any]:
    try:
        value = json.loads(run.input_snapshot_json or "{}")
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def protocol_of(snapshot: dict[str, Any]) -> dict[str, Any]:
    value = snapshot.get("_input_protocol")
    return value if isinstance(value, dict) and value.get("version") == 1 else {}


def active_question(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    protocol = protocol_of(snapshot)
    return next((q for q in protocol.get("questions", [])
                 if q.get("interrupt_id") == protocol.get("active_id")), None)


def save_snapshot(run: Run, snapshot: dict[str, Any]) -> None:
    run.input_snapshot_json = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)


def read_checkpoint(path: Path, run_id: str, checkpoint_id: str | None = None) -> Any:
    """Read existing checkpoint bytes only; never create a DB or invoke a graph."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            saver = SqliteSaver(connection)
            saver.is_setup = True
            config = {"thread_id": run_id}
            if checkpoint_id is not None:
                config["checkpoint_id"] = checkpoint_id
            return saver.get_tuple({"configurable": config})
    except Exception:
        return None


def recovery_reason(snapshot: dict[str, Any], path: Path, run_id: str) -> str | None:
    question = active_question(snapshot)
    if question is None:
        return "pending_input_unavailable"
    environment = snapshot.get("environment")
    if not isinstance(environment, dict) or not all(
        environment.get(k) for k in ("graph_version", "registry_fingerprint", "model_id")
    ):
        return "environment_missing"
    checkpoint = read_checkpoint(path, run_id)
    if (checkpoint is None or not question.get("checkpoint_id")
            or checkpoint.config["configurable"]["checkpoint_id"] != question["checkpoint_id"]):
        return "checkpoint_unavailable"
    return None


class InputProtocol:
    def __init__(self, database: Database) -> None:
        self._database = database

    def questions(self, run_id: str, step_id: str, attempt: int) -> list[dict[str, Any]]:
        with self._database.session() as session:
            run = session.get(Run, run_id)
            assert run is not None
            return [q for q in protocol_of(snapshot_of(run)).get("questions", [])
                    if q["step_id"] == step_id and q["attempt"] == attempt]

    def ask(self, run_id: str, *, step_id: str, attempt: int, question: str,
            input_schema: dict[str, Any]) -> dict[str, Any]:
        with publication(self._database, run_id=run_id) as session:
            run = session.get(Run, run_id)
            assert run is not None
            snapshot = snapshot_of(run)
            protocol = protocol_of(snapshot) or {"version": 1, "questions": []}
            item = {"interrupt_id": uuid4().hex, "step_id": step_id, "attempt": attempt,
                    "question": question, "input_schema": input_schema, "checkpoint_id": None}
            protocol["questions"].append(item)
            protocol["active_id"] = item["interrupt_id"]
            snapshot["_input_protocol"] = protocol
            save_snapshot(run, snapshot)
            return item

    def pending_answer(self, run_id: str) -> dict[str, Any] | None:
        with self._database.session() as session:
            run = session.get(Run, run_id)
            assert run is not None
            question = active_question(snapshot_of(run))
            if question is None:
                return None
            receipt = question.get("receipt")
            if receipt is None:
                raise ConflictError("pending input has no accepted answer",
                                    details={"reason": "answer_not_accepted"})
            return dict(receipt["answer"])

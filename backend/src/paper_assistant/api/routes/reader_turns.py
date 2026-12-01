"""Read version-bound conversations from immutable reader task receipts."""

import json
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import Row, case, func, select

from paper_assistant.api.deps import get_database
from paper_assistant.core.errors import NotFoundError
from paper_assistant.core.time import as_utc
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import DocumentVersion, Paper, Run
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.runs import RunStatus

router = APIRouter(tags=["runs"])
_SCOPE = "/projects/{project_id}/papers/{paper_id}/versions/{version_id}"


class RecalledTurn(Contract):
    run_id: str
    question: str
    evidence_ids: list[str]


class ReaderTurnView(Contract):
    project_id: str
    paper_id: str
    document_version_id: str
    run_id: str
    mode: Literal["research", "quick"]
    question: str
    page_index: int
    status: RunStatus
    error_code: str | None
    recall: list[RecalledTurn] = Field(default_factory=list)
    clarification: str | None = None


class ConversationBranch(Contract):
    run_id: str
    question: str
    updated_at: datetime


class ConversationSummary(Contract):
    conversation_id: str
    first_question: str
    latest_question: str
    updated_at: datetime
    latest_run_id: str
    branches: list[ConversationBranch]


class Conversations(Contract):
    items: list[ConversationSummary]


class ConversationHistory(Contract):
    conversation_id: str
    turns: list[ReaderTurnView]


def _not_found() -> NotFoundError:
    return NotFoundError("阅读问答与当前项目、论文或版本不匹配。原版本也可能已不可用。")


def _saved(
    db: Database,
    project_id: str,
    paper_id: str,
    version_id: str,
    conversation_id: str | None = None,
    run_id: str | None = None,
) -> Sequence[Row[Any]]:
    # Project only the bounded fields needed here. A run snapshot also contains
    # the selected passages, its research plan and the preceding turns' receipts.
    data = case(
        (func.json_valid(Run.input_snapshot_json) == 1, Run.input_snapshot_json), else_="{}"
    )
    source = "$._research_context."
    turn = source + "reader_turn."

    def value(path: str) -> Any:
        return func.json_extract(data, path)

    with db.session() as session:
        version = session.scalar(
            select(DocumentVersion)
            .join(Paper)
            .where(
                DocumentVersion.id == version_id,
                Paper.id == paper_id,
                Paper.project_id == project_id,
                Paper.deleted_at.is_(None),
                DocumentVersion.status.not_in(["deleted", "failed"]),
            )
        )
        if version is None:
            raise _not_found()
        stmt = select(
            Run.id.label("run_id"),
            Run.conversation_id,
            Run.parent_run_id,
            Run.status,
            Run.error_code,
            Run.created_at,
            Run.updated_at,
            value(turn + "question").label("question"),
            value(turn + "mode").label("mode"),
            value(source + "page_index").label("page_index"),
            value(turn + "recall").label("recall"),
            value(turn + "clarification").label("clarification"),
        ).where(
            Run.project_id == project_id,
            Run.operation == "agent.run",
            Run.task_type == "research.question",
            Run.conversation_id == value(turn + "conversation_id"),
            Run.parent_run_id.is_not_distinct_from(value(turn + "previous_run_id")),
            value(source + "paper_id") == paper_id,
            value(source + "document_version_id") == version_id,
            value(turn + "mode").in_(["quick", "research"]),
            func.json_type(data, turn + "question") == "text",
            func.trim(value(turn + "question")) != "",
            func.json_type(data, source + "page_index") == "integer",
            value(source + "page_index") >= 0,
        )
        if version.page_count is not None:
            stmt = stmt.where(value(source + "page_index") < version.page_count)
        if run_id is not None:
            stmt = stmt.where(Run.id == run_id)
        if conversation_id is not None:
            stmt = stmt.where(Run.conversation_id == conversation_id)
        return session.execute(stmt.order_by(Run.created_at, Run.id)).all()


def _view(row: Row[Any], project_id: str, paper_id: str, version_id: str) -> ReaderTurnView:
    return ReaderTurnView(
        project_id=project_id,
        paper_id=paper_id,
        document_version_id=version_id,
        run_id=row.run_id,
        question=row.question,
        mode=row.mode,
        page_index=row.page_index,
        status=row.status,
        error_code=row.error_code,
        **({"recall": json.loads(row.recall)} if row.recall else {}),
        **({"clarification": row.clarification} if row.clarification else {}),
    )


@router.get(_SCOPE + "/reader-turns/{run_id}", response_model_exclude_unset=True)
def read_reader_turn(
    project_id: str,
    paper_id: str,
    version_id: str,
    run_id: str,
    db: Database = Depends(get_database),
) -> ReaderTurnView:
    rows = _saved(db, project_id, paper_id, version_id, run_id=run_id)
    if not rows:
        raise _not_found()
    return _view(rows[0], project_id, paper_id, version_id)


def _branches(rows: Sequence[Row[Any]]) -> list[Row[Any]]:
    parents = {row.parent_run_id for row in rows}
    return sorted(
        (row for row in rows if row.run_id not in parents),
        key=lambda row: (row.created_at, row.run_id),
        reverse=True,
    )


@router.get(_SCOPE + "/reader-conversations")
def list_reader_conversations(
    project_id: str, paper_id: str, version_id: str, db: Database = Depends(get_database)
) -> Conversations:
    groups = defaultdict(list)
    for row in _saved(db, project_id, paper_id, version_id):
        groups[row.conversation_id].append(row)
    items = []
    for conversation_id, rows in groups.items():
        branches = _branches(rows)
        first = next((r for r in rows if r.parent_run_id is None), None)
        if not branches or first is None:
            continue
        latest = branches[0]
        items.append(
            ConversationSummary(
                conversation_id=conversation_id,
                first_question=first.question,
                latest_question=latest.question,
                latest_run_id=latest.run_id,
                updated_at=as_utc(max(r.updated_at for r in rows)),
                branches=[
                    ConversationBranch(
                        run_id=r.run_id, question=r.question, updated_at=as_utc(r.updated_at)
                    )
                    for r in branches
                ],
            )
        )
    return Conversations(
        items=sorted(items, key=lambda i: (i.updated_at, i.conversation_id), reverse=True)
    )


@router.get(_SCOPE + "/reader-conversations/{conversation_id}", response_model_exclude_unset=True)
def read_reader_conversation(
    project_id: str,
    paper_id: str,
    version_id: str,
    conversation_id: str,
    run_id: str | None = None,
    db: Database = Depends(get_database),
) -> ConversationHistory:
    rows = _saved(db, project_id, paper_id, version_id, conversation_id=conversation_id)
    branches = _branches(rows)
    if not branches:
        raise _not_found()
    by_id = {row.run_id: row for row in rows}
    head = run_id if run_id is not None else branches[0].run_id
    path = []
    seen = set()
    while head is not None:
        row = by_id.get(head)
        if row is None or head in seen:
            raise _not_found()
        path.append(_view(row, project_id, paper_id, version_id))
        seen.add(head)
        head = row.parent_run_id
    return ConversationHistory(conversation_id=conversation_id, turns=list(reversed(path)))

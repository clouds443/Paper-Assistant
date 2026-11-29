"""Resolve a reader deep link against the accepted input of one existing run."""

from typing import Literal

from fastapi import APIRouter, Depends
from sqlalchemy import select

from paper_assistant.agent.input_protocol import snapshot_of
from paper_assistant.api.deps import get_database
from paper_assistant.core.errors import NotFoundError
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import DocumentVersion, Paper, Run
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.runs import RunStatus

router = APIRouter(tags=["runs"])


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


@router.get("/projects/{project_id}/papers/{paper_id}/versions/{version_id}/reader-turns/{run_id}")
def read_reader_turn(
    project_id: str,
    paper_id: str,
    version_id: str,
    run_id: str,
    db: Database = Depends(get_database),
) -> ReaderTurnView:
    with db.session() as session:
        result = session.execute(
            select(Run, DocumentVersion)
            .join(Paper, Paper.project_id == Run.project_id)
            .join(DocumentVersion, DocumentVersion.paper_id == Paper.id)
            .where(
                Run.id == run_id,
                Run.project_id == project_id,
                Run.operation == "agent.run",
                Run.task_type == "research.question",
                Paper.id == paper_id,
                Paper.deleted_at.is_(None),
                DocumentVersion.id == version_id,
                DocumentVersion.status.not_in(["deleted", "failed"]),
            )
        ).one_or_none()
        if result is None:
            raise NotFoundError("阅读问答与当前项目、论文或版本不匹配。原版本也可能已不可用。")
        run, version = result
        source = snapshot_of(run).get("_research_context")
        turn = source.get("reader_turn") if isinstance(source, dict) else None
        if not isinstance(source, dict) or not isinstance(turn, dict):
            raise NotFoundError("任务缺少创建时保存的阅读问答记录")
        question, page, mode = turn.get("question"), source.get("page_index"), turn.get("mode")
        if (
            source.get("paper_id") != paper_id
            or source.get("document_version_id") != version_id
            or not run.conversation_id
            or turn.get("conversation_id") != run.conversation_id
            or mode not in ("quick", "research")
            or not isinstance(question, str)
            or not question.strip()
            or type(page) is not int
            or page < 0
            or (version.page_count is not None and page >= version.page_count)
        ):
            raise NotFoundError("保存的阅读问答与指定论文、版本或页码不匹配")
        return ReaderTurnView(
            project_id=project_id,
            paper_id=paper_id,
            document_version_id=version_id,
            run_id=run_id,
            question=question,
            mode=mode,
            page_index=page,
            status=run.status,
            error_code=run.error_code,
        )

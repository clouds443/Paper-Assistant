"""Project task-center contracts. Action identity is explicit, including for old attempts."""

from datetime import datetime
from typing import Literal

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.research import ReadingCoverage
from paper_assistant.schemas.runs import RunStatus


class TaskCenterAction(Contract):
    kind: Literal["detail", "reader", "translation", "input", "resources"]
    label: str
    run_id: str
    paper_id: str | None = None
    document_version_id: str | None = None
    pdf_artifact_id: str | None = None


class TaskCenterAttempt(Contract):
    run_id: str
    status: RunStatus
    created_at: datetime
    action: TaskCenterAction


class TaskCenterItem(Contract):
    group_id: str
    run_id: str
    title: str
    paper_title: str | None
    task_type: str
    status: RunStatus
    cancel_requested: bool
    updated_at: datetime
    summary: str
    attempts: list[TaskCenterAttempt]
    action: TaskCenterAction
    reading_coverage: ReadingCoverage | None = None


class TaskCenterResponse(Contract):
    project_id: str
    attention: list[TaskCenterItem]
    active: list[TaskCenterItem]
    history: list[TaskCenterItem]
    next_cursor: str | None

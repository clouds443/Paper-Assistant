"""Project contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from paper_assistant.schemas.common import Contract

ProjectOrder = Literal["created", "recent_activity"]


class CreateProjectRequest(Contract):
    name: str = Field(min_length=1, max_length=200)
    research_topic: str | None = Field(default=None, max_length=2000)


class ProjectSummary(Contract):
    project_id: str
    name: str
    research_topic: str | None = None
    created_at: datetime
    updated_at: datetime
    last_activity_at: datetime = Field(
        description="Latest stored created/updated timestamp across project, papers, document versions, runs and artifacts. Reads do not count."
    )

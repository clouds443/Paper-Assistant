"""Project application service: transaction boundaries and resource ownership."""

from __future__ import annotations

from datetime import datetime

from paper_assistant.core.errors import NotFoundError
from paper_assistant.core.time import as_utc
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Project
from paper_assistant.projects.repository import ProjectRepository
from paper_assistant.schemas.common import Page, clamp_limit
from paper_assistant.schemas.projects import ProjectOrder, ProjectSummary


def to_summary(project: Project, last_activity_at: datetime | None = None) -> ProjectSummary:
    return ProjectSummary(
        project_id=project.id,
        name=project.name,
        research_topic=project.research_topic,
        created_at=as_utc(project.created_at),
        updated_at=as_utc(project.updated_at),
        last_activity_at=as_utc(last_activity_at or max(project.created_at, project.updated_at)),
    )


class ProjectService:
    def __init__(self, database: Database) -> None:
        self._database = database

    def create(self, *, name: str, research_topic: str | None) -> ProjectSummary:
        with self._database.session() as session:
            project = ProjectRepository(session).add(name=name, research_topic=research_topic)
            return to_summary(project)

    def get(self, project_id: str) -> ProjectSummary:
        with self._database.session() as session:
            project = ProjectRepository(session).get(project_id)
            if project is None:
                raise NotFoundError("project not found", details={"project_id": project_id})
            return to_summary(project, ProjectRepository(session).last_activity_at(project_id))

    def require(self, project_id: str) -> ProjectSummary:
        """Alias used by callers that just need the ownership check to fail loudly."""
        return self.get(project_id)

    def list(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        order: ProjectOrder = "created",
    ) -> Page[ProjectSummary]:
        page_size = clamp_limit(limit)
        with self._database.session() as session:
            projects, next_cursor = ProjectRepository(session).list(
                limit=page_size, cursor=cursor, order=order
            )
            return Page[ProjectSummary](
                items=[to_summary(project, activity_at) for project, activity_at in projects],
                next_cursor=next_cursor,
            )

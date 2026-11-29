"""Project endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status

from paper_assistant.api.deps import get_project_service
from paper_assistant.projects.service import ProjectService
from paper_assistant.schemas.common import Page, clamp_limit
from paper_assistant.schemas.projects import CreateProjectRequest, ProjectOrder, ProjectSummary

router = APIRouter(prefix="/projects", tags=["projects"])


@router.post(
    "",
    response_model=ProjectSummary,
    status_code=status.HTTP_201_CREATED,
    summary="Create a project",
)
def create_project(
    payload: CreateProjectRequest,
    response: Response,
    service: ProjectService = Depends(get_project_service),
) -> ProjectSummary:
    project = service.create(name=payload.name, research_topic=payload.research_topic)
    response.headers["Location"] = f"/api/v1/projects/{project.project_id}"
    return project


@router.get("", response_model=Page[ProjectSummary], summary="List projects")
def list_projects(
    limit: int = Query(default=25, ge=1, le=200),
    cursor: str | None = Query(default=None, min_length=1, max_length=200),
    order: ProjectOrder = Query(default="created"),
    service: ProjectService = Depends(get_project_service),
) -> Page[ProjectSummary]:
    return service.list(limit=clamp_limit(limit), cursor=cursor, order=order)


@router.get("/{project_id}", response_model=ProjectSummary, summary="Get one project")
def get_project(
    project_id: str,
    service: ProjectService = Depends(get_project_service),
) -> ProjectSummary:
    return service.get(project_id)

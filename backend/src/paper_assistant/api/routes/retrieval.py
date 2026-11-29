"""Index build and retrieval preview endpoints.

The index build is a durable run (chunking and embedding can take minutes); the
search endpoint is synchronous because it only reads an already published index.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, Response, status
from pydantic import Field

from paper_assistant.api.deps import get_database, get_job_service, get_retrieval_service
from paper_assistant.infra.database import Database
from paper_assistant.jobs.service import JobService
from paper_assistant.retrieval.index_job import INDEX_BUILD_OPERATION, parsed_version_ids
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.retrieval import EvidenceBundle, RetrievalStatus, SearchRequest
from paper_assistant.schemas.runs import RunSummary

router = APIRouter(tags=["retrieval"])


class BuildIndexRequest(Contract):
    version_ids: list[str] = Field(default_factory=list, max_length=500)


@router.post(
    "/projects/{project_id}/index",
    response_model=RunSummary,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue an index build for the project",
)
def build_index(
    project_id: str,
    payload: BuildIndexRequest | None = None,
    response: Response = None,  # type: ignore[assignment]
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    job_service: JobService = Depends(get_job_service),
    database: Database = Depends(get_database),
) -> RunSummary:
    version_ids = payload.version_ids if payload else []
    request_payload = {"version_ids": version_ids or parsed_version_ids(database, project_id)}
    run = job_service.submit(
        project_id=project_id,
        operation=INDEX_BUILD_OPERATION,
        task_type=INDEX_BUILD_OPERATION,
        payload=request_payload,
        idempotency_key=idempotency_key,
    )
    if response is not None:
        response.headers["Location"] = f"/api/v1/runs/{run.run_id}"
    return run


@router.get(
    "/projects/{project_id}/retrieval/status",
    response_model=RetrievalStatus,
    summary="Report the active index of a project",
)
def retrieval_status(
    project_id: str,
    service: RetrievalService = Depends(get_retrieval_service),
) -> RetrievalStatus:
    return RetrievalStatus.model_validate(service.index_status(project_id))


@router.post(
    "/projects/{project_id}/retrieval/search",
    response_model=EvidenceBundle,
    summary="Hybrid retrieval preview (no model call)",
)
def search(
    project_id: str,
    payload: SearchRequest,
    service: RetrievalService = Depends(get_retrieval_service),
) -> EvidenceBundle:
    """Return evidence chunks for the selected papers.

    This is what a skill would receive as context: original text plus exact
    ``EvidenceRef`` objects. No text model is involved, so the output can be used
    to verify retrieval quality on its own.
    """
    return service.search(
        payload.query,
        project_id=project_id,
        paper_ids=payload.paper_ids or None,
        top_k=payload.top_k,
        token_budget=payload.token_budget,
    )


@router.get(
    "/projects/{project_id}/retrieval/search",
    response_model=EvidenceBundle,
    summary="Hybrid retrieval preview via query string",
)
def search_get(
    project_id: str,
    q: str = Query(min_length=1, max_length=2000),
    paper_id: list[str] | None = Query(default=None),
    top_k: int = Query(default=5, ge=1, le=50),
    service: RetrievalService = Depends(get_retrieval_service),
) -> EvidenceBundle:
    return service.search(
        q,
        project_id=project_id,
        paper_ids=[*paper_id] if paper_id else None,
        top_k=top_k,
    )

"""Knowledge-graph and review endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field

from paper_assistant.api.deps import (
    get_artifact_store,
    get_database,
    get_document_service,
    get_llm_provider,
    get_retrieval_service,
)
from paper_assistant.core.errors import NotFoundError
from paper_assistant.documents.service import DocumentService
from paper_assistant.infra.database import Database
from paper_assistant.infra.graph_repository import GraphRepository, ReviewRepository
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.providers.protocols import LLMProvider
from paper_assistant.research.graph import KnowledgeGraphService
from paper_assistant.research.review import ReviewService
from paper_assistant.research.review_selection import select_saved_review
from paper_assistant.research.review_validation import validate_saved_review
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.common import Contract, Page
from paper_assistant.schemas.graph import GraphExtractionDraft, KnowledgeGraph, RunGraphSnapshot
from paper_assistant.schemas.review import ReviewDocument, ReviewHistoryItem, SelectedReview

router = APIRouter(tags=["graph"])


@router.get("/projects/{project_id}/runs/{run_id}/graph", response_model=RunGraphSnapshot)
def read_run_graph(project_id: str, run_id: str, step_id: str, result_ref: str,
                   attempt: int = Query(ge=1), database: Database = Depends(get_database),
                   store: ArtifactStore = Depends(get_artifact_store)) -> RunGraphSnapshot:
    from paper_assistant.research.graph_selection import select_graph
    return select_graph(project_id, run_id, step_id, attempt, result_ref, database, store)


class PaperExtraction(Contract):
    paper_id: str = Field(min_length=1, max_length=64)
    extraction: GraphExtractionDraft


class BuildGraphRequest(Contract):
    papers: list[PaperExtraction] = Field(min_length=1, max_length=50)


class ReviewRequest(Contract):
    topic: str = Field(min_length=1, max_length=500)
    paper_ids: list[str] = Field(default_factory=list, max_length=20)


@router.post(
    "/projects/{project_id}/graph",
    response_model=KnowledgeGraph,
    status_code=status.HTTP_201_CREATED,
    summary="Validate and store a knowledge graph",
)
def build_graph(
    project_id: str,
    payload: BuildGraphRequest,
    database: Database = Depends(get_database),
    documents: DocumentService = Depends(get_document_service),
    retrieval: RetrievalService = Depends(get_retrieval_service),
) -> KnowledgeGraph:
    """Validate edges, resolve endpoints and persist nodes/edges in SQLite."""
    graph = KnowledgeGraphService(documents=documents, retrieval=retrieval, strict=True).build(
        project_id, [(item.paper_id, item.extraction) for item in payload.papers]
    )
    GraphRepository(database).replace(graph)
    return graph


@router.get(
    "/projects/{project_id}/graph",
    response_model=KnowledgeGraph,
    summary="Read the stored knowledge graph",
)
def read_graph(
    project_id: str,
    database: Database = Depends(get_database),
) -> KnowledgeGraph:
    graph = GraphRepository(database).load(project_id)
    if graph is None:
        raise NotFoundError(
            "no knowledge graph has been built for this project yet",
            details={"project_id": project_id},
        )
    return graph


@router.post(
    "/projects/{project_id}/reviews",
    response_model=ReviewDocument,
    status_code=status.HTTP_201_CREATED,
    summary="Build a multi-paper review (cards, matrix, themes, sections)",
)
def build_review(
    project_id: str,
    payload: ReviewRequest,
    database: Database = Depends(get_database),
    retrieval: RetrievalService = Depends(get_retrieval_service),
    provider: LLMProvider = Depends(get_llm_provider),
    documents: DocumentService = Depends(get_document_service),
) -> ReviewDocument:
    service = ReviewService(retrieval, provider, documents=documents)
    reviews = ReviewRepository(database)
    revision = reviews.next_revision(project_id, payload.topic)
    document = service.build(
        payload.topic,
        project_id=project_id,
        paper_ids=payload.paper_ids,
        revision=revision,
    )
    document = reviews.publish(document)
    return document


@router.get(
    "/projects/{project_id}/reviews",
    response_model=ReviewDocument,
    summary="Read the latest stored review",
)
def read_review(
    project_id: str,
    topic: str | None = Query(default=None, max_length=500),
    database: Database = Depends(get_database),
    documents: DocumentService = Depends(get_document_service),
    retrieval: RetrievalService = Depends(get_retrieval_service),
) -> ReviewDocument:
    payload = ReviewRepository(database).latest(project_id, topic)
    if payload is None:
        raise NotFoundError(
            "no review has been built for this project yet",
            details={"project_id": project_id},
        )
    return validate_saved_review(ReviewDocument.model_validate(payload), documents,
                                 retrieval.allowed_versions(project_id, None))


@router.get("/projects/{project_id}/reviews/history", response_model=Page[ReviewHistoryItem])
def review_history(
    project_id: str, topic: str | None = Query(default=None, max_length=500),
    limit: int = Query(default=25, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=2000),
    database: Database = Depends(get_database),
) -> Page[ReviewHistoryItem]:
    return ReviewRepository(database).list_page(project_id, topic=topic, limit=limit, cursor=cursor)


@router.get("/projects/{project_id}/reviews/{review_id}", response_model=SelectedReview)
def read_exact_review(
    project_id: str, review_id: str, revision: int = Query(ge=1),
    topic: str | None = Query(default=None, max_length=500),
    database: Database = Depends(get_database),
    documents: DocumentService = Depends(get_document_service),
    retrieval: RetrievalService = Depends(get_retrieval_service),
) -> SelectedReview:
    return select_saved_review(project_id, database=database, documents=documents,
                               retrieval=retrieval, review_id=review_id,
                               review_revision=revision, topic=topic)

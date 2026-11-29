"""Report export and artifact download endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, status
from fastapi.responses import Response
from pydantic import Field

from paper_assistant.api.deps import (
    get_artifact_registry,
    get_artifact_store,
    get_database,
    get_document_service,
    get_retrieval_service,
)
from paper_assistant.core.errors import NotFoundError
from paper_assistant.documents.service import DocumentService
from paper_assistant.exports.report import build_export_document
from paper_assistant.exports.service import ExportDocument, ExportResult, ExportService
from paper_assistant.infra.artifact_registry import SqlArtifactRegistry
from paper_assistant.infra.database import Database
from paper_assistant.infra.storage import ArtifactNotFoundError, ArtifactStore
from paper_assistant.research.review_selection import select_saved_review
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.review import ReviewDocument, ReviewExportSelection

router = APIRouter(tags=["exports"])



class ExportRequest(ReviewExportSelection):
    formats: list[str] = Field(default_factory=lambda: ["html", "zip"])
    review_topic: str | None = Field(default=None, max_length=500)
    title: str | None = Field(default=None, max_length=200)


def _from_review(
    project_id: str, review: ReviewDocument, title: str | None, *, database: Database
) -> ExportDocument:
    """Thin wrapper: the builder lives in ``exports.report`` so this route and the
    ``report.export`` skill cannot drift apart."""
    return build_export_document(project_id, review, database=database, title=title)


@router.post(
    "/projects/{project_id}/exports",
    response_model=ExportResult,
    status_code=status.HTTP_201_CREATED,
    summary="Export the latest review as HTML/PDF/ZIP/BibTeX/RIS",
)
def export_report(
    project_id: str,
    payload: ExportRequest,
    database: Database = Depends(get_database),
    store: ArtifactStore = Depends(get_artifact_store),
    documents: DocumentService = Depends(get_document_service),
    retrieval: RetrievalService = Depends(get_retrieval_service),
) -> ExportResult:
    selected = select_saved_review(
        project_id, database=database, documents=documents, retrieval=retrieval,
        review_id=payload.review_id, review_revision=payload.review_revision,
        topic=payload.review_topic, expected_sha256=payload.expected_review_sha256,
    )
    document = _from_review(project_id, selected.review, payload.title, database=database)

    return ExportService(store).export(document, formats=payload.formats)


@router.get(
    "/projects/{project_id}/artifacts/{artifact_id}",
    summary="Download a stored artifact",
    response_class=Response,
)
def download_artifact(
    project_id: str,
    artifact_id: str = Path(min_length=1, max_length=64),
    store: ArtifactStore = Depends(get_artifact_store),
    registry: SqlArtifactRegistry = Depends(get_artifact_registry),
) -> Response:
    descriptor = registry.get(artifact_id)
    if descriptor is None or descriptor.project_id != project_id:
        raise NotFoundError("artifact not found in this project", details={"artifact_id": artifact_id})
    try:
        payload = store.read_bytes(project_id, artifact_id)
    except ArtifactNotFoundError as exc:
        raise NotFoundError("artifact file is missing", details={"artifact_id": artifact_id}) from exc

    filename = descriptor.relative_key.rsplit("/", 1)[-1]
    return Response(
        content=payload,
        media_type=descriptor.mime,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Artifact-Kind": descriptor.kind.value,
        },
    )

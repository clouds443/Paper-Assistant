"""Dataset upload and figure generation endpoints."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status

from paper_assistant.api.deps import get_artifact_store, get_database
from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.infra.database import Database
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.plots.dataset import DatasetService
from paper_assistant.plots.renderer import PlotRenderer
from paper_assistant.plots.spec import build_series, spec_from_request, validate_spec
from paper_assistant.schemas.plots import (
    DatasetPreview,
    DatasetSummary,
    PlotArtifacts,
    PlotRequest,
    SourceKind,
)

router = APIRouter(tags=["plots"])

MAX_UPLOAD_BYTES = 8 * 1024 * 1024


def _datasets(database: Database, store: ArtifactStore) -> DatasetService:
    return DatasetService(database, store)


@router.post(
    "/projects/{project_id}/datasets",
    response_model=DatasetSummary,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a CSV/JSON dataset",
)
async def upload_dataset(
    project_id: str,
    response: Response,
    file: UploadFile = File(...),
    source_kind: SourceKind = Form(default="uploaded"),
    database: Database = Depends(get_database),
    store: ArtifactStore = Depends(get_artifact_store),
) -> DatasetSummary:
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValidationFailedError("dataset file is too large", details={"max_bytes": MAX_UPLOAD_BYTES})
    service = _datasets(database, store)
    summary = await asyncio.to_thread(
        service.ingest,
        project_id,
        content,
        name=file.filename or "dataset.csv",
        source_kind=source_kind,
    )
    response.headers["Location"] = f"/api/v1/projects/{project_id}/datasets/{summary.dataset_id}"
    return summary


@router.get(
    "/projects/{project_id}/datasets",
    response_model=list[DatasetSummary],
    summary="List datasets of a project",
)
def list_datasets(
    project_id: str,
    database: Database = Depends(get_database),
    store: ArtifactStore = Depends(get_artifact_store),
) -> list[DatasetSummary]:
    return _datasets(database, store).list_for_project(project_id)


@router.post(
    "/projects/{project_id}/plots",
    response_model=PlotArtifacts,
    status_code=status.HTTP_201_CREATED,
    summary="Generate a reproducible figure from a dataset",
)
def create_plot(
    project_id: str,
    payload: PlotRequest,
    database: Database = Depends(get_database),
    store: ArtifactStore = Depends(get_artifact_store),
) -> PlotArtifacts:
    """Validate the request against the stored data, then render.

    Rendering uses the project's own template code; the model never supplies code.
    """
    service = _datasets(database, store)
    dataset = service.get(payload.dataset_id)
    if dataset.project_id != project_id:
        raise ValidationFailedError(
            "dataset belongs to another project",
            details={"dataset_id": payload.dataset_id},
        )
    rows = service.rows(payload.dataset_id)
    spec = spec_from_request(payload, dataset.schema_)
    warnings = validate_spec(spec, dataset.schema_, rows, source_kind=dataset.source_kind)
    series = build_series(spec, rows)
    return PlotRenderer(store).render(spec=spec, dataset=dataset, series=series, warnings=warnings)


@router.get(
    "/projects/{project_id}/datasets/{dataset_id}",
    response_model=DatasetSummary,
    summary="Inspect one dataset schema",
)
def get_dataset(
    project_id: str,
    dataset_id: str,
    database: Database = Depends(get_database),
    store: ArtifactStore = Depends(get_artifact_store),
    sample: int = Query(default=0, ge=0, le=20),
) -> DatasetSummary:
    _ = sample
    summary = _datasets(database, store).get(dataset_id)
    if summary.project_id != project_id:
        raise ValidationFailedError("dataset belongs to another project")
    return summary


@router.get(
    "/projects/{project_id}/datasets/{dataset_id}/preview",
    response_model=DatasetPreview,
    summary="Preview bounded rows from the stored dataset",
)
def preview_dataset(
    project_id: str,
    dataset_id: str,
    limit: int = Query(default=5, ge=1, le=20),
    database: Database = Depends(get_database),
    store: ArtifactStore = Depends(get_artifact_store),
) -> DatasetPreview:
    service = _datasets(database, store)
    summary = service.get(dataset_id)
    if summary.project_id != project_id:
        raise ValidationFailedError("dataset belongs to another project")
    rows = service.rows(dataset_id)
    return DatasetPreview(
        dataset_id=dataset_id, rows=rows[:limit], limit=limit, truncated=len(rows) > limit
    )

"""Consent-bound resource lookup and read-only exact receipts."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy import func, select

from paper_assistant.agent.input_protocol import save_snapshot, snapshot_of
from paper_assistant.agent.resource_requests import freeze_resources, preview_resources
from paper_assistant.agent.step_repository import StepRepository
from paper_assistant.api.deps import get_application_runtime, get_job_service
from paper_assistant.application import ApplicationRuntime
from paper_assistant.core.errors import NotFoundError
from paper_assistant.infra.models import Artifact, DocumentVersion, Paper, Run, RunEvent
from paper_assistant.jobs.publication import publication
from paper_assistant.jobs.service import JobService
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.resource_lookup import (
    SKILL,
    STEP,
    TASK,
    ResourcePreview,
    ResourceSnapshot,
    ResourceSubmit,
)
from paper_assistant.schemas.runs import RunSummary

router = APIRouter(
    prefix="/projects/{project_id}/papers/{paper_id}/external-resources",
    tags=["external resources"],
)


@router.get("/preview", response_model=ResourcePreview)
def preview(
    project_id: str,
    paper_id: str,
    document_version_id: str = Query(min_length=1, max_length=64),
    runtime: ApplicationRuntime = Depends(get_application_runtime),
) -> ResourcePreview:
    return preview_resources(runtime, project_id, paper_id, document_version_id)[0]


@router.post("", response_model=RunSummary, status_code=202)
def submit(
    project_id: str,
    paper_id: str,
    body: ResourceSubmit,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=128),
    service: JobService = Depends(get_job_service),
    runtime: ApplicationRuntime = Depends(get_application_runtime),
) -> RunSummary:
    payload = {
        "message": "查找论文公开资料",
        "task_type": TASK,
        "paper_ids": [paper_id],
        **body.model_dump(),
    }
    frozen = None
    if not service.has_submission(project_id, "agent.run", idempotency_key):
        description, links = preview_resources(
            runtime, project_id, paper_id, body.document_version_id
        )
        frozen = freeze_resources(description, links, body)
    with publication(runtime.database, project_id=project_id) as session:
        receipt = service.submit(
            project_id=project_id,
            operation="agent.run",
            task_type=TASK,
            payload=payload,
            idempotency_key=idempotency_key,
            budget={"max_llm_calls": 0},
        )
        row = session.get(Run, receipt.run_id)
        assert row is not None
        snapshot = snapshot_of(row)
        if frozen is not None and "_resource_request" not in snapshot:
            save_snapshot(row, {**snapshot, "_resource_request": frozen})
    response.headers["Location"] = f"/api/v1/runs/{receipt.run_id}"
    return receipt


def _snapshot(
    runtime: ApplicationRuntime, project: str, paper: str, version: str, run_id: str | None
) -> ResourceSnapshot:
    with runtime.database.session() as session:
        query = (
            select(Run.id, Run.status, Run.cancel_requested)
            .join(Paper, Paper.id == paper)
            .join(DocumentVersion, DocumentVersion.paper_id == Paper.id)
            .where(
                Paper.project_id == project,
                Paper.deleted_at.is_(None),
                DocumentVersion.id == version,
                DocumentVersion.status != "deleted",
                Run.project_id == project,
                Run.task_type == TASK,
                Run.operation == "agent.run",
                func.json_extract(Run.input_snapshot_json, "$._resource_request.paper_id") == paper,
                func.json_extract(
                    Run.input_snapshot_json, "$._resource_request.document_version_id"
                )
                == version,
            )
        )
        if run_id:
            query = query.where(Run.id == run_id)
        row = session.execute(query.order_by(Run.created_at.desc(), Run.id.desc()).limit(1)).first()
        if row is None:
            raise NotFoundError("此论文版本尚无该资料查找记录")
        events = session.scalars(
            select(RunEvent.payload_json)
            .where(
                RunEvent.run_id == row.id,
                RunEvent.event_type == "step.progress",
            )
            .order_by(RunEvent.seq)
        )
        progress = []
        for item in events:
            event = json.loads(item)
            call = event.get("call")
            if event.get("step_id") != STEP or not isinstance(call, dict):
                continue
            # Calls are sequential. Replace a start signal with its receipt so
            # polling and refreshing show the same count and current action.
            if (
                progress
                and progress[-1].get("status") in {"started", "running"}
                and all(
                    progress[-1].get(key) == call.get(key)
                    for key in ("channel", "action", "target")
                )
            ):
                progress.pop()
            progress.append(call)
        checkpoint_id = None
        if row.status in {"cancelled", "failed"}:
            checkpoint_id = session.scalar(
                select(Artifact.id)
                .where(
                    Artifact.run_id == row.id,
                    Artifact.project_id == project,
                    Artifact.kind == ArtifactKind.EXTERNAL_RESOURCES_JSON,
                )
                .order_by(Artifact.created_at.desc(), Artifact.id.desc())
                .limit(1)
            )
    step = StepRepository(runtime.database, runtime.store).latest_for_step(row.id, STEP)
    result = (
        step.result
        if step
        and step.skill_id == SKILL
        and step.project_id == project
        and step.status in {"succeeded", "partial"}
        else None
    )
    if result is None and checkpoint_id:
        envelope = runtime.store.read_json(project, checkpoint_id)
        if (
            envelope.get("run_id"),
            envelope.get("paper_id"),
            envelope.get("document_version_id"),
        ) == (row.id, paper, version):
            result = {
                **envelope["result"],
                "status": "cancelled" if row.status == "cancelled" else "partial",
                "calls": [
                    call for call in progress if call.get("status") not in {"started", "running"}
                ],
            }
    return ResourceSnapshot(
        run_id=row.id,
        status=row.status,
        cancel_requested=row.cancel_requested,
        progress=progress,
        paper_id=paper,
        document_version_id=version,
        result=result,
    )


@router.get("/latest", response_model=ResourceSnapshot)
def latest(
    project_id: str,
    paper_id: str,
    document_version_id: str = Query(min_length=1, max_length=64),
    runtime: ApplicationRuntime = Depends(get_application_runtime),
) -> ResourceSnapshot:
    return _snapshot(runtime, project_id, paper_id, document_version_id, None)


@router.get("/runs/{run_id}", response_model=ResourceSnapshot)
def exact(
    project_id: str,
    paper_id: str,
    run_id: str,
    document_version_id: str = Query(min_length=1, max_length=64),
    runtime: ApplicationRuntime = Depends(get_application_runtime),
) -> ResourceSnapshot:
    return _snapshot(runtime, project_id, paper_id, document_version_id, run_id)

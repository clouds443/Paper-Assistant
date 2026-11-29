"""Run submission, inspection, cancellation and durable event streaming."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from sse_starlette.sse import EventSourceResponse

from paper_assistant.agent.research_requests import (
    DecisionList,
    decisions,
    freeze_research_question,
)
from paper_assistant.agent.step_repository import StepRecord, StepRepository
from paper_assistant.api.deps import (
    get_application_runtime,
    get_artifact_store,
    get_database,
    get_document_service,
    get_job_service,
    get_settings,
)
from paper_assistant.application import ApplicationRuntime
from paper_assistant.core.config import Settings
from paper_assistant.core.errors import NotFoundError, ValidationFailedError
from paper_assistant.core.logging import get_logger
from paper_assistant.documents.service import DocumentService
from paper_assistant.infra.database import Database
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.jobs.service import JobService
from paper_assistant.jobs.task_center import task_center
from paper_assistant.research.full_read_store import ContinueReading, ReadingProgress, ReadingTables
from paper_assistant.schemas.common import Page
from paper_assistant.schemas.delivery import DeliveryRunRequest
from paper_assistant.schemas.ocr import OCRSubmitRequest
from paper_assistant.schemas.resource_lookup import TASK as RESOURCE_LOOKUP
from paper_assistant.schemas.runs import (
    RUN_TERMINAL_STATUSES,
    CancelRunRequest,
    CreateRunRequest,
    ReaderAnswerFormatFailure,
    ResumeRunRequest,
    ResumeRunResponse,
    RunDetail,
    RunEventOut,
    RunStatus,
    RunStepDetail,
    RunStepSummary,
    RunSummary,
)
from paper_assistant.schemas.task_center import TaskCenterResponse

router = APIRouter(tags=["runs"])
logger = get_logger(__name__)

SSE_POLL_SECONDS = 0.25
SSE_MAX_BATCH = 200


@router.get("/projects/{project_id}/task-center", response_model=TaskCenterResponse,
            summary="List project tasks by next action")
def get_task_center(
    project_id: str,
    q: str = Query(default="", max_length=500),
    status: RunStatus | None = None,
    task_type: str | None = Query(default=None, max_length=64),
    cursor: str | None = Query(default=None, max_length=4096),
    database: Database = Depends(get_database),
    store: ArtifactStore = Depends(get_artifact_store),
) -> TaskCenterResponse:
    return task_center(database, store, project_id, q=q, status=status, task_type=task_type, cursor=cursor)


@router.post(
    "/projects/{project_id}/runs",
    response_model=RunSummary,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit a durable run",
)
def submit_run(
    project_id: str,
    payload: CreateRunRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    service: JobService = Depends(get_job_service),
) -> RunSummary:
    """Accept work and return immediately.

    HTTP 202 means "queued", never "finished". Re-sending the same
    ``Idempotency-Key`` with the same payload returns the original run; reusing
    the key with a different payload returns 409 ``IDEMPOTENCY_CONFLICT``.
    """
    if payload.task_type == RESOURCE_LOOKUP:
        raise ValidationFailedError("请使用当前论文的公开资料查找入口")
    run = service.submit(
        project_id=project_id,
        operation=payload.task_type,
        task_type=payload.task_type,
        payload=payload.model_dump(),
        idempotency_key=idempotency_key,
        budget={"max_llm_calls": None},
    )
    response.headers["Location"] = f"/api/v1/runs/{run.run_id}"
    return run


@router.get(
    "/projects/{project_id}/runs",
    response_model=Page[RunSummary],
    summary="List runs of a project",
)
def list_runs(
    project_id: str,
    limit: int = Query(default=25, ge=1, le=200),
    operation: str | None = Query(default=None, max_length=120),
    service: JobService = Depends(get_job_service),
) -> Page[RunSummary]:
    """Filtering by ``operation`` lets the overview read its latest index build
    across navigations without paging through every run of the project."""
    runs = service.list_runs(project_id, limit=limit, operation=operation)
    return Page[RunSummary](items=runs, next_cursor=None)


@router.get("/runs/{run_id}", response_model=RunDetail, summary="Get a run")
def get_run(run_id: str, service: JobService = Depends(get_job_service)) -> RunDetail:
    return service.get_run(run_id)


@router.get("/runs/{run_id}/reading-progress", response_model=ReadingProgress | None)
def reading_progress(run_id: str, database: Database = Depends(get_database)):
    from paper_assistant.infra.models import Run
    from paper_assistant.research.full_read_store import full_read_progress
    with database.session() as session:
        run = session.get(Run,run_id)
        if run is None:
            raise NotFoundError("run not found")
        return full_read_progress(session,run)


@router.get("/projects/{project_id}/papers/{paper_id}/reading-progress", response_model=ReadingProgress | None)
def latest_reading_progress(project_id: str,paper_id: str,document_version_id: str, database: Database=Depends(get_database)):
    from sqlalchemy import select

    from paper_assistant.infra.models import FullReadCheckpoint, Run
    from paper_assistant.research.full_read_store import full_read_progress
    with database.session() as session:
        run=session.scalar(select(Run).join(FullReadCheckpoint,FullReadCheckpoint.run_id==Run.id).where(
            Run.project_id==project_id,FullReadCheckpoint.paper_id==paper_id,
            FullReadCheckpoint.document_version_id==document_version_id).order_by(Run.created_at.desc(),Run.id.desc()).limit(1))
        return full_read_progress(session,run) if run else None


@router.post("/runs/{run_id}/continue-reading", response_model=RunSummary, status_code=202)
def continue_full_read(run_id: str, payload: ContinueReading, database: Database = Depends(get_database)):
    from paper_assistant.research.full_read_store import continue_reading
    return continue_reading(database,run_id,payload.continuation_token)


@router.get("/runs/{run_id}/reading-tables",response_model=ReadingTables)
def get_reading_tables(run_id: str,database: Database=Depends(get_database),documents: DocumentService=Depends(get_document_service)):
    from paper_assistant.research.full_read_store import reading_tables
    return reading_tables(database,documents,run_id)


def _answer_failure(run_id: str, runtime: ApplicationRuntime) -> tuple[dict, dict, str, str | None]:
    """Only a terminal reader format failure can mint a trusted answer-only replay."""
    from sqlalchemy import select

    from paper_assistant.agent.input_protocol import snapshot_of
    from paper_assistant.core.errors import ConflictError
    from paper_assistant.infra.models import Run, RunStep
    from paper_assistant.research.answer_failure import ANSWER_FORMAT_INVALID

    with runtime.database.session() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise NotFoundError("run not found")
        snapshot = snapshot_of(run)
        source = snapshot.get("_research_context") or {}
        if not (
            run.task_type == "research.question" and run.operation == "agent.run"
            and run.status == "failed" and run.error_code == ANSWER_FORMAT_INVALID
            and source.get("reader_turn") and source.get("papers")
        ):
            raise ConflictError("该任务没有可重新生成的问答格式失败记录")
        row_id = session.scalar(select(RunStep.id).where(
            RunStep.run_id == run_id, RunStep.status == "failed",
            RunStep.skill_id == "paper.grounded_qa", RunStep.error_code == ANSWER_FORMAT_INVALID,
        ).order_by(RunStep.seq.desc()).limit(1))
        project_id, parent = run.project_id, run.parent_run_id
    row = StepRepository(runtime.database, runtime.store).get(row_id) if row_id else None
    if not row or not isinstance(row.result, dict) or row.result.get("kind") != "reader_answer_format_failure":
        raise ConflictError("无法读取已保存的问答步骤")
    return row.result, snapshot, project_id, parent


@router.get("/runs/{run_id}/answer-format-failure", response_model=ReaderAnswerFormatFailure,
            response_model_exclude_unset=True, summary="Read verified sources for an unanswered turn")
def get_answer_failure(run_id: str, runtime: ApplicationRuntime = Depends(get_application_runtime)) -> ReaderAnswerFormatFailure:
    receipt, _, _, _ = _answer_failure(run_id, runtime)
    return ReaderAnswerFormatFailure(run_id=run_id, quotes=receipt["quotes"], diagnostics=receipt["diagnostics"])


@router.post("/runs/{run_id}/regenerate-answer", response_model=RunSummary,
             status_code=status.HTTP_202_ACCEPTED, summary="Regenerate a failed answer from its saved sources")
def regenerate_answer(
    run_id: str, response: Response,
    runtime: ApplicationRuntime = Depends(get_application_runtime),
    service: JobService = Depends(get_job_service),
) -> RunSummary:
    receipt, previous, project_id, parent = _answer_failure(run_id, runtime)
    accepted = previous["_research_context"]
    payload = {k: previous[k] for k in ("message", "paper_ids", "dataset_ids", "options") if k in previous}
    payload["_research_context"] = {
        **accepted, "_answer_replay": {**receipt["replay"], "failed_run_id": run_id},
    }
    summary = service.submit(
        project_id=project_id, operation="agent.run", task_type="research.question", payload=payload,
        idempotency_key=f"regenerate-answer:{run_id}", parent_run_id=parent,
        conversation_id=accepted["reader_turn"]["conversation_id"],
    )
    response.headers["Location"] = f"/api/v1/runs/{summary.run_id}"
    return summary


@router.get("/runs/{run_id}/research-decisions", response_model=DecisionList)
def list_research_decisions(run_id: str, database: Database = Depends(get_database)) -> DecisionList:
    """Read the durable findings in execution order, including for completed runs."""
    return DecisionList(items=decisions(database, run_id))


@router.get(
    "/runs/{run_id}/steps",
    response_model=list[RunStepSummary],
    summary="List persisted step attempts of a run",
)
def list_run_steps(
    run_id: str,
    response: Response,
    service: JobService = Depends(get_job_service),
    database: Database = Depends(get_database),
    store: ArtifactStore = Depends(get_artifact_store),
) -> list[RunStepSummary]:
    """Step results are persisted by the agent node; runs from before that migration
    have none. Those return an empty list plus ``X-Legacy-Run: true`` instead of 500."""
    service.get_run(run_id)
    records = StepRepository(database, store).list_for_run(run_id)
    if not records:
        response.headers["X-Legacy-Run"] = "true"
    return [_step_summary(record) for record in records]


@router.get(
    "/runs/{run_id}/steps/{step_id}",
    response_model=RunStepDetail,
    summary="Read one step attempt, including its payload",
)
def get_run_step(
    run_id: str,
    step_id: str,
    attempt: int | None = Query(default=None, ge=1),
    database: Database = Depends(get_database),
    store: ArtifactStore = Depends(get_artifact_store),
) -> RunStepDetail:
    repository = StepRepository(database, store)
    record = (repository.latest_for_step(run_id, step_id) if attempt is None else
              repository.for_attempt(run_id, step_id, attempt))
    if record is None:
        raise NotFoundError(
            "no persisted step for this run", details={"run_id": run_id, "step_id": step_id}
        )
    return _step_detail(record)


def _step_summary(record: StepRecord) -> RunStepSummary:
    return RunStepSummary(
        id=record.id,
        run_id=record.run_id,
        step_id=record.step_id,
        attempt=record.attempt,
        seq=record.seq,
        skill_id=record.skill_id,
        status=record.status,
        artifact_ids=list(record.artifact_ids),
        result_ref=record.id,
        usage=dict(record.usage),
        usage_source=("request_ledger_v1" if record.usage.get("accounting_version") == 1 else
                      "legacy_reported" if record.usage else "unavailable"),
        usage_scope=("step_attempt_requests" if record.usage.get("accounting_version") == 1 else
                     "legacy" if record.usage else "unavailable"),
        evidence_count=len(record.evidence_ids),
        warnings=list(record.warnings),
        error_code=record.error_code,
        started_at=record.started_at,
        finished_at=record.finished_at,
        elapsed_ms=record.elapsed_ms,
    )


def _step_detail(record: StepRecord) -> RunStepDetail:
    summary = _step_summary(record)
    return RunStepDetail(
        **summary.model_dump(),
        input=dict(record.input),
        input_refs=dict(record.input_refs),
        result=record.result,
        evidence_ids=list(record.evidence_ids),
        error_message=record.error_message,
    )


@router.post(
    "/projects/{project_id}/agent-runs",
    response_model=RunSummary,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit an agent run (plan + skills)",
)
def submit_agent_run(
    project_id: str,
    payload: CreateRunRequest | DeliveryRunRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    service: JobService = Depends(get_job_service),
    runtime: ApplicationRuntime = Depends(get_application_runtime),
    settings: Settings = Depends(get_settings),
) -> RunSummary:
    """Queue the LangGraph agent for this project.

    Same contract as a plain run, but the operation is ``agent.run`` so the worker
    drives the planner/skill loop instead of a single built-in handler.
    """
    from paper_assistant.agent.delivery_recipes import validate_submission
    from paper_assistant.agent.worker_handler import AGENT_OPERATION

    payload = CreateRunRequest.model_validate(payload.model_dump())
    if payload.task_type == RESOURCE_LOOKUP:
        raise ValidationFailedError("请使用当前论文的公开资料查找入口")
    reading_request = None
    manifest = None
    citation_policy = None
    research = None
    if not service.has_submission(project_id, AGENT_OPERATION, idempotency_key):
        research = freeze_research_question(payload, project_id, runtime)
        from paper_assistant.agent.reading_requests import freeze_reading_request
        reading_request = freeze_reading_request(payload, project_id, runtime)
        if reading_request and reading_request.get("reading_mode") == "full_document":
            from paper_assistant.research.full_read import plan_document
            manifest = plan_document(runtime.documents.get_parsed_document(payload.paper_ids[0],reading_request["document_version_id"]))
        validate_submission(payload, project_id, runtime, settings)
        from paper_assistant.agent.citation_recipes import validate_citation_submission
        citation_policy = validate_citation_submission(payload, project_id, runtime)
        if research and runtime.citations and not research.get("parent_run_id"):
            from paper_assistant.citations.access import existing_research_grants
            citation_policy = existing_research_grants(runtime.citations, project_id, research["papers"])

    from paper_assistant.agent.input_protocol import save_snapshot, snapshot_of
    from paper_assistant.infra.models import Run
    from paper_assistant.jobs.publication import publication

    # Source reads happen above. Queue insertion and server authority publication
    # share one short transaction; request_hash remains the original user payload
    # so receipt replay does not re-freeze newer versions or conflict on new pins.
    with publication(runtime.database, project_id=project_id) as session:
        reader_turn = (research or {}).get("reader_turn") or {}
        run = service.submit(
            project_id=project_id, operation=AGENT_OPERATION,
            task_type=payload.task_type, payload=payload.model_dump(),
            idempotency_key=idempotency_key,
            parent_run_id=reader_turn.get("previous_run_id") or (research or {}).get("parent_run_id"),
            conversation_id=reader_turn.get("conversation_id"),
        )
        if research is not None:
            row = session.get(Run, run.run_id)
            assert row is not None
            accepted = snapshot_of(row)
            if "_research_context" not in accepted:
                accepted["_research_context"] = research
                # The request hash above still identifies the exact client request.
                # Store the server-resolved spans as the sole copy of selected text.
                reader_input = accepted["options"].get("research_context")
                if isinstance(reader_input, dict):
                    reader_input.pop("selected_text", None)
                accepted["paper_ids"] = list(dict.fromkeys(p["paper_id"] for p in research["papers"]))
                save_snapshot(row, accepted)
        if reading_request is not None:
            row = session.get(Run, run.run_id)
            assert row is not None
            accepted = snapshot_of(row)
            if "_reading_request" not in accepted:
                accepted["_reading_request"] = reading_request
                if manifest is not None:
                    from paper_assistant.research.full_read_store import install_checkpoint
                    install_checkpoint(session, run.run_id, payload.paper_ids[0], manifest, reading_request.get("max_llm_calls") or 80)
                save_snapshot(row, accepted)
        if citation_policy is not None:
            row = session.get(Run, run.run_id)
            assert row is not None
            accepted = snapshot_of(row)
            if "_citation_policy" not in accepted:
                accepted["_citation_policy"] = citation_policy.model_dump(mode="json")
                save_snapshot(row, accepted)
    response.headers["Location"] = f"/api/v1/runs/{run.run_id}"
    return run


@router.post(
    "/runs/{run_id}/resume",
    response_model=ResumeRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Resume a run that is waiting for user input",
)
def resume_run(
    run_id: str,
    payload: ResumeRunRequest,
    service: JobService = Depends(get_job_service),
) -> ResumeRunResponse:
    """Store the answer and re-queue the run; the worker continues the same thread."""
    return service.resume(run_id, dict(payload.answer), interrupt_id=payload.interrupt_id,
                          resume_nonce=payload.resume_nonce)


@router.post(
    "/runs/{run_id}/cancel",
    response_model=RunSummary,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request cancellation",
)
def cancel_run(
    run_id: str,
    payload: CancelRunRequest | None = None,
    service: JobService = Depends(get_job_service),
) -> RunSummary:
    """Record a cancellation request; the worker stops at the next node boundary.

    The response is ``202`` and the run keeps its current status until the worker
    actually stops: a request is not a cancellation.
    """
    return service.request_cancel(run_id, reason=payload.reason if payload else None)


@router.get(
    "/runs/{run_id}/events",
    summary="Stream persisted run events (SSE)",
    response_class=EventSourceResponse,
)
async def stream_events(
    request: Request,
    run_id: str,
    after_seq: int = Query(default=0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    service: JobService = Depends(get_job_service),
) -> EventSourceResponse:
    """Replay persisted events from ``after_seq``/``Last-Event-ID``, then follow.

    Because every event is committed before it is sent, a reconnect can replay
    exactly what was missed. Streaming never cancels the background run.
    """
    resume_from = after_seq
    if last_event_id:
        with contextlib.suppress(ValueError):
            resume_from = max(resume_from, int(last_event_id))

    # Fail fast with the normal error envelope when the run does not exist.
    snapshot = await asyncio.to_thread(service.get_run, run_id)

    async def event_source() -> AsyncIterator[dict[str, str]]:
        cursor = resume_from
        terminal_seen = snapshot.status in RUN_TERMINAL_STATUSES

        while True:
            if await request.is_disconnected():
                return
            batch = await asyncio.to_thread(
                service.list_events, run_id, after_seq=cursor, limit=SSE_MAX_BATCH
            )
            for event in batch:
                cursor = event.seq
                yield _format_event(event)
            if batch:
                continue
            if terminal_seen:
                return
            await asyncio.sleep(SSE_POLL_SECONDS)
            try:
                current = await asyncio.to_thread(service.get_run, run_id)
            except Exception:
                return
            terminal_seen = current.status in RUN_TERMINAL_STATUSES

    return EventSourceResponse(
        event_source(),
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        ping=15,
    )


def _format_event(event: RunEventOut) -> dict[str, str]:
    return {
        "id": str(event.seq),
        "event": event.event_type,
        "data": json.dumps(event.model_dump(mode="json"), ensure_ascii=False),
    }


@router.post(
    "/projects/{project_id}/papers/{paper_id}/versions/{version_id}/ocr",
    response_model=RunSummary,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit a document OCR run",
)
def submit_ocr_run(
    project_id: str,
    paper_id: str,
    version_id: str,
    payload: OCRSubmitRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    service: JobService = Depends(get_job_service),
    documents: DocumentService = Depends(get_document_service),
) -> RunSummary:
    """Queue one OCR job for a parsed version and return immediately.

    The request is validated against the project/paper/version and the parsed page
    count, then the parameters the worker needs are frozen into the run payload.
    ``Idempotency-Key`` behaves exactly like the other run endpoints: the same key
    with the same payload returns the original run, a different payload is a
    conflict. No LLM budget is reserved: OCR is local.
    """
    from fastapi import HTTPException


    paper = documents.get_paper(paper_id)
    if paper.project_id != project_id:
        raise HTTPException(status_code=404, detail="paper not found in this project")
    version = next((item for item in paper.versions
                    if item.document_version_id == version_id), None)
    if version is None:
        raise HTTPException(status_code=404, detail="document version not found")
    parsed = documents.get_parsed_document(paper_id, version_id)
    page_count = len(parsed.pages)
    pages = payload.page_indexes if payload.page_indexes is not None else list(range(page_count))
    if not pages:
        raise HTTPException(status_code=422, detail="no pages selected")
    if any(page < 0 or page >= page_count for page in pages):
        raise HTTPException(status_code=422,
                            detail=f"page index outside 0..{page_count - 1}")
    frozen = {
        "paper_id": paper_id,
        "document_version_id": version_id,
        "source_sha256": getattr(version, "sha256", None),
        "page_indexes": sorted(set(pages)),
        "engine": payload.engine,
        "render_dpi": payload.render_dpi,
        "page_count": page_count,
    }
    if payload.word_boxes_artifact_id:
        frozen["word_boxes_artifact_id"] = payload.word_boxes_artifact_id
    run = service.submit(
        project_id=project_id,
        operation="document.ocr",
        task_type="document.ocr",
        payload=frozen,
        idempotency_key=idempotency_key,
        budget={"max_llm_calls": None},
    )
    response.headers["Location"] = f"/api/v1/runs/{run.run_id}"
    return run

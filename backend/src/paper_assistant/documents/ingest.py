"""Durable ingestion handler: parse a PDF inside the worker, not the API."""

from __future__ import annotations

from contextlib import nullcontext
from typing import TYPE_CHECKING

from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.documents.service import DocumentService
from paper_assistant.infra.models import DocumentVersion
from paper_assistant.jobs.execution_guard import ExecutionStopped, execution_guard_scope
from paper_assistant.worker import JobContext, JobHandler, JobOutcome

if TYPE_CHECKING:
    from paper_assistant.citations.service import CitationService

INGEST_OPERATION = "document.ingest"


def make_ingest_handler(service: DocumentService, *,
                        citations: CitationService | None = None) -> JobHandler:
    def handler(ctx: JobContext) -> JobOutcome:
        version_id = str(ctx.payload.get("document_version_id") or "")
        if not version_id:
            raise ValidationFailedError(
                "ingestion payload has no document_version_id",
                details={"run_id": ctx.run_id},
            )

        ctx.emit("step.started", {"step_id": "ingest", "document_version_id": version_id})
        ctx.ensure_not_cancelled()
        ctx.ensure_lease()

        result = service.run_ingestion(version_id)
        citation_snapshot_id: str | None = None
        if citations is not None:
            try:
                ctx.ensure_not_cancelled()
                with citations.database.session() as session:
                    version = session.get(DocumentVersion, version_id)
                    if version is None:
                        raise ValidationFailedError("citation source version disappeared")
                    paper_id = version.paper_id
                scope = execution_guard_scope(ctx.execution_guard) if ctx.execution_guard is not None else nullcontext()
                with scope:
                    snapshot = citations.build(ctx.project_id, paper_id, version_id, run_id=ctx.run_id)
                citation_snapshot_id = snapshot.id
                ctx.emit("step.progress", {"step_id": "citations", "snapshot_id": snapshot.id,
                                          "citation_status": snapshot.status})
            except ExecutionStopped:
                raise
            except Exception as exc:
                # PDF publication already succeeded. Keep its status independent;
                # explicit citation-index retries use the ordinary durable queue.
                ctx.emit("step.progress", {"step_id": "citations", "citation_status": "failed",
                                          "reason": type(exc).__name__})

        for artifact_id in result["artifact_ids"]:
            ctx.emit(
                "artifact.ready",
                {"artifact_id": artifact_id, "kind": "parsed_document"},
            )
        ctx.emit(
            "step.progress",
            {
                "step_id": "ingest",
                "page_count": result["page_count"],
                "blocks": result["blocks"],
                "document_status": result["status"],
            },
        )
        ctx.ensure_not_cancelled()

        message = (
            f"parsed {result['page_count']} page(s), status={result['status']}"
            if result["status"] == "parsed"
            else (
                "no extractable text; OCR is required"
                if result["status"] == "needs_ocr"
                else f"parsed with missing pages; status={result['status']}"
            )
        )
        run_status = "succeeded" if result["status"] == "parsed" else "partial"
        return JobOutcome(
            status=run_status,
            output_refs={"artifact_ids": result["artifact_ids"],
                         "citation_snapshot_id": citation_snapshot_id},
            usage={"llm_calls": 0},
            message=message,
        )

    return handler

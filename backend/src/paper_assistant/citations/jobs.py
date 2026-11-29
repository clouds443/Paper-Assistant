"""Citation processing runs in the durable worker, with source identity pinned."""
from __future__ import annotations

from contextlib import nullcontext

from paper_assistant.citations.extraction import CitationExtractor
from paper_assistant.citations.service import CitationService
from paper_assistant.core.errors import ConflictError, ValidationFailedError
from paper_assistant.jobs.execution_guard import execution_guard_scope
from paper_assistant.worker import JobContext, JobHandler, JobOutcome

CITATION_EXTRACT_OPERATION = "citation.extract"
CITATION_LOCATE_OPERATION = "citation.locate"


def _guarded(handler: JobHandler) -> JobHandler:
    def execute(ctx: JobContext) -> JobOutcome:
        scope = execution_guard_scope(ctx.execution_guard) if ctx.execution_guard is not None else nullcontext()
        with scope:
            return handler(ctx)
    return execute


def make_citation_handler(service: CitationService) -> JobHandler:
    def handler(ctx: JobContext) -> JobOutcome:
        paper_id = str(ctx.payload.get("paper_id") or "")
        version_id = str(ctx.payload.get("document_version_id") or "")
        artifact_id = str(ctx.payload.get("parsed_artifact_id") or "")
        if not paper_id or not version_id or not artifact_id:
            raise ValidationFailedError("citation job has incomplete source identity")
        if (ctx.payload.get("configuration_hash", service.configuration_hash()) != service.configuration_hash()
                or ctx.payload.get("extractor_version") not in {None, CitationExtractor.version}):
            raise ConflictError("citation extractor changed since submission; submit a new task")
        ctx.ensure_not_cancelled()
        ctx.ensure_lease()
        snapshot = service.build(
            ctx.project_id, paper_id, version_id,
            force=bool(ctx.payload.get("force", False)),
            expected_parsed_artifact_id=artifact_id,
            expected_parsed_artifact_sha256=ctx.payload.get("parsed_artifact_sha256"),
            run_id=ctx.run_id,
        )
        ctx.emit("step.progress", {"step_id": "citations", "snapshot_id": snapshot.id,
                                  "citation_status": snapshot.status})
        return JobOutcome(
            status="succeeded" if snapshot.status == "ready" else "partial",
            output_refs={"citation_snapshot_id": snapshot.id},
            usage={"llm_calls": 0}, message=f"citation index {snapshot.status}",
        )
    return _guarded(handler)


def make_location_handler(service: CitationService) -> JobHandler:
    def handler(ctx: JobContext) -> JobOutcome:
        ctx.ensure_not_cancelled()
        link_id = str(ctx.payload.get("link_id") or "")
        target_id = str(ctx.payload.get("target_paper_id") or "")
        version_id = str(ctx.payload.get("target_document_version_id") or "")
        _, _, version = service.location_source(ctx.project_id, link_id, target_id, version_id)
        if version.parsed_artifact_id != ctx.payload.get("target_parsed_artifact_id"):
            from paper_assistant.core.errors import ConflictError
            raise ConflictError("target changed since location was requested")
        location = service.compute_location(ctx.project_id, link_id, target_id, version_id)
        return JobOutcome(
            status="succeeded" if location.location_kind != "full_document" else "partial",
            output_refs={"citation_location_id": location.id}, usage={"llm_calls": 0},
            message=location.location_kind,
        )
    return _guarded(handler)

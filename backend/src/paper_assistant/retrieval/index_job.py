"""Durable index-build handler: chunk, embed and publish inside the worker."""

from __future__ import annotations

from sqlalchemy import select

from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.core.logging import get_logger
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import DocumentVersion, Paper
from paper_assistant.retrieval.index_service import IndexService
from paper_assistant.worker import JobContext, JobHandler, JobOutcome

INDEX_BUILD_OPERATION = "index.build"
INDEX_BUILD_TASK_TYPE = "index.build"

logger = get_logger(__name__)


def parsed_version_ids(database: Database, project_id: str) -> list[str]:
    with database.session() as session:
        rows = session.execute(
            select(DocumentVersion.id)
            .join(Paper, Paper.id == DocumentVersion.paper_id)
            .where(
                Paper.project_id == project_id,
                Paper.deleted_at.is_(None),
                DocumentVersion.parsed_artifact_id.is_not(None),
            )
        ).scalars()
        return [str(version_id) for version_id in rows]


def make_index_handler(service: IndexService, database: Database) -> JobHandler:
    def handler(ctx: JobContext) -> JobOutcome:
        requested = ctx.payload.get("version_ids") or []
        version_ids = (
            [str(item) for item in requested]
            if isinstance(requested, list) and requested
            else parsed_version_ids(database, ctx.project_id)
        )
        if not version_ids:
            raise ValidationFailedError(
                "no parsed documents to index",
                details={"project_id": ctx.project_id},
            )

        ctx.emit(
            "step.started",
            {"step_id": "index", "version_count": len(version_ids)},
        )
        ctx.ensure_not_cancelled()
        ctx.ensure_lease()

        manifest = service.build(ctx.project_id, version_ids, publish=True)

        ctx.emit(
            "step.progress",
            {
                "step_id": "index",
                "index_id": manifest.index_id,
                "chunk_count": manifest.chunk_count,
                "dimension": manifest.dimension,
                "embedding_model": manifest.embedding_model,
            },
        )
        return JobOutcome(
            status="succeeded",
            output_refs={"index_id": manifest.index_id, "artifact_ids": []},
            usage={"llm_calls": 0, "chunks": manifest.chunk_count},
            message=(
                f"indexed {manifest.chunk_count} chunk(s) from "
                f"{len(manifest.version_ids)} document(s)"
            ),
        )

    return handler

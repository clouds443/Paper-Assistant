"""Delivery skills: review.build, graph.build, report.export.

These are the stage-B3 skills. Each one is registered only when its services exist, so
``GET /skills`` and the registry keep reflecting real capability:

* ``review.build`` needs a retrieval service and an LLM (cards, themes, sections);
* ``graph.build`` needs the database (graph persistence);
* ``report.export`` needs the database and an artifact store (review lookup + files).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import Field

from paper_assistant.core.errors import NotFoundError
from paper_assistant.exports.report import build_export_document
from paper_assistant.exports.service import ExportResult, ExportService
from paper_assistant.infra.database import Database
from paper_assistant.infra.graph_repository import GraphRepository, ReviewRepository
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.providers.protocols import LLMProvider
from paper_assistant.research.graph import KnowledgeGraphService
from paper_assistant.research.graph_extraction import GraphExtractionService
from paper_assistant.research.review import ReviewService
from paper_assistant.research.review_selection import select_saved_review
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.common import ArtifactKind, Contract
from paper_assistant.schemas.evidence import ToolResult
from paper_assistant.schemas.graph import GraphExtractionDraft, KnowledgeGraph
from paper_assistant.schemas.research import PaperAnalysis
from paper_assistant.schemas.review import ReviewDocument, ReviewExportSelection
from paper_assistant.skills.loader import load_skill
from paper_assistant.skills.registry import SkillRegistry
from paper_assistant.skills.runner import SkillContext

REVIEW_BUILD = "review.build"
GRAPH_BUILD = "graph.build"
GRAPH_EXTRACT = "graph.extract"
REPORT_EXPORT = "report.export"

DELIVERY_DIRECTORIES = {
    REVIEW_BUILD: "review-build",
    GRAPH_BUILD: "graph-build",
    GRAPH_EXTRACT: "graph-extract",
    REPORT_EXPORT: "report-export",
}


class ReviewBuildInput(Contract):
    # Optional on purpose: a planner often leaves the topic implicit. When it is absent we
    # fall back to the project research topic instead of rejecting the whole plan.
    topic: str | None = Field(default=None, max_length=500)
    paper_ids: list[str] = Field(default_factory=list, max_length=20)
    title: str | None = Field(default=None, max_length=200)


class PaperExtraction(Contract):
    paper_id: str = Field(min_length=1, max_length=64)
    extraction: GraphExtractionDraft
    usage: dict[str, int] = Field(default_factory=dict)


class GraphExtractInput(Contract):
    paper_id: str = Field(min_length=1, max_length=64)
    analysis: PaperAnalysis | None = None


class GraphBuildInput(Contract):
    papers: list[PaperExtraction] = Field(default_factory=list, max_length=50)


class ReportExportInput(ReviewExportSelection):
    topic: str | None = Field(default=None, max_length=500)
    formats: list[str] = Field(default_factory=lambda: ["html", "zip"])


def register_delivery_skills(
    registry: SkillRegistry,
    *,
    skills_dir: Path,
    database: Database,
    store: ArtifactStore,
    retrieval: RetrievalService | None = None,
    provider: LLMProvider | None = None,
    documents: Any = None,
    review_retry_unknown_evidence: bool = True,
) -> list[str]:
    """Register the delivery skills whose dependencies are available."""
    registered: list[str] = []
    reviews = ReviewRepository(database)

    if retrieval is not None and provider is not None:
        # Without ``documents`` the citation checker cannot load stored originals, and every
        # full-text evidence item degrades to "stored original is unavailable".
        service = ReviewService(
            retrieval,
            provider,
            documents=documents,
            retry_unknown_evidence=review_retry_unknown_evidence,
        )

        def review_build_runner(
            ctx: SkillContext, payload: ReviewBuildInput
        ) -> ToolResult[ReviewDocument]:
            topic = payload.topic or _project_topic(database, ctx.project_id)
            revision = reviews.next_revision(ctx.project_id, topic)
            document = service.build(
                topic,
                project_id=ctx.project_id,
                paper_ids=payload.paper_ids,
                revision=revision,
            )
            document = reviews.publish(document)
            descriptor = store.put_bytes(
                ctx.project_id,
                ArtifactKind.REVIEW_DOCUMENT_JSON,
                document.model_dump_json().encode("utf-8"),
                metadata={"topic": topic, "revision": str(document.revision)},
            )
            status = "partial" if document.warnings else "ok"
            return ToolResult[ReviewDocument](
                status=status,  # type: ignore[arg-type]
                data=document,
                artifact_ids=[descriptor.artifact_id],
                warnings=list(document.warnings),
            )

        _register(
            registry,
            skills_dir,
            REVIEW_BUILD,
            ReviewBuildInput,
            ReviewDocument,
            review_build_runner,
        )
        registered.append(REVIEW_BUILD)

    if retrieval is not None and provider is not None and documents is not None:
        extractor = GraphExtractionService(retrieval, provider, documents)

        def graph_extract_runner(
            ctx: SkillContext, payload: GraphExtractInput
        ) -> ToolResult[PaperExtraction]:
            draft, usage = extractor.extract(
                project_id=ctx.project_id, paper_id=payload.paper_id, analysis=payload.analysis
            )
            return ToolResult[PaperExtraction](
                status="partial" if draft.warnings else "ok",
                data=PaperExtraction(paper_id=payload.paper_id, extraction=draft, usage=usage),
                evidence_ids=[ref.evidence_id for ref in draft.evidence],
                warnings=draft.warnings,
            )

        _register(
            registry,
            skills_dir,
            GRAPH_EXTRACT,
            GraphExtractInput,
            PaperExtraction,
            graph_extract_runner,
        )
        registered.append(GRAPH_EXTRACT)

    def graph_build_runner(
        ctx: SkillContext, payload: GraphBuildInput
    ) -> ToolResult[KnowledgeGraph]:
        graph = KnowledgeGraphService(documents=documents, retrieval=retrieval, strict=True).build(
            ctx.project_id,
            [(item.paper_id, item.extraction) for item in payload.papers],
        )
        GraphRepository(database).replace(graph)
        payload_bytes = json.dumps(
            graph.model_dump(mode="json"), ensure_ascii=False, sort_keys=True
        ).encode("utf-8")
        descriptor = store.put_bytes(
            ctx.project_id,
            ArtifactKind.KNOWLEDGE_GRAPH_JSON,
            payload_bytes,
            metadata={"nodes": str(len(graph.nodes)), "edges": str(len(graph.edges))},
        )
        status = "partial" if graph.warnings or graph.truncated else "ok"
        return ToolResult[KnowledgeGraph](
            status=status,  # type: ignore[arg-type]
            data=graph,
            artifact_ids=[descriptor.artifact_id],
            warnings=list(graph.warnings),
        )

    _register(
        registry, skills_dir, GRAPH_BUILD, GraphBuildInput, KnowledgeGraph, graph_build_runner
    )
    registered.append(GRAPH_BUILD)

    def report_export_runner(
        ctx: SkillContext, payload: ReportExportInput
    ) -> ToolResult[ExportResult]:
        if documents is None or retrieval is None:  # pragma: no cover - guarded at registration
            raise NotFoundError(
                "export requires document and retrieval services to re-validate citations",
                details={"project_id": ctx.project_id},
            )
        selected = select_saved_review(
            ctx.project_id, database=database, documents=documents, retrieval=retrieval,
            review_id=payload.review_id, review_revision=payload.review_revision,
            topic=payload.topic, expected_sha256=payload.expected_review_sha256,
        )
        document = build_export_document(ctx.project_id, selected.review, database=database)
        result = ExportService(store).export(document, formats=list(payload.formats))
        artifact_ids = [item for item in result.artifact_ids.values() if item]
        status = "partial" if result.pdf_unavailable_reason else "ok"
        return ToolResult[ExportResult](
            status=status,  # type: ignore[arg-type]
            data=result,
            artifact_ids=artifact_ids,
            warnings=list(result.warnings),
        )

    if documents is not None and retrieval is not None:
        _register(
            registry,
            skills_dir,
            REPORT_EXPORT,
            ReportExportInput,
            ExportResult,
            report_export_runner,
        )
        registered.append(REPORT_EXPORT)
    return registered


def _project_topic(database: Database, project_id: str) -> str:
    """Fallback topic for a review when the planner omitted one."""
    from paper_assistant.infra.models import Project

    with database.session() as session:
        project = session.get(Project, project_id)
        if project is not None and project.research_topic:
            return project.research_topic[:500]
    return "overview"


def _register(
    registry: SkillRegistry,
    skills_dir: Path,
    skill_id: str,
    input_model: type[Any],
    output_model: type[Any],
    runner: Any,
) -> None:
    bundle = load_skill(skills_dir / DELIVERY_DIRECTORIES[skill_id])
    if bundle.manifest.id != skill_id:
        raise ValueError(f"manifest id {bundle.manifest.id!r} does not match {skill_id!r}")
    registry.register(
        bundle.manifest,
        input_model=input_model,
        output_model=output_model,
        runner=runner,
        prompt=bundle.prompt,
    )

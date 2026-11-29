"""Built-in research skills: manifests loaded from ``skills/`` plus runners.

Registration happens at build time only (``build_builtin_registry``); a model can
select a skill id but never load code. Each runner is a thin adapter over a
research service -- the services hold the evidence rules.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from paper_assistant.core.config import FULL_TRANSLATION_LIMIT
from paper_assistant.core.logging import get_logger
from paper_assistant.documents.service import DocumentService
from paper_assistant.providers.protocols import LLMProvider
from paper_assistant.providers.request_budget import request_budget_scope
from paper_assistant.research.context import reader_dialogue
from paper_assistant.research.reading import ReadingOptions, ReadingService
from paper_assistant.research.screening import ScreeningService
from paper_assistant.research.translation import TranslationService
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import ToolResult
from paper_assistant.schemas.plots import PlotArtifacts, PlotRequest
from paper_assistant.schemas.reading_scope import ReadingScope, scoped_document
from paper_assistant.schemas.research import (
    AlignedTranslation,
    GroundedAnswer,
    PaperAnalysis,
    ScreeningReport,
)
from paper_assistant.skills.loader import load_skill
from paper_assistant.skills.registry import SkillRegistry
from paper_assistant.skills.runner import SkillContext

logger = get_logger(__name__)

QA_SKILL = "paper.grounded_qa"
SCREEN_SKILL = "paper.screen"
DEEP_READ_SKILL = "paper.deep_read"
TRANSLATE_SKILL = "paper.translate"
FIGURE_SKILL = "figure.python"

SKILL_DIRECTORIES = {
    QA_SKILL: "paper-grounded-qa",
    SCREEN_SKILL: "paper-screen",
    DEEP_READ_SKILL: "paper-deep-read",
    TRANSLATE_SKILL: "paper-translate",
    FIGURE_SKILL: "figure-python",
}


class GroundedQAInput(Contract):
    question: str = Field(min_length=1, max_length=2000)
    paper_ids: list[str] = Field(default_factory=list, max_length=50)
    top_k: int = Field(default=8, ge=1, le=20)


class ScreenInput(Contract):
    paper_id: str = Field(min_length=1, max_length=64)
    research_topic: str | None = Field(default=None, max_length=2000)


class DeepReadInput(Contract):
    reading_mode: Literal["quick", "full_document"] = "quick"
    scope: ReadingScope | None = None
    paper_id: str = Field(min_length=1, max_length=64)
    document_version_id: str | None = Field(default=None, max_length=64)
    language: str = Field(default="zh-CN", max_length=32)
    max_sections: int = Field(default=12, ge=1, le=40, strict=True)
    input_token_budget: int | None = Field(default=None, ge=0, strict=True)
    max_llm_calls: int | None = Field(default=None, ge=0, strict=True)


class TranslateInput(Contract):
    document_version_id: str | None = Field(default=None, max_length=64)
    scope: ReadingScope | None = None
    paper_id: str = Field(min_length=1, max_length=64)
    block_ids: list[str] = Field(default_factory=list, max_length=40)
    target_language: str = Field(default="zh-CN", max_length=32)
    max_llm_calls: int | None = Field(default=None, ge=1, le=FULL_TRANSLATION_LIMIT, strict=True)


def build_builtin_registry(
    *,
    skills_dir: Path,
    retrieval: RetrievalService,
    provider: LLMProvider | None,
    documents: DocumentService,
    figure: Callable[[str, PlotRequest], PlotArtifacts] | None = None,
    database: Any = None,
    store: Any = None,
    review_retry_unknown_evidence: bool = True,
) -> SkillRegistry:
    """Register the V1 research skills, failing loudly on bad manifests.

    ``figure`` is optional: the plotting skill is only registered when the worker has
    dataset/plot services, so `GET /skills` reflects real capability instead of a
    placeholder entry.
    """
    reader = ReadingService(retrieval, provider, documents=documents) if provider is not None else None
    screener = ScreeningService(retrieval, provider) if provider is not None else None
    translator = TranslationService(provider) if provider is not None else None

    def grounded_qa_runner(ctx: SkillContext, payload: GroundedQAInput) -> ToolResult[GroundedAnswer]:
        assert reader is not None
        answer = reader.answer(
            payload.question,
            project_id=ctx.project_id,
            paper_ids=payload.paper_ids or None,
            top_k=payload.top_k,
            research_context=ctx.research_context,
            research_gaps=ctx.research_gaps,
        )
        evidence_ids = [item.evidence_id for item in answer.evidence]
        if answer.insufficient:
            return ToolResult[GroundedAnswer](
                status="partial",
                data=answer,
                evidence_ids=evidence_ids,
                warnings=answer.warnings or ["insufficient evidence for this question"],
            )
        return ToolResult[GroundedAnswer](
            status="ok", data=answer, evidence_ids=evidence_ids, warnings=answer.warnings
        )

    def screen_runner(ctx: SkillContext, payload: ScreenInput) -> ToolResult[ScreeningReport]:
        assert screener is not None
        report = screener.screen(
            payload.paper_id,
            project_id=ctx.project_id,
            research_topic=payload.research_topic,
            research_context=ctx.research_context,
        )
        evidence_ids = [item.evidence_id for item in report.evidence]
        if report.verdict == "insufficient_information":
            return ToolResult[ScreeningReport](
                status="partial",
                data=report,
                evidence_ids=evidence_ids,
                warnings=report.warnings or ["not enough evidence to screen this paper"],
            )
        return ToolResult[ScreeningReport](
            status="ok", data=report, evidence_ids=evidence_ids, warnings=report.warnings
        )

    def deep_read_runner(ctx: SkillContext, payload: DeepReadInput) -> ToolResult[PaperAnalysis]:
        assert reader is not None
        version = payload.document_version_id
        if ctx.research_context is not None:
            versions = [p["document_version_id"] for p in ctx.research_context["papers"]
                        if p["paper_id"] == payload.paper_id]
            version = version or (versions[0] if len(versions) == 1 else None)
            if version not in versions or version not in retrieval.allowed_versions(
                ctx.project_id, [payload.paper_id], versions
            ):
                raise ValueError("研究任务引用的论文版本已不可用或与所选版本不符")
        parsed = ctx.documents.get_parsed_document(payload.paper_id, version)  # type: ignore[union-attr]
        if payload.scope is not None:
            parsed = scoped_document(parsed, payload.scope)
        checkpoint = None
        if payload.reading_mode == "full_document":
            from paper_assistant.research.full_read_store import FullReadStore
            if database is None or payload.scope is None or payload.scope.kind != "document":
                raise ValueError("全文精读需要已冻结的完整文档范围和持久化请求记录")
            checkpoint = FullReadStore(database, ctx.run_id, ctx.project_id)
        analysis = reader.deep_read(
            payload.paper_id,
            parsed,
            options=ReadingOptions(
                reading_mode=payload.reading_mode,
                language=payload.language,
                max_sections=payload.max_sections,
                input_token_budget=payload.input_token_budget,
                max_llm_calls=payload.max_llm_calls if ctx.llm_calls_left is not None and checkpoint is None else None,
                reader_dialogue=reader_dialogue(ctx.research_context, ""),
            ),
            checkpoint=checkpoint,
        )
        evidence_ids = [item.evidence_id for item in analysis.evidence]
        processed = int(analysis.coverage.get("processed", "0"))
        total = int(analysis.coverage.get("total", "0"))
        # E03: character coverage is the honest signal — reading more (short) sections can
        # make the section ratio look better while most text is still unread.
        details = analysis.coverage_details
        coverage_note = (
            f"character coverage {details.processed_source_chars}/{details.total_source_chars} "
            f"({details.source_char_ratio:.1%}); stop_reason={details.stop_reason}"
            if details is not None and details.source_char_ratio < 0.999
            else ""
        )
        if (total and processed < total) or not analysis.synthesis_completed or coverage_note:
            return ToolResult[PaperAnalysis](
                status="partial",
                data=analysis,
                evidence_ids=evidence_ids,
                warnings=[
                    f"read {processed}/{total} sections; "
                    + ("; ".join(analysis.missing_information) or "see missing_information"),
                    *([coverage_note] if coverage_note else []),
                ],
            )
        return ToolResult[PaperAnalysis](
            status="ok",
            data=analysis,
            evidence_ids=evidence_ids,
            warnings=[coverage_note] if coverage_note else [],
        )

    def translate_runner(ctx: SkillContext, payload: TranslateInput) -> ToolResult[AlignedTranslation]:
        assert translator is not None and provider is not None
        parsed = ctx.documents.get_parsed_document(payload.paper_id, payload.document_version_id)  # type: ignore[union-attr]
        margin_source = parsed
        if payload.scope is not None:
            parsed = scoped_document(parsed, payload.scope)
        from paper_assistant.schemas.reading_scope import BlockSelection
        if payload.block_ids:
            parsed = scoped_document(parsed, BlockSelection(kind="selection", block_ids=payload.block_ids))
        if database is not None and store is not None:
            from paper_assistant.research.translation_pipeline import TranslationPipeline
            translation = TranslationPipeline(database, store, ctx.documents, provider).run(
                ctx, payload.paper_id, parsed, target_language=payload.target_language,
                scope=BlockSelection(block_ids=payload.block_ids) if payload.block_ids else payload.scope,
                max_llm_calls=payload.max_llm_calls, margin_source=margin_source,
            )
        else:
            from paper_assistant.research.translation import translation_manifest
            ids = [u["block_id"] for u in translation_manifest(parsed) if u["action"] == "translate"]
            with request_budget_scope(max_requests=payload.max_llm_calls or FULL_TRANSLATION_LIMIT):
                translation = translator.translate(payload.paper_id, parsed, ids,
                                                    target_language=payload.target_language,
                                                    max_blocks=max(1, len(ids)))
            translation.warnings.append("当前执行环境没有 PDF 发布存储；已保留片段结果。")
        artifacts = [a for a in (translation.pdf_artifact_id, translation.alignment_artifact_id,
                                  translation.manifest_artifact_id) if a]
        return ToolResult[AlignedTranslation](
            status="ok" if translation.pdf_artifact_id and not translation.warnings else "partial",
            data=translation, artifact_ids=artifacts, warnings=translation.warnings,
        )

    registry = SkillRegistry()
    specifications: list[tuple[str, type[BaseModel], type[BaseModel], Any]] = [
        (QA_SKILL, GroundedQAInput, GroundedAnswer, grounded_qa_runner),
        (SCREEN_SKILL, ScreenInput, ScreeningReport, screen_runner),
        (DEEP_READ_SKILL, DeepReadInput, PaperAnalysis, deep_read_runner),
        (TRANSLATE_SKILL, TranslateInput, AlignedTranslation, translate_runner),
    ]
    if provider is None:
        specifications = []

    if figure is not None:

        def figure_runner(ctx: SkillContext, payload: PlotRequest) -> ToolResult[PlotArtifacts]:
            artifacts = figure(ctx.project_id, payload)
            status = "partial" if artifacts.warnings else "ok"
            return ToolResult[PlotArtifacts](
                status=status,  # type: ignore[arg-type]
                data=artifacts,
                artifact_ids=[
                    item
                    for item in (
                        artifacts.png_artifact_id,
                        artifacts.svg_artifact_id,
                        artifacts.script_artifact_id,
                        artifacts.manifest_artifact_id,
                    )
                    if item
                ],
                warnings=list(artifacts.warnings),
            )

        specifications.append((FIGURE_SKILL, PlotRequest, PlotArtifacts, figure_runner))
    for skill_id, input_model, output_model, runner in specifications:
        bundle = load_skill(skills_dir / SKILL_DIRECTORIES[skill_id])
        if bundle.manifest.id != skill_id:
            raise ValueError(
                f"manifest id {bundle.manifest.id!r} does not match expected {skill_id!r}"
            )
        registry.register(
            bundle.manifest,
            input_model=input_model,
            output_model=output_model,
            runner=runner,
            prompt=bundle.prompt,
        )
    if database is not None and store is not None:
        from paper_assistant.skills.delivery import register_delivery_skills

        delivery = register_delivery_skills(
            registry,
            skills_dir=skills_dir,
            database=database,
            store=store,
            retrieval=retrieval,
            provider=provider,
            documents=documents,
            review_retry_unknown_evidence=review_retry_unknown_evidence,
        )
        logger.info(
            "delivery_skills_registered",
            extra={"event_type": "skills.delivery", "skills": delivery},
        )

    logger.info("builtin_skills_registered", extra={"event_type": "skills.registered"})
    return registry

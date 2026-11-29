"""Value screening of a single paper against a research topic.

Rules (design section 11.1):

* without a research topic there is no relevance rating -- only a general summary
  and reproducibility observations;
* every graded dimension needs evidence; when evidence cannot be found the rating
  is downgraded to ``insufficient_information`` instead of guessing;
* the verdict is a reading suggestion, never an objective quality score.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from paper_assistant.core.logging import get_logger
from paper_assistant.providers.protocols import GenerationBudget, LLMProvider, ModelMessage
from paper_assistant.research.context import build_context, reader_dialogue, research_evidence
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.research import (
    ScreeningDimension,
    ScreeningReport,
    Verdict,
)

logger = get_logger(__name__)

DimensionName = Literal[
    "topic_relevance",
    "problem_clarity",
    "experimental_support",
    "reproducibility",
    "sections_worth_reading",
    "obvious_gaps",
]
Rating = Literal["high", "medium", "low", "insufficient_information"]


class DimensionDraft(Contract):
    name: DimensionName
    rating: Rating
    reason: str = Field(min_length=1, max_length=1000)
    evidence_ids: list[str] = Field(default_factory=list)


class ScreenDraft(Contract):
    summary: str = Field(min_length=1, max_length=4000)
    verdict: Verdict
    dimensions: list[DimensionDraft] = Field(default_factory=list)


class ScreeningService:
    def __init__(self, retrieval: RetrievalService, provider: LLMProvider) -> None:
        self._retrieval = retrieval
        self._provider = provider

    def screen(
        self,
        paper_id: str,
        *,
        project_id: str,
        research_topic: str | None,
        top_k: int = 6,
        research_context: dict[str, Any] | None = None,
    ) -> ScreeningReport:
        query = research_topic or "abstract contributions method results reproducibility"
        if research_context is None:
            context = build_context(self._retrieval.search(query, project_id=project_id, paper_ids=[paper_id], top_k=top_k))
        else:
            context, _ = research_evidence(self._retrieval, query, project_id, [paper_id],
                                          top_k=top_k, token_budget=None, accepted=research_context)
        if context.insufficient:
            return ScreeningReport(
                paper_id=paper_id,
                research_topic=research_topic,
                verdict="insufficient_information",
                summary="未能从该论文中检索到可引用的原文，无法给出带证据的初筛。",
                warnings=context.warnings or ["no evidence retrieved"],
            )

        draft = self._provider.generate_structured(
            [
                ModelMessage.system(
                    "Screen one paper for a reader. Use only the evidence lines. Graded "
                    "ratings (high/medium/low) require at least one evidence id; use "
                    "insufficient_information when the text does not say. Never score the "
                    "paper's objective quality."
                ),
                ModelMessage.user(
                    f"Research topic: {research_topic or '(not provided)'}{reader_dialogue(research_context, query)}\n"
                    f"Evidence:\n{context.prompt_block()}"
                ),
            ],
            ScreenDraft,
            budget=GenerationBudget(max_output_tokens=1500, max_repairs=1),
            schema_name="ScreenDraft",
        )

        valid_ids = set(context.by_id())
        dimensions: list[ScreeningDimension] = []
        warnings = list(context.warnings)
        for draft_dimension in draft.data.dimensions:
            if research_topic is None and draft_dimension.name == "topic_relevance":
                warnings.append("no research topic: topic relevance was not graded")
                continue
            evidence_ids = [item for item in draft_dimension.evidence_ids if item in valid_ids]
            invalid = [item for item in draft_dimension.evidence_ids if item not in valid_ids]
            rating = draft_dimension.rating
            if invalid:
                warnings.append(
                    f"{draft_dimension.name}: ignored unknown evidence ids {invalid[:5]}"
                )
            if rating in {"high", "medium", "low"} and not evidence_ids:
                warnings.append(
                    f"{draft_dimension.name}: downgraded to insufficient_information "
                    "(no valid evidence)"
                )
                rating = "insufficient_information"
            dimensions.append(
                ScreeningDimension(
                    name=draft_dimension.name,
                    rating=rating,
                    reason=draft_dimension.reason,
                    evidence_ids=evidence_ids,
                )
            )

        verdict = draft.data.verdict
        if research_topic is None and verdict == "prioritize":
            warnings.append("verdict downgraded: relevance could not be judged without a topic")
            verdict = "background"

        return ScreeningReport(
            paper_id=paper_id,
            research_topic=research_topic,
            verdict=verdict,
            summary=draft.data.summary,
            dimensions=dimensions,
            evidence=context.evidence,
            warnings=warnings,
            usage=draft.usage.model_dump(),
        )

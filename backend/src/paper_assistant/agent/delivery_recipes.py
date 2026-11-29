"""Controlled plans; execution traverses the formal agent policy and publication guards."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select

from paper_assistant.agent.planner import Planner
from paper_assistant.agent.policy import PlanStep, TaskPlan
from paper_assistant.agent.state import AgentState
from paper_assistant.application import ApplicationRuntime
from paper_assistant.core.config import Settings
from paper_assistant.core.errors import (
    BudgetExceededError,
    CapabilityUnavailableError,
    NotFoundError,
    ValidationFailedError,
)
from paper_assistant.infra.models import Paper
from paper_assistant.schemas.delivery import (
    DeliveryOptions,
    ExportRecipe,
    GraphRecipe,
    ReviewRecipe,
)
from paper_assistant.schemas.runs import CreateRunRequest
from paper_assistant.skills.registry import SkillRegistry

RECIPE_CATALOGUE_VERSION = "delivery-recipes-v1"


def recipe_for(task_type: str, options: dict[str, Any]) -> ReviewRecipe | GraphRecipe | ExportRecipe:
    try:
        recipe = DeliveryOptions.model_validate(options).delivery_recipe
    except ValidationError as exc:
        raise ValidationFailedError("invalid delivery recipe", details={"reason": "invalid_recipe"}) from exc
    if task_type != "delivery." + recipe.kind:
        raise ValidationFailedError("delivery task and recipe kind differ")
    return recipe


@dataclass
class DeliveryRecipePlanner:
    fallback: Planner | None
    max_steps: int = 12
    max_calls: int = 40
    catalogue_version = RECIPE_CATALOGUE_VERSION

    def create_plan(self, state: AgentState, registry: SkillRegistry) -> TaskPlan:
        task = str(state.get("task_type", ""))
        if not task.startswith("delivery."):
            assert self.fallback is not None
            return self.fallback.create_plan(state, registry)
        recipe = recipe_for(task, state.get("options", {}))
        papers = state.get("selected_paper_ids", [])
        if len(set(papers)) != len(papers) or state.get("dataset_ids"):
            raise ValidationFailedError("delivery requires unique explicit papers and no datasets")
        calls = 0
        if isinstance(recipe, ReviewRecipe):
            if not 2 <= len(papers) <= 12:
                raise ValidationFailedError("review requires 2 to 12 selected papers")
            steps = [PlanStep(id="review", skill_id="review.build", input={"topic": recipe.topic, "paper_ids": papers})]
            calls = 8
        elif isinstance(recipe, GraphRecipe):
            if not papers:
                raise ValidationFailedError("graph requires selected papers")
            if len(papers) + 1 > self.max_steps or 2 * len(papers) > self.max_calls or len(papers) > 12:
                raise BudgetExceededError("graph selection exceeds configured step/request allowance")
            steps = [PlanStep(id=f"extract_{i}", skill_id="graph.extract", input={"paper_id": paper}) for i, paper in enumerate(papers)]
            steps.append(PlanStep(id="build_graph", skill_id="graph.build", depends_on=[s.id for s in steps],
                                  input={"papers": [{"$from_step": s.id, "field": "data"} for s in steps]}))
            calls = 2 * len(papers)
        else:
            if papers:
                raise ValidationFailedError("export scope is the exact saved review")
            steps = [PlanStep(id="export", skill_id="report.export", input=recipe.model_dump(exclude={"kind", "version"}))]
        if len(steps) > self.max_steps or calls > self.max_calls:
            raise BudgetExceededError("delivery selection exceeds configured step/request allowance")
        return TaskPlan(goal="Generate selected " + recipe.kind, steps=steps)


def validate_submission(payload: CreateRunRequest, project_id: str, runtime: ApplicationRuntime, settings: Settings) -> None:
    if not payload.task_type.startswith("delivery."):
        return
    planner = DeliveryRecipePlanner(None, settings.max_plan_steps, settings.llm_max_calls)
    plan = planner.create_plan(AgentState(task_type=payload.task_type, options=payload.options,
                                         selected_paper_ids=payload.paper_ids, dataset_ids=payload.dataset_ids), runtime.registry)
    with runtime.database.session() as session:
        owned = set(session.scalars(select(Paper.id).where(Paper.project_id == project_id, Paper.deleted_at.is_(None), Paper.id.in_(payload.paper_ids))))
    if owned != set(payload.paper_ids):
        raise NotFoundError("selected paper is not in this project")
    for step in plan.steps:
        if runtime.registry.try_get(step.skill_id) is None:
            raise CapabilityUnavailableError("delivery skill unavailable", details={"skill_id": step.skill_id})
    if not payload.paper_ids:
        recipe = recipe_for(payload.task_type, payload.options)
        if isinstance(recipe, ExportRecipe):
            from paper_assistant.research.review_selection import select_saved_review
            select_saved_review(project_id, database=runtime.database, documents=runtime.documents,
                                retrieval=runtime.retrieval, review_id=recipe.review_id,
                                review_revision=recipe.review_revision, expected_sha256=recipe.expected_review_sha256)
        return
    versions = runtime.retrieval.allowed_versions(project_id, payload.paper_ids)
    for paper in payload.paper_ids:
        runtime.documents.get_parsed_document(paper)
    active = runtime.index.load_active(project_id).manifest
    if not versions or not set(versions).issubset(set(active.version_ids)):
        raise ValidationFailedError("selected sources require a current index", details={"reason": "index_not_ready"})

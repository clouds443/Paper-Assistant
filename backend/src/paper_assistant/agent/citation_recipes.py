"""Deterministic citation navigation through the ordinary validated Agent pipeline."""
from __future__ import annotations

from dataclasses import dataclass

from paper_assistant.agent.planner import Planner
from paper_assistant.agent.policy import PlanStep, TaskPlan
from paper_assistant.agent.state import AgentState
from paper_assistant.application import ApplicationRuntime
from paper_assistant.citations.access import CitationReadPolicy, build_read_policy
from paper_assistant.core.errors import (
    CapabilityUnavailableError,
    ConflictError,
    ValidationFailedError,
)
from paper_assistant.schemas.citation_tools import CitationNavigationRecipe
from paper_assistant.schemas.runs import CreateRunRequest
from paper_assistant.skills.registry import SkillRegistry


def validate_citation_submission(payload: CreateRunRequest, project_id: str,
                                 runtime: ApplicationRuntime) -> CitationReadPolicy | None:
    if payload.task_type not in {"citation.navigate", "citation.explore"}:
        return None
    if runtime.citations is None:
        raise CapabilityUnavailableError("citation navigation is disabled")
    if not payload.paper_ids:
        raise ValidationFailedError("citation task requires explicit selected source papers")
    if payload.task_type == "citation.explore":
        if runtime.llm is None:
            raise CapabilityUnavailableError("natural citation planning requires a text provider")
        paper_id = payload.paper_ids[0]
        paper = runtime.documents.get_paper(paper_id)
        requested_version = payload.options.get("document_version_id")
        if "document_version_id" in payload.options and (
            not isinstance(requested_version, str) or not requested_version or len(payload.paper_ids) != 1
        ):
            raise ValidationFailedError("请选择一篇论文及其可用版本")
        version = next((v for v in paper.versions if v.status not in {"failed", "deleted"}
                        and (requested_version is None or v.document_version_id == requested_version)), None)
        if version is None:
            raise ConflictError("citation source has no available version", details={"reason": "not_ready"})
        snapshot = runtime.citations.checked_snapshot(project_id, paper_id, version.document_version_id)
        if snapshot is None:
            raise ConflictError("prepare the citation index before planning", details={"reason": "not_ready"})
        recipe = CitationNavigationRecipe.model_validate({
            "version": "1", "paper_id": paper_id,
            "document_version_id": version.document_version_id, "snapshot_id": snapshot.id,
            "follow_mode": payload.options.get("citation_follow_mode", "selected_only"),
            "request": {"operation": "list"},
        })
    else:
        recipe = CitationNavigationRecipe.model_validate(payload.options.get("citation_recipe"))
    if recipe.paper_id not in payload.paper_ids:
        raise ValidationFailedError("citation recipe requires explicit selected source papers")
    runtime.citations.checked_snapshot(project_id, recipe.paper_id,
                                        recipe.document_version_id, recipe.snapshot_id)
    return build_read_policy(runtime.citations, project_id, payload.paper_ids, recipe)


@dataclass
class CitationRecipePlanner:
    fallback: Planner

    def create_plan(self, state: AgentState, registry: SkillRegistry) -> TaskPlan:
        if state.get("task_type") != "citation.navigate":
            return self.fallback.create_plan(state, registry)
        recipe = CitationNavigationRecipe.model_validate(
            state.get("options", {}).get("citation_recipe"))
        return TaskPlan(goal="Read the pinned citation and its paper entry", steps=[
            PlanStep(id="citation", skill_id="paper.citation_chain",
                     input=recipe.model_dump(exclude={"version", "follow_mode"}), timeout_s=30,
                     expected_artifact_types=["citation_chain_json"]),
        ])

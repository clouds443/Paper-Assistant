"""ModelPlanner proposals: two steps, dependency order, artifact hand-off.

The planner only proposes; `validate_plan` decides. These tests keep both halves honest:
a valid two-step plan passes, an invented skill id and a dependency cycle do not.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from paper_assistant.agent.planner import ModelPlanner
from paper_assistant.agent.policy import (
    AgentBudget,
    AgentScope,
    PlanPolicyError,
    PlanStep,
    TaskPlan,
    validate_plan,
)
from paper_assistant.agent.state import initial_state
from paper_assistant.providers.fake import FakeLLMProvider, Fixture
from paper_assistant.schemas.plots import PlotArtifacts
from paper_assistant.skills.builtin import build_builtin_registry
from paper_assistant.skills.registry import SkillRegistry

SKILLS_DIR = Path(__file__).resolve().parents[3] / "skills"


def scope() -> AgentScope:
    return AgentScope(project_id="project-1", paper_ids=("paper-1",), dataset_ids=("dataset-1",))


CAPABILITIES = {
    "plot.render",
    "artifact.write",
    "document.read",
    "retrieval.index",
    "retrieval.search",
    "user.input",
    "llm.text",
    "llm.structured",
}


def two_step_plan() -> dict:
    return {
        "goal": "read then plot",
        "steps": [
            {
                "id": "read_paper",
                "skill_id": "paper.deep_read",
                "input": {"paper_id": "paper-1"},
                "depends_on": [],
                "expected_artifact_types": [],
            },
            {
                "id": "plot_result",
                "skill_id": "figure.python",
                "input": {"dataset_id": "dataset-1"},
                "depends_on": ["read_paper"],
                "expected_artifact_types": ["plot_png"],
            },
        ],
    }


def empty_registry() -> SkillRegistry:
    return SkillRegistry()


def real_registry() -> SkillRegistry:
    return build_builtin_registry(
        skills_dir=SKILLS_DIR,
        retrieval=None,  # type: ignore[arg-type]
        provider=FakeLLMProvider([]),
        documents=None,  # type: ignore[arg-type]
        figure=lambda project_id, request: PlotArtifacts(
            plot_id="plot", dataset_id=request.dataset_id
        ),
    )


def test_plan_order_and_dependencies_are_preserved() -> None:
    plan = TaskPlan.model_validate(two_step_plan())

    validated = validate_plan(
        plan,
        registry=real_registry(),
        scope=scope(),
        capabilities=CAPABILITIES,
        budget=AgentBudget(max_steps=6),
    )

    assert [step.id for step in validated.plan.steps] == ["read_paper", "plot_result"]
    assert validated.plan.steps[1].depends_on == ["read_paper"]
    assert "plot.render" in validated.capabilities


def test_invented_skill_is_rejected() -> None:
    plan = TaskPlan.model_validate(two_step_plan())
    plan.steps[1].skill_id = "paper.invented"

    with pytest.raises(PlanPolicyError) as caught:
        validate_plan(
            plan,
            registry=real_registry(),
            scope=scope(),
            capabilities=CAPABILITIES,
            budget=AgentBudget(max_steps=6),
        )

    assert "SKILL_NOT_REGISTERED" in str(caught.value)


def test_dependency_on_unknown_step_is_rejected() -> None:
    plan = TaskPlan.model_validate(two_step_plan())
    plan.steps[1].depends_on = ["missing_step"]

    with pytest.raises(PlanPolicyError):
        validate_plan(
            plan,
            registry=real_registry(),
            scope=scope(),
            capabilities=CAPABILITIES,
            budget=AgentBudget(max_steps=6),
        )


def test_plan_over_step_budget_is_rejected() -> None:
    plan = TaskPlan.model_validate(two_step_plan())

    with pytest.raises(PlanPolicyError):
        validate_plan(
            plan,
            registry=empty_registry(),
            scope=scope(),
            capabilities=CAPABILITIES,
            budget=AgentBudget(max_steps=1),
        )


def test_model_planner_returns_the_proposed_plan() -> None:
    provider = FakeLLMProvider([Fixture(payload=two_step_plan())])
    planner = ModelPlanner(provider=provider, max_steps=6)

    state = initial_state(task_type="deep_read", message="read then plot")
    plan = planner.create_plan(state, empty_registry())

    assert [step.skill_id for step in plan.steps] == ["paper.deep_read", "figure.python"]
    assert plan.steps[1].depends_on == ["read_paper"]
    assert isinstance(plan.steps[0], PlanStep)


def test_planner_catalogue_exposes_exact_output_data_root_and_schema():
    import json

    provider = FakeLLMProvider([Fixture(payload=two_step_plan())])
    ModelPlanner(provider=provider).create_plan(
        initial_state(task_type="deep_read", message="read"), real_registry()
    )
    request = json.loads(provider.calls[0][1].content)
    skill = next(item for item in request["available_skills"] if item["id"] == "paper.deep_read")
    assert skill["output_data_root"] == "data"
    assert skill["output_model"] == "PaperAnalysis"
    assert "paper_id" in skill["output_schema"]["properties"]
    assert "analysis" not in skill["output_schema"]["properties"]
    assert skill["output_fields"]["types"]["contributions"] == "array"

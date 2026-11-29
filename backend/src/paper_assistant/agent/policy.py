"""Plan contracts and the bounded-autonomy policy.

A model may propose a plan, but only this module decides whether it is allowed to
run. Rejections carry stable codes so tests and the UI can switch on them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import Field

from paper_assistant.agent.binding import validate_bindings
from paper_assistant.core.errors import AppError, ErrorCode
from paper_assistant.schemas.common import Contract
from paper_assistant.skills.registry import SkillRegistry

STEP_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

FORBIDDEN_KEYS = {
    "command",
    "shell",
    "cmd",
    "exec",
    "executable",
    "script_path",
    "python_import",
    "import_path",
    "module_path",
    "file_path",
    "absolute_path",
}
_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")
_FORBIDDEN_VALUE_MARKERS = (
    "$(",
    "&&",
    "||",
    "| ",
    "; rm",
    "rm -rf",
    "subprocess.",
    "os.system",
    "__import__",
)


class PlanPolicyError(AppError):
    code = ErrorCode.PLAN_INVALID
    status_code = 400


class PlanStep(Contract):
    id: str = Field(min_length=1, max_length=32)
    skill_id: str = Field(min_length=3, max_length=64)
    input: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, max_length=12)
    expected_artifact_types: list[str] = Field(default_factory=list, max_length=12)
    timeout_s: int = Field(default=300, ge=1, le=3600)


class TaskPlan(Contract):
    goal: str = Field(min_length=1, max_length=2000)
    steps: list[PlanStep] = Field(default_factory=list, max_length=32)
    estimated_cost: dict[str, int] = Field(default_factory=dict)
    required_inputs: list[str] = Field(default_factory=list, max_length=20)


@dataclass(frozen=True)
class AgentScope:
    project_id: str
    paper_ids: tuple[str, ...] = ()
    dataset_ids: tuple[str, ...] = ()
    citation_paper_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgentBudget:
    max_llm_calls: int | None = 40
    max_steps: int = 12
    max_replans: int = 2
    max_step_attempts: int = 2
    deadline_seconds: int = 900


@dataclass
class ValidatedPlan:
    plan: TaskPlan
    llm_calls: int = 0
    capabilities: set[str] = field(default_factory=set)


def translation_call_limit(payload: dict[str, Any], skill_limit: int, run_limit: int | None) -> int:
    cap = payload.get("max_llm_calls")
    scope = payload.get("scope")
    if type(cap) is not int:
        full_document = isinstance(scope, dict) and scope.get("kind") == "document"
        cap = skill_limit if full_document else 40
    return min(cap, skill_limit) if run_limit is None else min(cap, skill_limit, run_limit)


def full_read_call_limit(payload: dict[str, Any]) -> int | None:
    if payload.get("reading_mode") == "full_document" and payload.get("scope") == {"kind": "document"}:
        return min(80, payload.get("max_llm_calls") or 80)
    return None


def validate_skill_id(skill_id: str, *, registered_ids: set[str]) -> str:
    """Pure check used by the policy and by tests.

    Anything that is not a registered skill id is rejected with
    ``SKILL_NOT_REGISTERED`` -- including shell commands and module paths.
    """
    if skill_id in registered_ids:
        return skill_id
    raise PlanPolicyError(
        f"SKILL_NOT_REGISTERED: {skill_id!r} is not a registered skill",
        details={"skill_id": skill_id[:64], "registered": sorted(registered_ids)[:20]},
    )


def validate_plan(
    plan: TaskPlan,
    *,
    registry: SkillRegistry,
    scope: AgentScope,
    capabilities: set[str],
    budget: AgentBudget,
) -> ValidatedPlan:
    if not plan.steps:
        raise PlanPolicyError("PLAN_EMPTY: the plan contains no steps")
    if len(plan.steps) > budget.max_steps:
        raise PlanPolicyError(
            "PLAN_TOO_LARGE: too many steps",
            details={"steps": len(plan.steps), "max_steps": budget.max_steps},
        )

    ids = [step.id for step in plan.steps]
    if len(set(ids)) != len(ids):
        raise PlanPolicyError("PLAN_DUPLICATE_STEP: step ids must be unique")
    output_models = {
        step.id: registered.output_model
        for step in plan.steps
        if (registered := registry.try_get(step.skill_id)) is not None
    }
    for step in plan.steps:
        if not STEP_ID_PATTERN.match(step.id):
            raise PlanPolicyError(
                "PLAN_INVALID_STEP_ID: step ids must be lowercase identifiers",
                details={"step_id": step.id[:32]},
            )
        binding_problems = validate_bindings(
            step.id,
            step.input,
            step_ids=set(ids),
            depends_on=list(step.depends_on),
            output_models=output_models,
        )
        if binding_problems:
            raise PlanPolicyError(
                "PLAN_BINDING_INVALID: " + binding_problems[0],
                details={"step_id": step.id, "problems": binding_problems[:5]},
            )

    total_calls = 0
    used_capabilities: set[str] = set()
    seen: set[str] = set()

    for step in plan.steps:
        validate_skill_id(step.skill_id, registered_ids=registry.ids())
        skill = registry.get(step.skill_id)

        missing = [
            capability
            for capability in skill.manifest.capabilities
            if capability not in capabilities
        ]
        if missing:
            raise PlanPolicyError(
                "PLAN_CAPABILITY_MISSING: the run does not have a required capability",
                details={"step_id": step.id, "missing": missing},
            )
        used_capabilities.update(skill.manifest.capabilities)

        for dependency in step.depends_on:
            if dependency not in ids:
                raise PlanPolicyError(
                    "PLAN_UNKNOWN_DEPENDENCY: depends_on references a missing step",
                    details={"step_id": step.id, "dependency": dependency[:32]},
                )
            if dependency not in seen:
                raise PlanPolicyError(
                    "PLAN_DEPENDENCY_FORWARD: steps may only depend on earlier steps",
                    details={"step_id": step.id, "dependency": dependency[:32]},
                )
        seen.add(step.id)

        _assert_safe_input(step)

        from paper_assistant.agent.binding import iter_bindings
        from paper_assistant.providers.structured import StructuredOutputError, validate_payload

        # A step whose input contains `from_step` references cannot be schema-checked
        # before execution: the value only exists after the upstream step has run. The
        # resolved payload is validated against the skill schema in `execute()`.
        has_bindings = any(iter_bindings(step.input))
        if not has_bindings:
            try:
                validate_payload(skill.input_model, step.input)
            except StructuredOutputError as exc:
                raise PlanPolicyError(
                    "PLAN_INPUT_INVALID: step input does not match the skill schema",
                    details={"step_id": step.id, "reason": exc.summary[:500]},
                ) from None

        step_calls = skill.manifest.max_model_calls
        if step.skill_id == "paper.translate":
            step_calls = translation_call_limit(step.input, step_calls, budget.max_llm_calls)
        elif step.skill_id == "paper.deep_read":
            step_calls = full_read_call_limit(step.input) or step_calls
        total_calls += step_calls

    _assert_acyclic(plan)

    if budget.max_llm_calls is not None and total_calls > budget.max_llm_calls:
        raise PlanPolicyError(
            "PLAN_BUDGET_EXCEEDED: the plan needs more model calls than the run allows",
            details={"planned": total_calls, "max_llm_calls": budget.max_llm_calls},
        )
    if budget.max_llm_calls is not None and plan.estimated_cost.get("llm_calls", 0) > budget.max_llm_calls:
        raise PlanPolicyError(
            "PLAN_BUDGET_EXCEEDED: estimated cost exceeds the run budget",
            details={"estimated": plan.estimated_cost, "max_llm_calls": budget.max_llm_calls},
        )

    _assert_scope(plan, scope)
    return ValidatedPlan(plan=plan, llm_calls=total_calls, capabilities=used_capabilities)


def _assert_acyclic(plan: TaskPlan) -> None:
    graph = {step.id: list(step.depends_on) for step in plan.steps}
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(node: str, path: list[str]) -> None:
        if node in done:
            return
        if node in visiting:
            raise PlanPolicyError(
                "PLAN_CYCLE: the plan graph contains a cycle",
                details={"cycle": [*path, node]},
            )
        visiting.add(node)
        for dependency in graph.get(node, []):
            visit(dependency, [*path, node])
        visiting.discard(node)
        done.add(node)

    for step_id in graph:
        visit(step_id, [])


def _assert_scope(plan: TaskPlan, scope: AgentScope) -> None:
    for step in plan.steps:
        assert_resource_scope(step.input, scope=scope, step_id=step.id, skill_id=step.skill_id)


def assert_resource_scope(payload: dict[str, Any], *, scope: AgentScope, step_id: str,
                          skill_id: str | None = None) -> None:
    """Check explicit resource selectors, including nested/resolved inputs.

    Empty paper/dataset selections retain project-wide semantics. Binding metadata
    has no resource-selector keys, so unresolved references are naturally ignored.
    Marker keys must never hide sibling selectors in resolved data or user answers.
    """
    paper_ids = set(scope.paper_ids)
    if skill_id == "paper.citation_chain":
        paper_ids.update(scope.citation_paper_ids)
    allowed = {
        "paper_id": paper_ids,
        "paper_ids": paper_ids,
        "target_paper_id": paper_ids,
        "dataset_id": set(scope.dataset_ids),
        "dataset_ids": set(scope.dataset_ids),
    }
    if skill_id == "paper.citation_chain":
        # A target selector may request an access-needed response. The registered
        # citation runner checks its pinned grant before any target body read.
        # Other Skills retain the ordinary resource-selector rejection.
        allowed.pop("target_paper_id")

    def walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                pointer = f"{path}.{key}"
                candidates = item if isinstance(item, list) else [item]
                for candidate in candidates:
                    if not isinstance(candidate, str):
                        continue
                    outside = (key == "project_id" and candidate != scope.project_id) or (
                        key in allowed and bool(allowed[key]) and candidate not in allowed[key]
                    )
                    if outside:
                        raise PlanPolicyError(
                            f"PLAN_SCOPE_VIOLATION: step {step_id!r} {pointer} references "
                            f"{candidate!r} outside the selected resources",
                            details={
                                "step_id": step_id,
                                "field": pointer,
                                "resource_id": candidate,
                            },
                        )
                walk(item, pointer)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")

    walk(payload, "input")


def _assert_safe_input(step: PlanStep) -> None:
    for key, value in _walk(step.input, path=()):
        lowered = key.lower()
        if lowered in FORBIDDEN_KEYS:
            raise PlanPolicyError(
                "PLAN_FORBIDDEN_INPUT: plans may not carry execution instructions",
                details={"step_id": step.id, "key": key[:64]},
            )
        if isinstance(value, str):
            if _DRIVE_PATH.match(value) or value.startswith(("/", "\\")):
                raise PlanPolicyError(
                    "PLAN_FORBIDDEN_INPUT: absolute paths are not accepted",
                    details={"step_id": step.id, "key": key[:64]},
                )
            if any(marker in value for marker in _FORBIDDEN_VALUE_MARKERS):
                raise PlanPolicyError(
                    "PLAN_FORBIDDEN_INPUT: shell-like content is not accepted",
                    details={"step_id": step.id, "key": key[:64]},
                )


def _walk(value: Any, *, path: tuple[str, ...]):  # type: ignore[no-untyped-def]
    if isinstance(value, dict):
        for key, item in value.items():
            yield (str(key), item)
            yield from _walk(item, path=(*path, str(key)))
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item, path=path)


def default_capabilities(*, llm: bool, retrieval: bool) -> set[str]:
    capabilities = {
        "document.read",
        "artifact.write",
        "retrieval.index",
        "user.input",
    }
    if llm:
        capabilities |= {"llm.text", "llm.structured"}
    if retrieval:
        capabilities.add("retrieval.search")
    return capabilities


PlanStatus = Literal["planned", "running", "waiting_input", "succeeded", "partial", "failed"]

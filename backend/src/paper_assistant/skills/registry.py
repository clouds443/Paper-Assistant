"""Build-time skill registry.

Only code that was registered explicitly at build time can ever be executed; a
model can reference a skill id but never a module path, shell command or file.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from paper_assistant.core.errors import AppError, ErrorCode
from paper_assistant.core.logging import get_logger
from paper_assistant.skills.manifest import SkillManifest
from paper_assistant.skills.runner import SkillRunner

logger = get_logger(__name__)


class SkillNotRegisteredError(AppError):
    code = ErrorCode.SKILL_NOT_REGISTERED
    status_code = 400


class SkillRegistrationError(AppError):
    code = ErrorCode.SKILL_NOT_REGISTERED
    status_code=500


@dataclass(frozen=True)
class RegisteredSkill:
    manifest: SkillManifest
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    runner: SkillRunner
    prompt: str = ""

    @property
    def skill_id(self) -> str:
        return self.manifest.id

    @property
    def version(self) -> str:
        return self.manifest.version

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.manifest.id,
            "version": self.manifest.version,
            "description": self.manifest.description,
            "capabilities": list(self.manifest.capabilities),
            "artifacts": list(self.manifest.artifacts),
            "timeout_s": self.manifest.timeout_s,
            "max_model_calls": self.manifest.max_model_calls,
        }


class SkillRegistry:
    def __init__(self) -> None:
        self._skills: dict[str, RegisteredSkill] = {}

    def register(
        self,
        manifest: SkillManifest,
        *,
        input_model: type[BaseModel],
        output_model: type[BaseModel],
        runner: Callable[..., Any],
        prompt: str = "",
    ) -> RegisteredSkill:
        if manifest.id in self._skills:
            raise SkillRegistrationError(
                "skill id is already registered", details={"skill_id": manifest.id}
            )
        skill = RegisteredSkill(
            manifest=manifest,
            input_model=input_model,
            output_model=output_model,
            runner=runner,
            prompt=prompt,
        )
        self._skills[manifest.id] = skill
        return skill

    def get(self, skill_id: str) -> RegisteredSkill:
        skill = self._skills.get(skill_id)
        if skill is None:
            raise SkillNotRegisteredError(
                "skill is not registered in this build",
                details={"skill_id": skill_id[:64]},
            )
        return skill

    def try_get(self, skill_id: str) -> RegisteredSkill | None:
        return self._skills.get(skill_id)

    def ids(self) -> set[str]:
        return set(self._skills)

    def describe_all(self) -> list[dict[str, Any]]:
        return [skill.describe() for skill in self._skills.values()]

    def __len__(self) -> int:
        return len(self._skills)


def build_registry(skills: list[RegisteredSkill] | None = None) -> SkillRegistry:
    registry = SkillRegistry()
    for skill in skills or []:
        registry.register(
            skill.manifest,
            input_model=skill.input_model,
            output_model=skill.output_model,
            runner=skill.runner,
            prompt=skill.prompt,
        )
    return registry

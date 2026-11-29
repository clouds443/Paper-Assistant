"""Skill manifest contract.

A Skill in this project is ``manifest + prompt + input/output schema + runner +
validators + fixtures`` -- not just a Markdown file (design section 10).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator

from paper_assistant.core.config import FULL_TRANSLATION_LIMIT
from paper_assistant.schemas.common import Contract

SKILL_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")

CapabilityName = Literal[
    "resources.lookup",
    "citation.read",
    "llm.text",
    "llm.structured",
    "document.read",
    "document.write",
    "retrieval.search",
    "retrieval.index",
    "artifact.write",
    "plot.render",
    "export.render",
    "user.input",
]


class SkillManifest(Contract):
    """Loaded, validated manifest. Unknown fields are rejected."""

    id: str = Field(min_length=3, max_length=64)
    version: str = Field(default="1.0.0", max_length=32)
    description: str = Field(min_length=1, max_length=500)
    input_schema: str = Field(min_length=1, max_length=64)
    output_schema: str = Field(min_length=1, max_length=64)
    runner: str = Field(min_length=1, max_length=64)
    prompt_file: str = Field(default="prompt.md", max_length=200)
    capabilities: list[CapabilityName] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    timeout_s: int = Field(default=300, ge=1, le=3600)
    max_model_calls: int = Field(default=4, ge=0, le=FULL_TRANSLATION_LIMIT)

    @field_validator("max_model_calls")
    @classmethod
    def _max_model_calls(cls, value: int, info: ValidationInfo) -> int:
        if info.data.get("id") != "paper.translate" and value > 100:
            raise ValueError("max_model_calls exceeds 100 for this skill")
        return value

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not SKILL_ID_PATTERN.match(value):
            raise ValueError(
                "skill id must look like 'namespace.name' with lowercase letters, digits "
                "and underscores"
            )
        return value

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str) -> str:
        if not VERSION_PATTERN.match(value):
            raise ValueError("version must look like 1.0.0")
        return value

    @field_validator("prompt_file")
    @classmethod
    def _check_prompt_file(cls, value: str) -> str:
        if ".." in value or value.startswith(("/", "\\")) or ":" in value:
            raise ValueError("prompt_file must be a relative path inside the skill directory")
        return value

    @field_validator("capabilities")
    @classmethod
    def _dedupe_capabilities(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for item in value:
            if item not in seen:
                seen.add(item)
                ordered.append(item)
        return ordered

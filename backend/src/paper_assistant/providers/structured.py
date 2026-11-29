"""JSON extraction and repair prompts for structured model output.

Kept as pure functions so the tricky parts (code fences, trailing prose, error
reporting) are unit tested without a network call.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ValidationError

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json_object(content: str) -> str:
    """Return the JSON object substring of a model answer.

    Models sometimes wrap JSON in markdown fences or add a sentence before it; we
    extract the outermost object instead of trusting the first/last character.
    """
    text = content.strip()
    fenced = _FENCE.search(text)
    if fenced:
        text = fenced.group(1).strip()

    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("no JSON object found in model output")
    return text[start : end + 1]


def parse_json(content: str) -> Any:
    return json.loads(extract_json_object(content))


MAX_ERROR_SUMMARY = 12


def summarize_validation_error(error: ValidationError) -> str:
    """Compact, deterministic description of what the schema rejected."""
    parts: list[str] = []
    for item in error.errors()[:MAX_ERROR_SUMMARY]:
        location = ".".join(str(part) for part in item.get("loc", ())) or "<root>"
        parts.append(f"{location}: {item.get('msg', 'invalid')}")
    return "; ".join(parts)


class StructuredOutputError(ValueError):
    """Raised when a payload cannot become the requested schema instance.

    ``summary`` is safe to echo back to the model in a repair turn.
    """

    def __init__(self, summary: str, *, extra_fields: list[str] | None = None) -> None:
        self.summary = summary
        self.extra_fields = list(extra_fields or [])
        super().__init__(summary)


MAX_UNKNOWN_FIELDS = 10


def validate_payload(schema: type[BaseModel], payload: Any) -> BaseModel:
    """Validate a decoded payload, rejecting invented fields explicitly.

    Unknown fields are rejected even for schemas whose own configuration ignores
    extras: silently dropping model-invented keys is exactly the failure this
    boundary exists to prevent.
    """
    if isinstance(payload, dict):
        allowed = set(schema.model_fields)
        unknown = sorted(set(payload) - allowed)
        if unknown:
            listed = ", ".join(unknown[:MAX_UNKNOWN_FIELDS])
            raise StructuredOutputError(
                f"unexpected fields not present in {schema.__name__}: {listed}",
                extra_fields=unknown,
            )
    try:
        return schema.model_validate(payload)
    except ValidationError as exc:
        raise StructuredOutputError(summarize_validation_error(exc)) from None


def describe_error(exc: Exception) -> str:
    if isinstance(exc, StructuredOutputError):
        return exc.summary
    return str(exc)[:500]


def build_schema_instruction(schema: type[BaseModel], schema_name: str | None = None) -> str:
    """Describe the expected JSON object without duplicating the model definition.

    The schema is the single source of truth: the instruction is generated from
    ``model_json_schema()`` so prompt and code cannot drift.
    """
    name = schema_name or schema.__name__
    schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False, sort_keys=True)
    return (
        f"Respond with a single JSON object named {name} that validates against this "
        "JSON Schema. Do not add fields that are not described by the schema and do not "
        "wrap the object in markdown fences.\n"
        f"JSON Schema: {schema_json}"
    )


def build_repair_message(error_summary: str) -> str:
    return (
        "The previous answer was rejected because it did not satisfy the schema: "
        f"{error_summary}. Return the corrected JSON object only. Keep every field that "
        "was already valid and do not invent new fields."
    )

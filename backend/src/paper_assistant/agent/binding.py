"""Declarative step input binding.

A step input value may be a reference to an earlier step's outcome::

    {"paper_id": {"$from_step": "deep_read", "field": "data.paper_id"}}

Rules (see docs/design/stage-b-step-persistence-and-binding.md):

* the referenced step must exist in the same plan and be listed in ``depends_on``;
* ``field`` is a closed grammar: ``status``, ``artifact_ids[i]``, ``evidence_ids[i]``,
  ``data`` or ``data.<dotted.path>`` -- no arbitrary Python expressions;
* resolution happens at execution time and its result is what the idempotency key
  hashes, so a changed upstream value cannot silently reuse an old invocation.

The module is pure: it never touches the database; callers pass a lookup function.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from paper_assistant.agent.step_repository import StepRecord
from paper_assistant.schemas.common import ArtifactKind

FROM_STEP_KEY = "$from_step"
FIELD_KEY = "field"
EXPECT_KEY = "expect"

DOTTED = re.compile(r"^[a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)*$")
INDEXED = re.compile(r"^(artifact_ids|evidence_ids)\[(\d+)\]$")
MAX_BINDING_DEPTH = 3


class BindingError(Exception):
    """Raised at execution time when a reference cannot be resolved."""

    def __init__(self, message: str, *, step_id: str, pointer: str) -> None:
        super().__init__(message)
        self.step_id = step_id
        self.pointer = pointer
        self.message = message


@dataclass(frozen=True)
class Binding:
    step: str
    field: str
    expect: str | None
    pointer: str

    def describe(self) -> str:
        return f"{self.pointer}: $from_step={self.step} field={self.field}"


def iter_bindings(value: Any, pointer: str = "input") -> Iterator[Binding]:
    """Yield every reference node in a step input, in document order."""
    if isinstance(value, Mapping):
        if FROM_STEP_KEY in value:
            raw_step = value.get(FROM_STEP_KEY)
            raw_field = value.get(FIELD_KEY, "")
            raw_expect = value.get(EXPECT_KEY)
            yield Binding(
                step=str(raw_step or ""),
                field=str(raw_field or ""),
                expect=str(raw_expect) if raw_expect else None,
                pointer=pointer,
            )
            return
        for key, item in value.items():
            yield from iter_bindings(item, f"{pointer}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from iter_bindings(item, f"{pointer}[{index}]")


def validate_field(field: str) -> str | None:
    """Return an error message when the field grammar is invalid."""
    if field in {"status", "data", "artifact_ids", "evidence_ids"}:
        return None
    if INDEXED.match(field):
        return None
    if field.startswith("data.") and DOTTED.match(field[5:]):
        return None
    return "field must be one of status/data[.path]/artifact_ids[i]/evidence_ids[i]"


def validate_bindings(
    step_id: str,
    step_input: Mapping[str, Any],
    *,
    step_ids: set[str],
    depends_on: list[str],
    output_models: Mapping[str, type[BaseModel]] | None = None,
) -> list[str]:
    """Plan-time validation; returns human-readable problems (empty means valid)."""
    problems: list[str] = []
    for binding in iter_bindings(step_input):
        where = f"step {step_id!r} {binding.pointer}"
        if not binding.step:
            problems.append(f"{where}: $from_step must name an earlier step")
            continue
        if binding.step == step_id:
            problems.append(f"{where}: a step cannot reference itself")
            continue
        if binding.step not in step_ids:
            problems.append(f"{where}: unknown step {binding.step!r}")
            continue
        if binding.step not in depends_on:
            problems.append(
                f"{where}: {binding.step!r} must be listed in depends_on to bind its output"
            )
        problem = validate_field(binding.field)
        if problem is not None:
            problems.append(f"{where}: {problem}")
        elif output_models is not None and binding.step in output_models:
            problem = validate_output_field(binding.field, output_models[binding.step])
            if problem is not None:
                problems.append(f"{where}: upstream {binding.step!r}: {problem}")
    return problems


def validate_output_field(field: str, output_model: type[BaseModel]) -> str | None:
    """Reject paths that cannot exist in the registered serialized data contract.

    Runtime presence/null values and array lengths remain runtime checks. Arbitrary
    dictionary keys and Any remain possible; known model fields are checked now.
    """
    if not field.startswith("data."):
        return None
    schema = output_model.model_json_schema()
    if _schema_has_path(schema, field[5:].split("."), schema):
        return None
    fields = ", ".join(schema.get("properties", {}))
    return (
        f"field {field!r} does not exist in {output_model.__name__} data; "
        f"use 'data' for the whole {output_model.__name__}, or a declared field: {fields}"
    )


def _schema_has_path(schema: dict[str, Any], parts: list[str], root: dict[str, Any]) -> bool:
    if not parts:
        return True
    if "$ref" in schema:
        current: Any = root
        reference = str(schema["$ref"])
        if not reference.startswith("#/"):
            return True  # An external schema is not statically knowable here.
        for key in reference[2:].split("/"):
            current = current.get(key, {})
        return _schema_has_path(current, parts, root)
    for union in ("anyOf", "oneOf", "allOf"):
        if union in schema:
            return any(_schema_has_path(branch, parts, root) for branch in schema[union])
    properties = schema.get("properties", {})
    if parts[0] in properties:
        return _schema_has_path(properties[parts[0]], parts[1:], root)
    extra = schema.get("additionalProperties")
    if isinstance(extra, dict):
        return _schema_has_path(extra, parts[1:], root)
    if extra is True:
        return True
    # Arrays/scalars are not mappings in resolve_value; an unconstrained schema
    # represents Any and cannot be rejected safely before a result exists.
    return not schema or not any(key in schema for key in ("type", "properties", "enum", "const"))


def resolve_value(record: StepRecord | None, field: str, *, step_id: str, pointer: str) -> Any:
    if record is None:
        raise BindingError(
            f"step {step_id!r} has no persisted result to bind", step_id=step_id, pointer=pointer
        )
    if field == "status":
        return record.status
    if field == "artifact_ids":
        return list(record.artifact_ids)
    if field == "evidence_ids":
        return list(record.evidence_ids)
    indexed = INDEXED.match(field)
    if indexed:
        collection = (
            record.artifact_ids if indexed.group(1) == "artifact_ids" else record.evidence_ids
        )
        index = int(indexed.group(2))
        if index >= len(collection):
            raise BindingError(
                f"{field} is out of range for step {step_id!r}",
                step_id=step_id,
                pointer=pointer,
            )
        return collection[index]
    payload = record.result
    if field == "data":
        if payload is None:
            raise BindingError(
                f"step {step_id!r} stored no result payload", step_id=step_id, pointer=pointer
            )
        return payload
    # data.<dotted path>
    current: Any = payload
    for part in field[5:].split("."):
        if not isinstance(current, Mapping) or part not in current:
            raise BindingError(
                f"step {step_id!r} result has no field {field!r}",
                step_id=step_id,
                pointer=pointer,
            )
        current = current[part]
    return current


def resolve_inputs(
    step_input: Mapping[str, Any],
    *,
    lookup: Callable[[str], StepRecord | None],
    kind_lookup: Callable[[str], str | None] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return (resolved input, {pointer: "step_id.result_ref"})."""

    refs: dict[str, str] = {}
    def walk(value: Any, pointer: str, depth: int = 0,
             trail: frozenset[tuple[str,str]] = frozenset()) -> Any:
        if isinstance(value, Mapping):
            if FROM_STEP_KEY in value:
                binding = Binding(
                    step=str(value.get(FROM_STEP_KEY) or ""),
                    field=str(value.get(FIELD_KEY) or ""),
                    expect=str(value.get(EXPECT_KEY)) if value.get(EXPECT_KEY) else None,
                    pointer=pointer,
                )
                problem = validate_field(binding.field)
                if problem is not None:
                    raise BindingError(problem, step_id=binding.step, pointer=pointer)
                marker = (binding.step, binding.field)
                if marker in trail:
                    raise BindingError(
                        f"binding cycle through step {binding.step!r}",
                        step_id=binding.step,
                        pointer=pointer,
                    )
                if depth >= MAX_BINDING_DEPTH:
                    raise BindingError(
                        f"binding chain longer than {MAX_BINDING_DEPTH}",
                        step_id=binding.step,
                        pointer=pointer,
                    )
                record = lookup(binding.step)
                resolved = resolve_value(
                    record, binding.field, step_id=binding.step, pointer=pointer
                )
                if binding.expect is not None and record is not None:
                    if binding.expect == "artifact" and not record.artifact_ids:
                        raise BindingError(
                            f"step {binding.step!r} produced no artifact for {binding.expect!r}",
                            step_id=binding.step,
                            pointer=pointer,
                        )
                    known_kind = binding.expect in {kind.value for kind in ArtifactKind}
                    if known_kind and kind_lookup is not None:
                        kinds = {kind_lookup(artifact_id) for artifact_id in record.artifact_ids}
                        if binding.expect not in kinds:
                            raise BindingError(
                                f"step {binding.step!r} produced {sorted(k for k in kinds if k)} "
                                f"not {binding.expect!r}",
                                step_id=binding.step,
                                pointer=pointer,
                            )
                    if binding.expect == "data" and record.result is None:
                        raise BindingError(
                            f"step {binding.step!r} stored no payload for {binding.expect!r}",
                            step_id=binding.step,
                            pointer=pointer,
                        )
                refs[pointer] = f"{binding.step}.{record.id if record else '-'}"
                # A resolved value may itself be a reference (A -> B -> C); follow it so
                # chained steps do not need an intermediate hop in the plan.
                if isinstance(resolved, Mapping) and FROM_STEP_KEY in resolved:
                    return walk(resolved, pointer, depth + 1, trail | {marker})
                return resolved
            return {key: walk(item, f"{pointer}.{key}", depth, trail) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item, f"{pointer}[{index}]", depth, trail) for index, item in enumerate(value)]
        return value

    return walk(step_input, "input"), refs

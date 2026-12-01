"""Bounded regeneration of reader answers against an immutable source prompt."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, TypeVar

from pydantic import BaseModel, ValidationError

from paper_assistant.core.logging import get_logger
from paper_assistant.jobs.execution_guard import current_execution_guard
from paper_assistant.providers.protocols import (
    GenerationBudget,
    ModelMessage,
    ModelResponse,
    ModelUsage,
    ReaderJSONFormatError,
)
from paper_assistant.providers.request_budget import RequestBudgetExceeded

if TYPE_CHECKING:
    from paper_assistant.providers.deepseek import DeepSeekProvider

T = TypeVar("T", bound=BaseModel)
logger = get_logger(__name__)


def _input_bound(messages: list[ModelMessage]) -> int:
    # Used until there is measured prompt usage. A byte bound is conservative
    # for both Chinese text and the English JSON schema, including framing.
    return 8 + sum(len(m.content.encode("utf-8")) + 8 for m in messages)


def _record(history: list[dict[str, object]], item: dict[str, object]) -> None:
    history.append(item)
    guard = current_execution_guard()
    logger.info(
        "reader_answer_format %s",
        json.dumps(item, ensure_ascii=False),
        extra={
            "event_type": "provider.reader_answer_format",
            "run_id": guard.lease.run_id if guard else None,
        },
    )


def _schema_feedback(exc: ValidationError) -> str:
    # Pydantic's input and validator messages may contain the rejected text.
    errors = []
    for issue in exc.errors(include_input=False)[:5]:
        path = issue["loc"][:-1] if issue["type"] == "extra_forbidden" else issue["loc"]
        location = ".".join(str(part) for part in path) or "answer"
        limits = issue.get("ctx", {})
        bounds = [
            f"{name}={limits[name]}"
            for name in ("max_length", "min_length", "ge", "le")
            if type(limits.get(name)) in (int, float)
        ]
        errors.append(" ".join([f"{location}: {issue['type']}", *bounds]))
    return ", ".join(errors)


def generate_reader_answer(
    provider: DeepSeekProvider,
    original: list[ModelMessage],
    schema: type[T],
    budget: GenerationBudget,
) -> ModelResponse[T]:
    from paper_assistant.providers.deepseek import _request_usage

    diagnostics: list[dict[str, object]] = []
    usage = ModelUsage()
    strategy = "initial"
    messages = original
    input_tokens = _input_bound(messages)
    desired = budget.max_output_tokens
    for attempt in range(1 + min(budget.max_repairs, 1)):
        cap = min(desired, provider.max_output_tokens, provider.context_window - input_tokens)
        item: dict[str, object] = {
            "stage": "recovery" if attempt else "initial",
            "strategy": strategy,
            "recovery_count": attempt,
            "max_output_tokens": max(cap, 0),
            "finish_reason": None,
            "output_tokens": None,
            "error_position": None,
        }
        if cap < 1:
            _record(diagnostics, {**item, "outcome": "context_exhausted"})
            break
        try:
            response = provider._send(messages, budget=replace(budget, max_output_tokens=cap))
        except RequestBudgetExceeded:
            if not diagnostics:
                raise
            _record(diagnostics, {**item, "outcome": "budget_exhausted"})
            break
        known = _request_usage(response)
        usage = usage.plus(
            ModelUsage(
                input_tokens=known.input_tokens or 0,
                output_tokens=known.output_tokens or 0,
                total_tokens=known.total_tokens
                if known.total_tokens is not None
                else (known.input_tokens or 0) + (known.output_tokens or 0),
                llm_calls=1,
            )
        )
        item["output_tokens"] = known.output_tokens
        try:
            envelope = response.json()
        except ValueError:
            envelope = None
        choices = envelope.get("choices") if isinstance(envelope, dict) else None
        choice = (
            choices[0]
            if isinstance(choices, list) and choices and isinstance(choices[0], dict)
            else {}
        )
        reason = choice.get("finish_reason")
        item["finish_reason"] = (
            reason
            if reason in ("stop", "length", "content_filter", "tool_calls", None)
            else "other"
        )
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        field_error = ""
        if not isinstance(content, str):
            field_error = "Answer content is missing."
            classification = "empty_response"
        else:
            try:
                decoded = json.loads(content)
                data = schema.model_validate(decoded, strict=True)
            except json.JSONDecodeError as exc:
                item["error_position"] = exc.pos
                classification = "json_syntax"
                field_error = f"JSON character {exc.pos}: {exc.msg}."
            except ValidationError as exc:
                classification = "schema"
                field_error = _schema_feedback(exc)
            except (ValueError, RecursionError):
                classification = "json_limits"
                field_error = "Keep values and nesting within the supplied JSON schema."
            else:
                if reason != "length":
                    _record(diagnostics, {**item, "outcome": "valid"})
                    return ModelResponse(
                        data=data,
                        provider=provider.provider_name,
                        model=provider.model,
                        usage=usage,
                        request_id=response.headers.get("x-request-id") or envelope.get("id"),
                        finish_reason=item["finish_reason"],
                        attempts=attempt + 1,
                        repaired=bool(attempt),
                        diagnostics=diagnostics,
                    )
                classification = "truncated"
        truncated = reason == "length" or (
            classification == "json_syntax"
            and known.output_tokens is not None
            and known.output_tokens >= cap
        )
        _record(
            diagnostics,
            {
                **item,
                "outcome": "invalid",
                "error_type": "truncated" if truncated else classification,
                "validation": field_error,
            },
        )
        if attempt or not budget.max_repairs:
            break
        input_tokens = (
            known.input_tokens if known.input_tokens is not None else _input_bound(original)
        )
        if truncated:
            strategy = "regenerate_after_length"
            desired = 3000
        else:
            strategy = "correct_fields"
            correction = ModelMessage.user(
                f"Return a fresh complete JSON answer to the original question. "
                f"Correct these format errors: {field_error} Follow the schema and use only supplied references."
            )
            messages = [*original, correction]
            input_tokens += _input_bound([correction])
    raise ReaderJSONFormatError(diagnostics)

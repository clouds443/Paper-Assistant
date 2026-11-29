"""Fixture-driven provider for tests and clearly-labelled demo runs.

Never used to pretend a real analysis happened: the fake is only reachable when
``LLM_PROVIDER=fake`` or a test constructs it explicitly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from paper_assistant.providers.protocols import (
    GenerationBudget,
    ModelMessage,
    ModelResponse,
    ModelUsage,
    OutputValidationError,
    ProviderError,
)
from paper_assistant.providers.request_budget import (
    RequestMetadata,
    RequestOutcome,
    RequestUsage,
    begin_request,
)
from paper_assistant.providers.structured import describe_error, validate_payload

T = TypeVar("T", bound=BaseModel)


@dataclass
class Fixture:
    """One scripted model answer.

    ``payload`` may be a dict (validated and used) or a raw string (parsed as the
    provider would parse real output). ``raises`` lets a test script error paths.
    """

    payload: dict[str, Any] | str | None = None
    raises: ProviderError | None = None
    finish_reason: str = "stop"
    usage: ModelUsage = field(default_factory=lambda: ModelUsage(input_tokens=10, output_tokens=5, total_tokens=15, llm_calls=1))


class FakeLLMProvider:
    provider_name = "fake"
    supports_request_budget = True

    def __init__(self, fixtures: list[Fixture], *, model: str = "fake-model") -> None:
        self._fixtures = list(fixtures)
        self.model = model
        self.calls: list[list[ModelMessage]] = []

    @property
    def remaining(self) -> int:
        return len(self._fixtures)

    def push(self, fixture: Fixture) -> None:
        self._fixtures.append(fixture)

    def generate_structured(
        self,
        messages: list[ModelMessage],
        output_schema: type[T],
        *,
        budget: GenerationBudget,
        schema_name: str | None = None,
    ) -> ModelResponse[T]:
        attempt = begin_request(RequestMetadata(
            provider=self.provider_name, model=self.model, endpoint_host=None, source="fake"
        ))
        self.calls.append(list(messages))
        if not self._fixtures:
            attempt.finish(RequestOutcome(status="failed"))
            raise AssertionError("FakeLLMProvider ran out of fixtures")
        fixture = self._fixtures.pop(0)
        if fixture.raises is not None:
            attempt.finish(RequestOutcome(status="failed"))
            raise fixture.raises

        attempt.finish(RequestOutcome(
            status="returned",
            usage=RequestUsage(
                input_tokens=fixture.usage.input_tokens,
                output_tokens=fixture.usage.output_tokens,
                total_tokens=fixture.usage.total_tokens,
            ),
        ))
        payload = fixture.payload
        raw = json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload
        try:
            parsed = json.loads(payload) if isinstance(payload, str) else payload
            data = validate_payload(output_schema, parsed)
        except (ValueError, ValidationError) as exc:
            raise OutputValidationError(
                "fake provider payload did not satisfy the schema",
                details={
                    "schema": schema_name or output_schema.__name__,
                    "reason": describe_error(exc)[:500],
                },
            ) from None

        return ModelResponse[T](
            data=data,
            usage=fixture.usage,
            provider=self.provider_name,
            model=self.model,
            request_id="fake-request",
            finish_reason=fixture.finish_reason,
            attempts=1,
            repaired=False,
            raw_content=raw,
        )

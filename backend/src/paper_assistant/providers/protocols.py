"""Provider boundary: messages, budgets, structured responses and errors.

Everything that crosses this boundary is a Pydantic contract so that a model
cannot smuggle unknown fields into the application (design section 6.2).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, Literal, Protocol, TypeVar

from pydantic import BaseModel, Field

from paper_assistant.schemas.common import Contract

T = TypeVar("T")
# Structured outputs are always Pydantic models.
OutputT = TypeVar("OutputT", bound=BaseModel)

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True)
class ModelMessage:
    role: Role
    content: str

    @classmethod
    def system(cls, content: str) -> ModelMessage:
        return cls(role="system", content=content)

    @classmethod
    def user(cls, content: str) -> ModelMessage:
        return cls(role="user", content=content)

    @classmethod
    def assistant(cls, content: str) -> ModelMessage:
        return cls(role="assistant", content=content)


@dataclass(frozen=True)
class GenerationBudget:
    max_output_tokens: int = 4096
    timeout_seconds: float = 60.0
    max_attempts: int = 3
    max_repairs: int = 2
    temperature: float = 0.0

    def __post_init__(self) -> None:
        if self.max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.max_repairs < 0:
            raise ValueError("max_repairs must not be negative")


class ModelUsage(Contract):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)

    def plus(self, other: ModelUsage) -> ModelUsage:
        return ModelUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            llm_calls=self.llm_calls + other.llm_calls,
        )


class ModelResponse(Contract, Generic[T]):
    """Validated output plus the provenance needed to audit a run."""

    data: T
    usage: ModelUsage
    provider: str
    model: str
    request_id: str | None = None
    finish_reason: str | None = None
    attempts: int = Field(default=1, ge=1)
    repaired: bool = False
    raw_content: str | None = None
    diagnostics: list[dict[str, object]] = Field(default_factory=list)


class ProviderError(Exception):
    """Base class for provider failures; ``retryable`` drives worker retries."""

    code = "PROVIDER_ERROR"
    retryable = False

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        self.message = message
        self.details = dict(details or {})
        super().__init__(message)


class AuthError(ProviderError):
    code = "MODEL_AUTH_FAILED"
    retryable = False


class RateLimitError(ProviderError):
    code = "MODEL_RATE_LIMITED"
    retryable = True

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message, details=details)
        self.retry_after_seconds = retry_after_seconds


class TransientError(ProviderError):
    code = "MODEL_UNAVAILABLE"
    retryable = True


class UnsupportedCapabilityError(ProviderError):
    code = "CAPABILITY_UNAVAILABLE"
    retryable = False


class OutputValidationError(ProviderError):
    """The model answered, but the payload never satisfied the schema."""

    code = "MODEL_OUTPUT_INVALID"
    retryable = False


class ReaderJSONFormatError(OutputValidationError):
    """A reader answer exhausted the format recovery available to this generation."""

    code = "ANSWER_FORMAT_INVALID"

    def __init__(self, diagnostics: list[dict[str, object]]) -> None:
        self.diagnostics = diagnostics
        super().__init__("reader answer failed format validation", details={"diagnostics": diagnostics})


class LLMProvider(Protocol):
    provider_name: str
    model: str

    def generate_structured(
        self,
        messages: list[ModelMessage],
        output_schema: type[OutputT],
        *,
        budget: GenerationBudget,
        schema_name: str | None = None,
    ) -> ModelResponse[OutputT]: ...


class EmbeddingProviderUnavailable(ProviderError):  # pragma: no cover - reserved
    code = "EMBEDDING_UNAVAILABLE"

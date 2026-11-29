"""Capability detection: configuration plus a real minimal probe.

The design document is explicit that a brand name is not evidence (section 3):
DeepSeek's JSON mode, tool calling, vision and embedding support are separate
capabilities that have to be confirmed before they are used.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from paper_assistant.core.logging import get_logger
from paper_assistant.providers.deepseek import DeepSeekProvider
from paper_assistant.providers.protocols import (
    GenerationBudget,
    ModelMessage,
    ProviderError,
)
from paper_assistant.schemas.common import Contract

logger = get_logger(__name__)


class ProviderCapabilities(Contract):
    text: bool = False
    json_mode: bool = False
    json_schema: bool = False
    tools: bool = False
    vision: bool = False
    context_window: int = 0
    max_output_tokens: int = 0
    source: str = "config"
    notes: list[str] = Field(default_factory=list)

    def require(self, capability: str) -> None:
        if not getattr(self, capability, False):
            raise ProviderError(
                f"capability {capability!r} is not available for this model",
                details={"capability": capability, "notes": self.notes},
            )


class _ProbeEnvelope(BaseModel):
    answer: str


def probe_capabilities(
    provider: DeepSeekProvider,
    *,
    context_window: int,
    max_output_tokens: int,
    configured: dict[str, bool] | None = None,
) -> ProviderCapabilities:
    """Send one tiny request and report what actually worked.

    Never guesses: an unreachable provider yields ``text=False`` with a note, and
    the caller must disable the capability rather than pretend.
    """
    capabilities = ProviderCapabilities(
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        source="probe",
        **(configured or {}),
    )
    try:
        response = provider.generate_structured(
            [ModelMessage.user('Reply with exactly {"answer":"ok"}')],
            _ProbeEnvelope,
            budget=GenerationBudget(max_output_tokens=32, timeout_seconds=30, max_attempts=1),
            schema_name="ProbeEnvelope",
        )
    except ProviderError as exc:
        capabilities.text = False
        capabilities.notes.append(f"probe failed: {exc.code}")
        logger.warning(
            "capability_probe_failed",
            extra={"event_type": "provider.probe", "code": exc.code},
        )
        return capabilities

    capabilities.text = True
    capabilities.json_mode = provider.supports_json_mode is not False
    capabilities.notes.append(
        f"probe used {response.usage.total_tokens} tokens in {response.attempts} attempt(s)"
    )
    logger.info(
        "capability_probe_ok",
        extra={"event_type": "provider.probe", "tokens_in": response.usage.input_tokens},
    )
    return capabilities


def capabilities_from_config(settings: Any) -> ProviderCapabilities:
    """Capabilities deducible from configuration alone (before any probe)."""
    return ProviderCapabilities(
        text=settings.llm_configured,
        json_mode=bool(settings.llm_supports_json_mode),
        json_schema=bool(settings.llm_supports_json_schema),
        tools=bool(settings.llm_supports_tools),
        vision=bool(settings.llm_supports_vision),
        context_window=int(settings.llm_context_window),
        max_output_tokens=int(settings.llm_max_output_tokens),
        source="config",
        notes=[] if settings.llm_configured else ["DEEPSEEK_API_KEY is not configured"],
    )

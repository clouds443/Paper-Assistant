"""Provider construction from settings.

Importing this module must not create a network client or load a model: the
adapter is built only when a caller asks for it.
"""

from __future__ import annotations

from paper_assistant.core.config import Settings
from paper_assistant.core.errors import CapabilityUnavailableError
from paper_assistant.providers.deepseek import DeepSeekProvider
from paper_assistant.providers.fake import FakeLLMProvider
from paper_assistant.providers.protocols import LLMProvider


def build_llm_provider(settings: Settings) -> LLMProvider:
    """Return the configured provider or fail with a clear capability error."""
    if settings.llm_provider == "fake":
        return FakeLLMProvider([])
    if not settings.llm_configured:
        raise CapabilityUnavailableError(
            "DEEPSEEK_API_KEY is not configured; text generation is disabled",
            details={"provider": settings.llm_provider},
        )
    assert settings.deepseek_api_key is not None
    return DeepSeekProvider(
        settings.deepseek_api_key.get_secret_value(),
        base_url=settings.deepseek_base_url,
        model=settings.deepseek_model,
        context_window=settings.llm_context_window,
        max_output_tokens=settings.llm_max_output_tokens,
        supports_json_mode=settings.llm_supports_json_mode,
    )


def llm_available(settings: Settings) -> bool:
    return settings.llm_provider == "fake" or settings.llm_configured

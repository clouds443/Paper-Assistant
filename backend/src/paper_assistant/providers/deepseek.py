"""DeepSeek chat-completions adapter with schema validation and repair.

Design rules (design section 9.4):

* 401/403/model-missing are configuration errors and are never retried blindly;
* 429 and 5xx/timeouts are retried with bounded exponential backoff, honouring
  ``Retry-After``;
* the answer must validate against the caller's Pydantic schema; unknown fields
  are a failure, not something to silently drop;
* at most ``budget.max_repairs`` schema repairs, and every call's usage is summed;
* the API key never appears in an exception message or log line.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ValidationError

from paper_assistant.core.logging import get_logger, scrub_text
from paper_assistant.providers.protocols import (
    AuthError,
    GenerationBudget,
    ModelMessage,
    ModelResponse,
    ModelUsage,
    OutputValidationError,
    RateLimitError,
    TransientError,
    UnsupportedCapabilityError,
)
from paper_assistant.providers.request_budget import (
    RequestMetadata,
    RequestOutcome,
    RequestUsage,
    begin_request,
)
from paper_assistant.providers.structured import (
    build_repair_message,
    build_schema_instruction,
    describe_error,
    parse_json,
    validate_payload,
)

logger = get_logger(__name__)

T = TypeVar("T", bound=BaseModel)

DEFAULT_BASE_URL = "https://api.deepseek.com"
MAX_BACKOFF_SECONDS = 8.0


class DeepSeekProvider:
    provider_name = "deepseek"
    supports_request_budget = True

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        model: str = "deepseek-chat",
        context_window: int = 65_536,
        max_output_tokens: int = 4096,
        supports_json_mode: bool | None = None,
        transport: httpx.BaseTransport | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key or not api_key.strip():
            raise AuthError("DEEPSEEK_API_KEY is empty; text generation is unavailable")
        self._api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.context_window = context_window
        self.max_output_tokens = max_output_tokens
        self.supports_json_mode = supports_json_mode
        self._transport = transport
        self._sleep = sleeper

    # --- HTTP --------------------------------------------------------------
    def _client(self) -> httpx.Client:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        return httpx.Client(
            base_url=self.base_url,
            headers=headers,
            timeout=httpx.Timeout(60.0),
            transport=self._transport,
        )

    def _post_chat(self, payload: dict[str, object], timeout: float) -> httpx.Response:
        attempt = begin_request(RequestMetadata(
            provider=self.provider_name,
            model=self.model,
            endpoint_host=urlsplit(self.base_url).hostname,
            source="http",
        ))
        with self._client() as client:
            try:
                response = client.post("/chat/completions", json=payload, timeout=timeout)
            except BaseException:
                # Transport failures and crash-like exits have no trustworthy
                # usage. Retain the occupied attempt even when callers retry.
                attempt.finish(RequestOutcome(status="unknown"))
                raise
            # Record before client cleanup, choices, JSON content, schema or
            # application validation can fail. Observers never receive bodies.
            attempt.finish(RequestOutcome(
                status="returned" if response.status_code == 200 else "failed",
                usage=_request_usage(response),
                http_status=response.status_code,
            ))
        return response

    # --- public API --------------------------------------------------------
    def generate_structured(
        self,
        messages: list[ModelMessage],
        output_schema: type[T],
        *,
        budget: GenerationBudget,
        schema_name: str | None = None,
    ) -> ModelResponse[T]:
        conversation = list(messages)
        instruction = build_schema_instruction(output_schema, schema_name)
        conversation.insert(0, ModelMessage.system(instruction))

        if schema_name == "ReaderCompactAnswer":
            from paper_assistant.providers.reader_json import generate_reader_answer

            return generate_reader_answer(self, conversation, output_schema, budget)

        usage = ModelUsage()
        repairs = 0
        call_index = 0

        while True:
            call_index += 1
            response = self._send(conversation, budget=budget)

            body = response.json()
            usage = usage.plus(_usage_from(body))
            content = _content_of(body)
            finish_reason = _finish_reason(body)
            request_id = response.headers.get("x-request-id") or body.get("id")

            try:
                parsed = parse_json(content)
                data = validate_payload(output_schema, parsed)
            except (ValueError, ValidationError) as exc:
                summary = describe_error(exc)
                if repairs < budget.max_repairs:
                    repairs += 1
                    conversation.extend(
                        [
                            ModelMessage.assistant(content),
                            ModelMessage.user(build_repair_message(summary)),
                        ]
                    )
                    logger.warning(
                        "model_output_repaired",
                        extra={
                            "event_type": "provider.repair",
                            "error_type": type(exc).__name__,
                        },
                    )
                    continue
                raise OutputValidationError(
                    "model output did not satisfy the schema",
                    details={
                        "schema": schema_name or output_schema.__name__,
                        "reason": summary[:1000],
                        "finish_reason": finish_reason,
                        "attempts": call_index,
                        "repairs": repairs,
                    },
                ) from None

            return ModelResponse[T](
                data=data,
                usage=usage,
                provider=self.provider_name,
                model=self.model,
                request_id=str(request_id) if request_id else None,
                finish_reason=finish_reason,
                attempts=call_index,
                repaired=repairs > 0,
                raw_content=None,
            )

    # --- request/response plumbing -----------------------------------------
    def _send(
        self,
        conversation: list[ModelMessage],
        *,
        budget: GenerationBudget,
    ) -> httpx.Response:
        """Send one request, retrying transient failures with bounded backoff."""
        attempt = 0
        while True:
            payload: dict[str, object] = {
                "model": self.model,
                "messages": [{"role": message.role, "content": message.content} for message in conversation],
                "max_tokens": budget.max_output_tokens,
                "temperature": budget.temperature,
                "stream": False,
            }
            if self.supports_json_mode is not False:
                payload["response_format"] = {"type": "json_object"}

            try:
                response = self._post_chat(payload, timeout=budget.timeout_seconds)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                attempt += 1
                if attempt >= budget.max_attempts:
                    raise TransientError(
                        "model request timed out or the connection failed",
                        details={"attempts": attempt},
                    ) from exc
                self._sleep(_backoff(attempt))
                continue

            if response.status_code == 200:
                return response

            if response.status_code in {401, 403}:
                raise AuthError(
                    "the model provider rejected the API key",
                    details={"status": response.status_code},
                )
            if response.status_code == 429:
                retry_after = _retry_after(response)
                attempt += 1
                if attempt >= budget.max_attempts:
                    raise RateLimitError(
                        "model provider rate limit reached",
                        retry_after_seconds=retry_after,
                        details={"attempts": attempt},
                    )
                self._sleep(retry_after or _backoff(attempt))
                continue
            if response.status_code >= 500:
                attempt += 1
                if attempt >= budget.max_attempts:
                    raise TransientError(
                        "model provider returned a server error",
                        details={"status": response.status_code},
                    )
                self._sleep(_backoff(attempt))
                continue
            if response.status_code in {400, 404, 422}:
                detail = scrub_text(_error_message(response))[:500]
                if "response_format" in detail and self.supports_json_mode is not False:
                    # The model has no JSON mode: fall back once, plainly.
                    self.supports_json_mode = False
                    logger.info("json_mode_unavailable", extra={"event_type": "provider.fallback"})
                    continue
                raise UnsupportedCapabilityError(
                    "the configured model rejected the request",
                    details={"status": response.status_code, "reason": detail},
                )
            raise UnsupportedCapabilityError(
                "unexpected provider response",
                details={"status": response.status_code},
            )


def _request_usage(response: httpx.Response) -> RequestUsage:
    try:
        body = response.json()
    except ValueError:
        return RequestUsage()
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return RequestUsage()

    def known(key: str) -> int | None:
        value = usage.get(key)
        return value if type(value) is int and value >= 0 else None

    return RequestUsage(
        input_tokens=known("prompt_tokens"),
        output_tokens=known("completion_tokens"),
        total_tokens=known("total_tokens"),
    )


def _usage_from(body: dict) -> ModelUsage:  # type: ignore[type-arg]
    usage = body.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    total = int(usage.get("total_tokens") or prompt_tokens + completion_tokens)
    return ModelUsage(
        input_tokens=prompt_tokens,
        output_tokens=completion_tokens,
        total_tokens=total,
        llm_calls=1,
    )


def _content_of(body: dict) -> str:  # type: ignore[type-arg]
    choices = body.get("choices") or []
    if not choices:
        raise OutputValidationError("model response contained no choices")
    message = choices[0].get("message") or {}
    return str(message.get("content") or "")


def _finish_reason(body: dict) -> str | None:  # type: ignore[type-arg]
    choices = body.get("choices") or []
    if not choices:
        return None
    reason = choices[0].get("finish_reason")
    return str(reason) if reason else None


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error)
    return str(body)[:200]


def _backoff(attempt: int) -> float:
    return min(MAX_BACKOFF_SECONDS, float(2 ** max(attempt - 1, 0)))

"""Structured logging with request correlation and secret redaction.

Logs are JSON lines so that a local run can be grepped and later shipped to a
collector without changing call sites. Only identifiers, status, durations,
token counts and error codes belong in logs by default (design section 17).
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import sys
from collections.abc import Mapping
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any

_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
_run_id: ContextVar[str | None] = ContextVar("run_id", default=None)

SECRET_KEY_HINTS = (
    "api_key",
    "apikey",
    "authorization",
    "password",
    "secret",
    "token",
    "credential",
)

_REDACTED = "**********"

# Common provider key shapes, redacted even when they leak into a message.
_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}"),
)

_EXTRA_FIELDS = (
    "code",
    "status_code",
    "run_id",
    "job_id",
    "step_id",
    "skill_id",
    "event_type",
    "duration_ms",
    "error_type",
    "tokens_in",
    "tokens_out",
)


def current_request_id() -> str | None:
    return _request_id.get()


def current_run_id() -> str | None:
    return _run_id.get()


def bind_request_id(request_id: str) -> Token[str | None]:
    return _request_id.set(request_id)


def bind_run_id(run_id: str) -> Token[str | None]:
    return _run_id.set(run_id)


def reset_context(token: Token[str | None]) -> None:
    with contextlib.suppress(ValueError):  # token created in another context
        _request_id.reset(token)


def is_secret_key(key: str) -> bool:
    lowered = key.lower()
    return any(hint in lowered for hint in SECRET_KEY_HINTS)


def redact_secrets(value: Any) -> Any:
    """Recursively mask secret-looking mapping keys and provider key patterns."""
    if isinstance(value, Mapping):
        return {
            key: (_REDACTED if is_secret_key(str(key)) else redact_secrets(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_secrets(item) for item in value)
    if isinstance(value, str):
        return scrub_text(value)
    return value


def scrub_text(text: str) -> str:
    scrubbed = text
    for pattern in _SECRET_PATTERNS:
        scrubbed = pattern.sub(_REDACTED, scrubbed)
    return scrubbed


class SecretRedactionFilter(logging.Filter):
    """Scrub credentials from the rendered message and structured extras."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = scrub_text(record.getMessage())
        record.args = ()
        for field in _EXTRA_FIELDS + tuple(record.__dict__.keys()):
            if field in logging.LogRecord.__dict__ or field in _EXTRA_FIELDS:
                continue
            if is_secret_key(field):
                setattr(record, field, _REDACTED)
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub_text(record.getMessage()),
        }
        request_id = getattr(record, "request_id", None) or current_request_id()
        if request_id:
            payload["request_id"] = request_id
        for field in _EXTRA_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exception"] = scrub_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO", *, stream: Any = None) -> None:
    """Install JSON logging once per process (idempotent)."""
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(SecretRedactionFilter())

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level.upper())

    # Uvicorn installs its own handlers; route them through ours so lines stay JSON.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = list(root.handlers)
        uvicorn_logger.propagate = False
        uvicorn_logger.setLevel(level.upper())


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)

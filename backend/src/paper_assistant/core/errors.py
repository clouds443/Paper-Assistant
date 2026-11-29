"""Domain error contract shared by API, services and workers.

Every client-visible failure uses the envelope:

    {"error": {"code", "message", "details", "request_id", "retryable"}}

Clients switch on ``code``; they never parse human-readable messages.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from paper_assistant.core.logging import current_request_id

logger = logging.getLogger(__name__)


class ErrorCode(StrEnum):
    """Stable error codes (see design document section 13)."""

    # generic transport
    REQUEST_INVALID = "REQUEST_INVALID"
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    # documents
    PDF_INVALID = "PDF_INVALID"
    PDF_TOO_LARGE = "PDF_TOO_LARGE"
    PDF_NEEDS_OCR = "PDF_NEEDS_OCR"
    DOCUMENT_NOT_READY = "DOCUMENT_NOT_READY"
    DUPLICATE_DOCUMENT = "DUPLICATE_DOCUMENT"
    # model / provider
    MODEL_AUTH_FAILED = "MODEL_AUTH_FAILED"
    MODEL_RATE_LIMITED = "MODEL_RATE_LIMITED"
    MODEL_OUTPUT_INVALID = "MODEL_OUTPUT_INVALID"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"
    # evidence / budget
    EVIDENCE_INSUFFICIENT = "EVIDENCE_INSUFFICIENT"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    # jobs / runs
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    RUN_STATE_CONFLICT = "RUN_STATE_CONFLICT"
    LEASE_LOST = "LEASE_LOST"
    RUN_CANCELLED = "RUN_CANCELLED"
    # artifacts
    ARTIFACT_NOT_FOUND = "ARTIFACT_NOT_FOUND"
    ARTIFACT_EXPIRED = "ARTIFACT_EXPIRED"
    STORAGE_PATH_REJECTED = "STORAGE_PATH_REJECTED"
    # skills
    SKILL_NOT_REGISTERED = "SKILL_NOT_REGISTERED"
    PLAN_INVALID = "PLAN_INVALID"


class AppError(Exception):
    """Base class for expected, mapped application failures."""

    code: ErrorCode = ErrorCode.INTERNAL_ERROR
    status_code: int = 400
    retryable: bool = False

    def __init__(
        self,
        message: str | None = None,
        *,
        details: Mapping[str, Any] | None = None,
        code: ErrorCode | None = None,
        status_code: int | None = None,
        retryable: bool | None = None,
    ) -> None:
        self.message = message or self.__class__.__doc__ or self.code.value
        self.details: dict[str, Any] = dict(details or {})
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        if retryable is not None:
            self.retryable = retryable
        super().__init__(self.message)

    def to_payload(self, request_id: str | None = None) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code.value,
                "message": self.message,
                "details": self.details,
                "request_id": request_id or current_request_id() or "-",
                "retryable": self.retryable,
            }
        }

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(code={self.code.value!r}, message={self.message!r})"


class ValidationFailedError(AppError):
    """The request payload is structurally valid but violates a domain rule."""

    code = ErrorCode.REQUEST_INVALID
    status_code = 422


class NotFoundError(AppError):
    """The requested resource does not exist in this project scope."""

    code = ErrorCode.RESOURCE_NOT_FOUND
    status_code = 404


class ConflictError(AppError):
    """The request conflicts with current state."""

    code = ErrorCode.RUN_STATE_CONFLICT
    status_code = 409


class IdempotencyConflictError(ConflictError):
    """The same Idempotency-Key was reused with a different payload."""

    code = ErrorCode.IDEMPOTENCY_CONFLICT


class CapabilityUnavailableError(AppError):
    """A capability is disabled or its provider is not configured."""

    code = ErrorCode.CAPABILITY_UNAVAILABLE
    status_code = 503


class BudgetExceededError(AppError):
    """The task would exceed a configured budget."""

    code = ErrorCode.BUDGET_EXCEEDED
    status_code = 422


def _error_response(
    *,
    status_code: int,
    code: ErrorCode | str,
    message: str,
    details: Mapping[str, Any] | None,
    retryable: bool,
    request: Request | None,
) -> JSONResponse:
    request_id = "-"
    if request is not None:
        request_id = getattr(request.state, "request_id", None) or current_request_id() or "-"
    code_value = code.value if isinstance(code, ErrorCode) else str(code)
    payload = {
        "error": {
            "code": code_value,
            "message": message,
            "details": dict(details or {}),
            "request_id": request_id,
            "retryable": retryable,
        }
    }
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers={"X-Request-ID": request_id},
    )


def install_exception_handlers(app: FastAPI) -> None:
    """Register the unified error envelope on ``app``."""

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error(
                "app_error",
                extra={"code": exc.code.value, "status_code": exc.status_code},
            )
        return _error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details=exc.details,
            retryable=exc.retryable,
            request=request,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return _error_response(
            status_code=422,
            code=ErrorCode.REQUEST_INVALID,
            message="Request payload failed validation.",
            details={"errors": _clean_validation_errors(exc.errors())},
            retryable=False,
            request=request,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_error(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = ErrorCode.INTERNAL_ERROR
        if exc.status_code == 404:
            code = ErrorCode.RESOURCE_NOT_FOUND
        elif exc.status_code == 405:
            code = ErrorCode.METHOD_NOT_ALLOWED
        elif exc.status_code == 422:
            code = ErrorCode.REQUEST_INVALID
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return _error_response(
            status_code=exc.status_code,
            code=code,
            message=detail,
            details={},
            retryable=exc.status_code >= 500,
            request=request,
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_exception", extra={"error_type": type(exc).__name__})
        return _error_response(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="Internal server error.",
            details={"error_type": type(exc).__name__},
            retryable=False,
            request=request,
        )


def _clean_validation_errors(errors: Sequence[Any]) -> list[dict[str, Any]]:
    """Drop non-serialisable validator context from pydantic error details."""
    cleaned: list[dict[str, Any]] = []
    for error in errors:
        cleaned.append(
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": str(error.get("msg", "")),
                "type": str(error.get("type", "")),
            }
        )
    return cleaned

"""FastAPI application factory.

Import-time rules (design section 4):
* no model download, no LangGraph compile, no worker start on import;
* the app is fully described by injected :class:`Settings`.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from paper_assistant import __version__
from paper_assistant.api.router import api_router
from paper_assistant.core.config import Settings
from paper_assistant.core.errors import install_exception_handlers
from paper_assistant.core.logging import (
    bind_request_id,
    configure_logging,
    get_logger,
    reset_context,
)
from paper_assistant.infra.artifact_registry import SqlArtifactRegistry
from paper_assistant.infra.database import Database
from paper_assistant.infra.storage import ArtifactStore

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

logger = get_logger(__name__)

SendCallable = Callable[[Message], Awaitable[None]]


class RequestContextMiddleware:
    """Attach a correlation id, echo it, and log one line per request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _extract_request_id(scope)
        token = bind_request_id(request_id)
        started = time.perf_counter()
        status_holder: dict[str, Any] = {"status": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                header_name = REQUEST_ID_HEADER.lower().encode()
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != header_name
                ]
                headers.append((header_name, request_id.encode()))
                message["headers"] = headers
            await send(message)

        scope.setdefault("state", {})
        scope["state"]["request_id"] = request_id
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.info(
                "request",
                extra={
                    "request_id": request_id,
                    "status_code": status_holder["status"],
                    "duration_ms": duration_ms,
                    "event_type": "http.request",
                },
            )
            reset_context(token)


def _extract_request_id(scope: Scope) -> str:
    raw_headers: list[tuple[bytes, bytes]] = list(scope.get("headers") or [])
    for raw_name, raw_value in raw_headers:
        name = raw_name.decode("latin-1")
        if name.lower() != REQUEST_ID_HEADER.lower():
            continue
        candidate = raw_value.decode("latin-1").strip()
        if _REQUEST_ID_PATTERN.match(candidate):
            return candidate
        break
    return uuid.uuid4().hex


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the API application.

    ``settings`` is injectable so integration tests can point ``DATA_DIR`` at a
    temporary directory without touching the developer's real data.
    """
    app_settings = settings or Settings()
    configure_logging(app_settings.log_level)
    paths = app_settings.ensure_directories()
    database = Database.from_settings(app_settings)
    artifact_registry = SqlArtifactRegistry(database)
    artifact_store = ArtifactStore(paths, artifact_registry)

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        logger.info(
            "app_startup",
            extra={
                "event_type": "app.startup",
                "app_env": app_settings.app_env,
                "data_dir": str(paths.data_dir),
            },
        )
        try:
            yield
        finally:
            database.dispose()
            logger.info("app_shutdown", extra={"event_type": "app.shutdown"})

    app = FastAPI(
        title="Paper Assistant API",
        version=__version__,
        description=(
            "Local-first research paper assistant. Every answer carries artefact "
            "and original-text evidence references."
        ),
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    app.state.paths = paths
    app.state.database = database
    app.state.artifact_registry = artifact_registry
    app.state.artifact_store = artifact_store

    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(app_settings.cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "Idempotency-Key", REQUEST_ID_HEADER],
        expose_headers=[REQUEST_ID_HEADER],
    )

    install_exception_handlers(app)
    app.include_router(api_router, prefix="/api/v1")
    return app


def __getattr__(name: str) -> Any:
    """Lazily build ``paper_assistant.main:app`` for ``uvicorn``.

    Importing this module must not create data directories as a side effect, so
    the ASGI entry point is created on first attribute access.
    """
    if name == "app":
        instance = create_app()
        globals()["app"] = instance
        return instance
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

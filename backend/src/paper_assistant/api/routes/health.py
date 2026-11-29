"""Health endpoints.

``/health/live`` answers "is this process up" and must stay cheap.
``/health/ready`` answers "can this process do its job" and reports each
dependency separately. A missing model key never makes the API unavailable; it
only disables the corresponding capability (design section 13).
"""

from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from paper_assistant.core.config import Settings
from paper_assistant.core.logging import get_logger
from paper_assistant.core.time import SystemClock

router = APIRouter(prefix="/health", tags=["health"])
logger = get_logger(__name__)

CheckStatus = Literal["ok", "error", "unavailable", "not_configured", "not_started"]


class CheckResult(BaseModel):
    status: CheckStatus
    detail: str | None = None
    latency_ms: float | None = None


class LiveResponse(BaseModel):
    status: Literal["ok"] = "ok"


class ReadyResponse(BaseModel):
    status: Literal["ok", "degraded", "unavailable"]
    request_id: str
    checks: dict[str, CheckResult]
    capabilities: dict[str, bool]


def _timed(check: CheckResult, started: float) -> CheckResult:
    check.latency_ms = round((time.perf_counter() - started) * 1000, 2)
    return check


def probe_storage(settings: Settings) -> CheckResult:
    """Prove the data directory is writable, not merely present."""
    started = time.perf_counter()
    data_dir = settings.paths.data_dir
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe_path = data_dir / ".health_probe"
        probe_path.write_text("ok", encoding="utf-8")
        probe_path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning(
            "storage_probe_failed",
            extra={"event_type": "health.storage", "error_type": type(exc).__name__},
        )
        return _timed(
            CheckResult(status="error", detail=f"data directory not writable ({type(exc).__name__})"),
            started,
        )
    return _timed(CheckResult(status="ok", detail=str(data_dir)), started)


def probe_database(request: Request) -> CheckResult:
    """Report the database layer wired on ``app.state`` (added by T02)."""
    started = time.perf_counter()
    database: Any = getattr(request.app.state, "database", None)
    if database is None:
        return _timed(
            CheckResult(status="not_configured", detail="database layer not initialised"),
            started,
        )
    try:
        database.ping()
    except Exception as exc:
        logger.warning(
            "database_probe_failed",
            extra={"event_type": "health.database", "error_type": type(exc).__name__},
        )
        return _timed(
            CheckResult(status="error", detail=f"database unreachable ({type(exc).__name__})"),
            started,
        )
    return _timed(CheckResult(status="ok", detail="sqlite reachable"), started)


def probe_worker(request: Request) -> CheckResult:
    """Report durable-worker liveness from the heartbeat table."""
    started = time.perf_counter()
    status: Any = getattr(request.app.state, "worker_status", None)
    if isinstance(status, CheckResult):
        return _timed(status, started)
    if isinstance(status, dict):
        return _timed(
            CheckResult(status=status.get("status", "ok"), detail=status.get("detail")),
            started,
        )

    database = getattr(request.app.state, "database", None)
    if database is None:
        return _timed(
            CheckResult(status="not_started", detail="no worker heartbeat registered"),
            started,
        )

    from paper_assistant.jobs.heartbeat import worker_readiness

    worker_status, detail = worker_readiness(database, now=SystemClock().now())
    return _timed(CheckResult(status=worker_status, detail=detail), started)  # type: ignore[arg-type]


def _overall_status(checks: dict[str, CheckResult]) -> Literal["ok", "degraded", "unavailable"]:
    if any(check.status == "error" for check in checks.values()):
        return "unavailable"
    if any(check.status != "ok" for check in checks.values()):
        return "degraded"
    return "ok"


@router.get("/live", response_model=LiveResponse, summary="Process liveness")
async def live() -> LiveResponse:
    return LiveResponse()


@router.get("/ready", response_model=ReadyResponse, summary="Dependency readiness")
async def ready(request: Request, response: Response) -> ReadyResponse:
    settings: Settings = request.app.state.settings
    checks = {
        "storage": probe_storage(settings),
        "database": probe_database(request),
        "worker": probe_worker(request),
    }
    overall = _overall_status(checks)
    if overall == "unavailable":
        response.status_code = 503
    return ReadyResponse(
        status=overall,
        request_id=getattr(request.state, "request_id", "-"),
        checks=checks,
        capabilities=settings.capability_flags(),
    )

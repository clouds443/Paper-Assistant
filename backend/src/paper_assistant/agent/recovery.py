"""Checkpoint compatibility for resuming a paused run.

A checkpoint is only usable when the graph version, the skill set and the model
identity still match. Otherwise the run is refused and the caller is told to start
a new run from the old input (design section 9.4).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from paper_assistant.core.errors import AppError, ErrorCode


class IncompatibleCheckpointError(AppError):
    code = ErrorCode.RUN_STATE_CONFLICT
    status_code=409


@dataclass(frozen=True)
class EnvironmentFingerprint:
    graph_version: str
    registry_fingerprint: str
    model_id: str

    def as_dict(self) -> dict[str, str]:
        return {
            "graph_version": self.graph_version,
            "registry_fingerprint": self.registry_fingerprint,
            "model_id": self.model_id,
        }


def ensure_resumable(
    stored: dict[str, Any] | None,
    current: EnvironmentFingerprint,
) -> None:
    """Refuse to resume work produced by a different graph/skill/model build."""
    if not stored:
        raise IncompatibleCheckpointError("checkpoint environment is unavailable; start a new run",
                                          details={"reason": "environment_missing"})
    differences = {
        key: {"stored": stored.get(key), "current": value}
        for key, value in current.as_dict().items()
        if stored.get(key) != value
    }
    if differences:
        raise IncompatibleCheckpointError(
            "checkpoint was produced by a different build; start a new run from the old input",
            details={"differences": differences},
        )

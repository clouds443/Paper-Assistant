"""Run and job contracts shared by API, worker and events."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import ConfigDict, Field

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.delivery import DeliveryOptions
from paper_assistant.schemas.reading_scope import ReadingScope

RunStatus = Literal[
    "queued",
    "running",
    "waiting_input",
    "succeeded",
    "partial",
    "failed",
    "cancelled",
]

RUN_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "partial", "failed", "cancelled"}
)

JobStatus = Literal["queued", "running", "waiting_input", "succeeded", "failed", "cancelled"]
UsageSource = Literal["request_ledger_v1", "legacy_reported", "unavailable"]

EventType = Literal[
    "run.queued",
    "run.started",
    "plan.ready",
    "research.decision",
    "step.started",
    "step.progress",
    "step.failed",
    "tool.finished",
    "evidence.added",
    "artifact.ready",
    "run.waiting_input",
    "run.cancel_requested",
    "run.finished",
    "run.failed",
    "run.cancelled",
]


class RunError(Contract):
    code: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=2000)
    retryable: bool = False


class VerifiedAnswerQuote(Contract):
    # Keep source whitespace so the excerpt matches its exact PDF text span.
    model_config = ConfigDict(str_strip_whitespace=False)
    evidence_id: str
    document_version_id: str
    page: int = Field(ge=1)
    quote: str


class AnswerFormatDiagnostic(Contract):
    stage: str
    strategy: str | None = None
    recovery_count: int | None = None
    max_output_tokens: int | None = None
    finish_reason: str | None = None
    output_tokens: int | None = None
    error_position: int | None = None
    outcome: str | None = None
    error_type: str | None = None
    validation: str | None = None


class ReaderAnswerFormatFailure(Contract):
    run_id: str
    quotes: list[VerifiedAnswerQuote] = Field(max_length=3)
    diagnostics: list[AnswerFormatDiagnostic]


class RunSummary(Contract):
    run_id: str
    project_id: str
    task_type: str
    operation: str
    status: RunStatus
    cancel_requested: bool = False
    parent_run_id: str | None = None
    artifact_ids: list[str] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)
    usage_source: UsageSource = "unavailable"
    usage_scope: Literal["run_all_requests", "legacy", "unavailable"] = "unavailable"
    error: RunError | None = None
    created_at: datetime
    updated_at: datetime


class PendingRunInput(Contract):
    interrupt_id: str
    step_id: str
    attempt: int
    question: str
    input_schema: dict[str, Any] = Field(default_factory=dict)
    checkpoint_id: str | None = None


class AcceptedRunInput(Contract):
    message: str
    paper_ids: list[str] = Field(default_factory=list)
    dataset_ids: list[str] = Field(default_factory=list)
    document_version_id: str | None = None
    scope: ReadingScope | None = None
    delivery_options: DeliveryOptions | None = None


class RunPlanStep(Contract):
    step_id: str
    skill_id: str
    depends_on: list[str] = Field(default_factory=list)


class RunPlan(Contract):
    goal: str
    steps: list[RunPlanStep] = Field(default_factory=list)


class RunOutputStep(Contract):
    status: str | None = None
    result_ref: str | None = None
    artifact_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class RunDetail(RunSummary):
    pending_input: PendingRunInput | None = None
    recovery_unavailable_reason: Literal[
        "pending_input_unavailable", "environment_missing", "checkpoint_unavailable",
    ] | None = None
    accepted_input: AcceptedRunInput | None = None
    plan: RunPlan | None = None
    output_steps: dict[str, RunOutputStep] = Field(default_factory=dict)
    last_event_seq: int = 0


class ResumeRunResponse(RunSummary):
    accepted_interrupt_id: str
    resume_nonce: str


class RunEventOut(Contract):
    run_id: str
    seq: int = Field(ge=1)
    event_type: EventType
    payload: dict[str, object] = Field(default_factory=dict)
    schema_version: str = "1.0"
    timestamp: datetime


class CreateRunRequest(Contract):
    task_type: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=8000)
    paper_ids: list[str] = Field(default_factory=list, max_length=100)
    dataset_ids: list[str] = Field(default_factory=list, max_length=20)
    options: dict[str, object] = Field(default_factory=dict)


class ResumeRunRequest(Contract):
    interrupt_id: str = Field(min_length=1, max_length=64)
    resume_nonce: str = Field(min_length=1, max_length=128)
    answer: dict[str, object] = Field(default_factory=dict)


class CancelRunRequest(Contract):
    reason: str | None = Field(default=None, max_length=500)


class RunStepSummary(Contract):
    """One persisted step attempt (see docs/design/stage-b-step-persistence-and-binding.md)."""

    id: str
    run_id: str
    step_id: str
    attempt: int
    seq: int
    skill_id: str
    status: str
    artifact_ids: list[str] = Field(default_factory=list)
    result_ref: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    usage_source: UsageSource = "unavailable"
    usage_scope: Literal["step_attempt_requests", "legacy", "unavailable"] = "unavailable"
    evidence_count: int = 0
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    elapsed_ms: int | None = None


class RunStepDetail(RunStepSummary):
    input: dict[str, Any] = Field(default_factory=dict)
    input_refs: dict[str, str] = Field(default_factory=dict)
    result: Any = None
    evidence_ids: list[str] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)
    error_message: str | None = None

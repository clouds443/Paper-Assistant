"""ORM models for the durable fact store.

Only facts and index metadata live here. Parsed text, artefacts and vectors live
on disk / in FAISS and are referenced by key (design section 6.1).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from paper_assistant.core.time import utcnow
from paper_assistant.infra.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Project(Base, TimestampMixin):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    research_topic: Mapped[str | None] = mapped_column(Text, nullable=True)


class Paper(Base, TimestampMixin):
    __tablename__ = "papers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False, default="Untitled")
    authors_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    doi: Mapped[str | None] = mapped_column(String(200), nullable=True)
    arxiv_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="upload")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_papers_project", "project_id"),)


class DocumentVersion(Base, TimestampMixin):
    __tablename__ = "document_versions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    paper_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    )
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    file_key: Mapped[str] = mapped_column(String(500), nullable=False)
    parser_version: Mapped[str] = mapped_column(String(64), nullable=False, default="unparsed")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="uploaded")
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quality_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Artefact ids resolved through ArtifactStore; never raw filesystem paths.
    parsed_artifact_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    last_ingestion_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    __table_args__ = (
        UniqueConstraint("paper_id", "sha256", "parser_version", name="uq_document_versions_paper_sha_parser"),
        Index("ix_document_versions_paper", "paper_id"),
    )


class Artifact(Base, TimestampMixin):
    __tablename__ = "artifacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    relative_key: Mapped[str] = mapped_column(String(500), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    mime: Mapped[str] = mapped_column(String(120), nullable=False, default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    provenance_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("project_id", "relative_key", name="uq_artifacts_project_key"),
        Index("ix_artifacts_project", "project_id"),
        Index("ix_artifacts_sha", "sha256"),
    )


class Run(Base, TimestampMixin):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    parent_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    request_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    plan_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    budget_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_snapshot_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_refs_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("project_id", "operation", "idempotency_key", name="uq_runs_idempotency"),
        Index("ix_runs_project", "project_id"),
        Index("ix_runs_status", "status"),
    )


class RunStep(Base, TimestampMixin):
    """One execution attempt of one plan step.

    ``tool_invocations`` answers "was this step already executed"; this table answers
    "what did it produce" and is the read model behind ``GET /runs/{id}/steps``.
    """

    __tablename__ = "run_steps"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[str] = mapped_column(String(36), nullable=False)
    step_id: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skill_id: Mapped[str] = mapped_column(String(64), nullable=False)
    skill_version: Mapped[str] = mapped_column(String(32), nullable=False)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    input_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # Provenance of ``$from_step`` bindings: {"input.paper_ids[0]": "step-id.row-id"}.
    # Kept for audit ("where did this argument come from"); not used for execution.
    input_refs_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    result_artifact_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    artifact_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    evidence_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    warnings_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    usage_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("run_id", "step_id", "attempt", name="uq_run_steps_attempt"),
        Index("ix_run_steps_run_seq", "run_id", "seq"),
    )


class Job(Base, TimestampMixin):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    lease_owner: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fencing_token: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("run_id", name="uq_jobs_run"),
        Index("ix_jobs_status_lease", "status", "lease_until"),
    )


class ToolInvocation(Base, TimestampMixin):
    __tablename__ = "tool_invocations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
    )
    step_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_version: Mapped[str] = mapped_column(String(32), nullable=False)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="started")
    result_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_tool_invocations_idempotency"),
        Index("ix_tool_invocations_run", "run_id", "step_id"),
    )


class RunEvent(Base):
    __tablename__ = "run_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False, default="1.0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_run_events_run_seq"),
        Index("ix_run_events_run", "run_id", "seq"),
    )


class Chunk(Base):
    """Vector/FTS index rows keep provenance back to the original blocks."""

    __tablename__ = "chunks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    index_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    document_version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("document_versions.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    section_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    block_refs_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunker_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0")
    embedding_model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    embedding_dim: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quality_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "index_id",
            "document_version_id",
            "chunk_index",
            name="uq_chunks_index_version_chunk",
        ),
        Index("ix_chunks_version", "document_version_id"),
        Index("ix_chunks_index", "index_id"),
    )


class WorkerHeartbeat(Base):
    """Liveness of a worker process, read by ``/health/ready``."""

    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="idle")
    current_job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class RequestBudget(Base, TimestampMixin):
    """Canonical run allowance, including runs that have made no requests."""

    __tablename__ = "request_budgets"

    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    request_limit: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (CheckConstraint("request_limit >= 0", name="ck_request_budget_limit"),)


class StepRequestBudget(Base, TimestampMixin):
    """One shared allowance across every durable attempt of a logical step."""

    __tablename__ = "step_request_budgets"

    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("request_budgets.run_id", ondelete="CASCADE"), primary_key=True
    )
    step_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    request_limit: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (CheckConstraint("request_limit >= 0", name="ck_step_request_budget_limit"),)


class ProviderRequest(Base, TimestampMixin):
    """An occupied dispatch slot; contains no prompts, response bodies or secrets."""

    __tablename__ = "provider_requests"

    request_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("request_budgets.run_id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    phase: Mapped[str] = mapped_column(String(8), nullable=False)
    step_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    step_attempt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    endpoint_hostname: Mapped[str | None] = mapped_column(String(253), nullable=True)
    source: Mapped[str] = mapped_column(String(4), nullable=False)
    outcome: Mapped[str] = mapped_column(String(8), nullable=False, default="reserved")
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_provider_requests_run_seq"),
        Index("ix_provider_requests_step", "run_id", "step_id"),
        CheckConstraint(
            "(phase = 'planner' AND step_id IS NULL AND step_attempt IS NULL) OR "
            "(phase = 'step' AND step_id IS NOT NULL AND step_attempt IS NOT NULL AND step_attempt >= 1)",
            name="ck_provider_request_scope",
        ),
        CheckConstraint("seq >= 1", name="ck_provider_request_seq"),
        CheckConstraint("source IN ('http', 'fake')", name="ck_provider_request_source"),
        CheckConstraint(
            "outcome IN ('reserved', 'returned', 'failed', 'unknown')",
            name="ck_provider_request_outcome",
        ),
        CheckConstraint("input_tokens >= 0", name="ck_provider_request_input_tokens"),
        CheckConstraint("output_tokens >= 0", name="ck_provider_request_output_tokens"),
        CheckConstraint("total_tokens >= 0", name="ck_provider_request_total_tokens"),
        CheckConstraint("status_code BETWEEN 100 AND 599", name="ck_provider_request_status_code"),
    )


__all__ = [
    "Artifact",
    "Base",
    "Chunk",
    "DocumentVersion",
    "Job",
    "Paper",
    "Project",
    "ProviderRequest",
    "RequestBudget",
    "Run",
    "RunEvent",
    "StepRequestBudget",
    "ToolInvocation",
    "WorkerHeartbeat",
    "utcnow",
]

# Register citation tables alongside the durable fact-store metadata.
from paper_assistant.infra import citation_models as citation_models  # noqa: E402


class FullReadCheckpoint(Base):
    """Frozen source ranges and last committed findings for one authorized reading task."""
    __tablename__ = "full_read_checkpoints"
    run_id: Mapped[str] = mapped_column(String(36),ForeignKey("runs.id",ondelete="CASCADE"),primary_key=True)
    paper_id: Mapped[str] = mapped_column(String(64),nullable=False)
    document_version_id: Mapped[str] = mapped_column(String(64),nullable=False)
    manifest_json: Mapped[str] = mapped_column(Text,nullable=False)
    state_json: Mapped[str] = mapped_column(Text,nullable=False)
    coverage_json: Mapped[str] = mapped_column(Text,nullable=False)
    generation: Mapped[int] = mapped_column(Integer,nullable=False,default=0)
    __table_args__ = (Index("ix_full_read_paper_version","paper_id","document_version_id"),)

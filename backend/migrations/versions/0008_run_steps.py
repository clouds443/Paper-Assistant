"""run_steps: persisted per-step execution results

Revision ID: 0008_run_steps
Revises: 0007_datasets
Create Date: 2026-10-21

Why: ``tool_invocations`` only records *whether* a step ran. The read model for
"what did step X produce" lives in LangGraph state, which is not queryable. This table
stores one row per attempt, with the result payload as an artifact reference (or inline
JSON when the caller has no artifact store).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_run_steps"
down_revision: str | None = "0007_datasets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "run_steps",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(length=36),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("step_id", sa.String(length=32), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("skill_id", sa.String(length=64), nullable=False),
        sa.Column("skill_version", sa.String(length=32), nullable=False),
        sa.Column("args_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("input_json", sa.Text(), nullable=False),
        sa.Column("result_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("artifact_ids_json", sa.Text(), nullable=False),
        sa.Column("evidence_ids_json", sa.Text(), nullable=False),
        sa.Column("warnings_json", sa.Text(), nullable=False),
        sa.Column("usage_json", sa.Text(), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("run_id", "step_id", "attempt", name="uq_run_steps_attempt"),
    )
    op.create_index("ix_run_steps_run_seq", "run_steps", ["run_id", "seq"])


def downgrade() -> None:
    op.drop_index("ix_run_steps_run_seq", table_name="run_steps")
    op.drop_table("run_steps")

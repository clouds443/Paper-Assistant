"""Durable provider request reservations and canonical allowances.

Revision ID: 0010_request_ledger
Revises: 0009_run_step_input_refs
"""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision = "0010_request_ledger"
down_revision = "0009_run_step_input_refs"
branch_labels = None
depends_on = None


def _timestamps() -> list[sa.Column[datetime]]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "request_budgets",
        sa.Column("run_id", sa.String(36), sa.ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("request_limit", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("request_limit >= 0", name="ck_request_budget_limit"),
    )
    op.create_table(
        "step_request_budgets",
        sa.Column("run_id", sa.String(36), sa.ForeignKey("request_budgets.run_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("step_id", sa.String(32), primary_key=True),
        sa.Column("request_limit", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("request_limit >= 0", name="ck_step_request_budget_limit"),
    )
    op.create_table(
        "provider_requests",
        sa.Column("request_id", sa.String(128), primary_key=True),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("request_budgets.run_id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("phase", sa.String(8), nullable=False),
        sa.Column("step_id", sa.String(32), nullable=True),
        sa.Column("step_attempt", sa.Integer(), nullable=True),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("endpoint_hostname", sa.String(253), nullable=True),
        sa.Column("source", sa.String(4), nullable=False),
        sa.Column("outcome", sa.String(8), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("status_code", sa.Integer(), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("run_id", "seq", name="uq_provider_requests_run_seq"),
        sa.CheckConstraint(
            "(phase = 'planner' AND step_id IS NULL AND step_attempt IS NULL) OR "
            "(phase = 'step' AND step_id IS NOT NULL AND step_attempt IS NOT NULL AND step_attempt >= 1)",
            name="ck_provider_request_scope",
        ),
        sa.CheckConstraint("seq >= 1", name="ck_provider_request_seq"),
        sa.CheckConstraint("source IN ('http', 'fake')", name="ck_provider_request_source"),
        sa.CheckConstraint("outcome IN ('reserved', 'returned', 'failed', 'unknown')", name="ck_provider_request_outcome"),
        sa.CheckConstraint("input_tokens >= 0", name="ck_provider_request_input_tokens"),
        sa.CheckConstraint("output_tokens >= 0", name="ck_provider_request_output_tokens"),
        sa.CheckConstraint("total_tokens >= 0", name="ck_provider_request_total_tokens"),
        sa.CheckConstraint("status_code BETWEEN 100 AND 599", name="ck_provider_request_status_code"),
    )
    op.create_index("ix_provider_requests_step", "provider_requests", ["run_id", "step_id"])


def downgrade() -> None:
    op.drop_index("ix_provider_requests_step", table_name="provider_requests")
    op.drop_table("provider_requests")
    op.drop_table("step_request_budgets")
    op.drop_table("request_budgets")

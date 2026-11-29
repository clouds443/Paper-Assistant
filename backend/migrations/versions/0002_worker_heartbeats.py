"""worker heartbeats

Revision ID: 0002_worker_heartbeats
Revises: 0001_initial
Create Date: 2026-10-21

Readiness has to distinguish "no worker was ever started" from "a worker crashed",
so each worker upserts one row.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_worker_heartbeats"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=120), primary_key=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="idle"),
        sa.Column("current_job_id", sa.String(length=36), nullable=True),
        sa.Column("version", sa.String(length=32), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("worker_heartbeats")

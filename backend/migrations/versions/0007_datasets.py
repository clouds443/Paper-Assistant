"""datasets table

Revision ID: 0007_datasets
Revises: 0006_reviews_and_graph
Create Date: 2026-10-21

Datasets keep an immutable JSON artifact (rows + inferred schema) plus this row so
plots can be reproduced from a recorded hash and schema.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_datasets"
down_revision: str | None = "0006_reviews_and_graph"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "datasets",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(length=36),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("source_kind", sa.String(length=32), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("artifact_id", sa.String(length=36), nullable=False),
        sa.Column("schema_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_datasets_project", "datasets", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_datasets_project", table_name="datasets")
    op.drop_table("datasets")

"""document version ingestion fields

Revision ID: 0003_document_ingestion
Revises: 0002_worker_heartbeats
Create Date: 2026-10-21

T04 needs to point a document version at its parsed artefact and at the run that
produced it, so duplicate uploads can answer with the existing ingestion run
instead of silently starting another one.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_document_ingestion"
down_revision: str | None = "0002_worker_heartbeats"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("document_versions") as batch:
        batch.add_column(sa.Column("parsed_artifact_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("last_ingestion_run_id", sa.String(length=36), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("document_versions") as batch:
        batch.drop_column("last_ingestion_run_id")
        batch.drop_column("parsed_artifact_id")

"""index-scoped chunks

Revision ID: 0005_chunk_index_id
Revises: 0004_chunk_fts
Create Date: 2026-10-21

``chunks.index_id`` lets several index builds coexist: publishing a new manifest
switches the pointer, while the previous snapshot's chunks stay resolvable until
they are garbage collected. That is what makes "publication failed mid-flight"
safe. The uniqueness rule moves from (version, chunk_index) to
(index, version, chunk_index) because a rebuild reuses the same chunk indexes.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_chunk_index_id"
down_revision: str | None = "0004_chunk_fts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("chunks") as batch:
        batch.add_column(sa.Column("index_id", sa.String(length=36), nullable=True))
        batch.create_index("ix_chunks_index", ["index_id"])
        batch.drop_constraint("uq_chunks_version_index", type_="unique")
        batch.create_unique_constraint(
            "uq_chunks_index_version_chunk",
            ["index_id", "document_version_id", "chunk_index"],
        )


def downgrade() -> None:
    with op.batch_alter_table("chunks") as batch:
        batch.drop_constraint("uq_chunks_index_version_chunk", type_="unique")
        batch.create_unique_constraint(
            "uq_chunks_version_index", ["document_version_id", "chunk_index"]
        )
        batch.drop_index("ix_chunks_index")
        batch.drop_column("index_id")

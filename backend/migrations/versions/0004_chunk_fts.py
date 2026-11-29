"""full-text lexical index

Revision ID: 0004_chunk_fts
Revises: 0003_document_ingestion
Create Date: 2026-10-21

FTS5 virtual table for BM25 keyword retrieval. Chinese text is stored as CJK
unigrams and bigrams (see ``retrieval/lexical.py``) because unicode61 does not
segment Chinese words. Rows are scoped by ``index_id`` so a published snapshot
never mixes with an in-progress rebuild.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_chunk_fts"
down_revision: str | None = "0003_document_ingestion"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(
            chunk_id UNINDEXED,
            document_version_id UNINDEXED,
            project_id UNINDEXED,
            index_id UNINDEXED,
            tokens,
            tokenize = 'unicode61 remove_diacritics 0'
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS chunk_fts")

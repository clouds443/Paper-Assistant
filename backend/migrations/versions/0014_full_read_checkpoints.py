"""Full-document manifests and verified progress, keyed by the original run."""

import sqlalchemy as sa
from alembic import op

revision = "0014_full_read_checkpoints"
down_revision = "0013_document_parser_revision"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "full_read_checkpoints",
        sa.Column(
            "run_id", sa.String(36), sa.ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("paper_id", sa.String(64), nullable=False),
        sa.Column("document_version_id", sa.String(64), nullable=False),
        sa.Column("manifest_json", sa.Text, nullable=False),
        sa.Column("state_json", sa.Text, nullable=False),
        sa.Column("coverage_json", sa.Text, nullable=False),
        sa.Column("generation", sa.Integer, nullable=False),
    )
    op.create_index(
        "ix_full_read_paper_version", "full_read_checkpoints", ["paper_id", "document_version_id"]
    )


def downgrade():
    op.drop_table("full_read_checkpoints")

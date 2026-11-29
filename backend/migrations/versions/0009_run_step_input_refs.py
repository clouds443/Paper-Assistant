"""run_steps.input_refs_json: persist where bound inputs came from

Revision ID: 0009_run_step_input_refs
Revises: 0008_run_steps
Create Date: 2026-10-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_run_step_input_refs"
down_revision = "0008_run_steps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("run_steps") as batch:
        batch.add_column(
            sa.Column("input_refs_json", sa.Text(), nullable=False, server_default="{}")
        )


def downgrade() -> None:
    with op.batch_alter_table("run_steps") as batch:
        batch.drop_column("input_refs_json")

"""One match fact per project/reference, preserving legacy facts in audit records.

Conflicting human decisions require review. Downgrade removes the uniqueness
index; merged facts stay losslessly archived rather than recreating duplicates.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0012_citation_match_identity"
down_revision = "0011_citation_navigation"
branch_labels = None
depends_on = None

INDEX = "uq_reference_matches_project_reference"


def upgrade() -> None:
    connection = op.get_bind()
    groups = (
        connection.execute(
            sa.text(
                "SELECT project_id, reference_entry_id FROM reference_matches "
                "GROUP BY project_id, reference_entry_id HAVING COUNT(*) > 1"
            )
        )
        .mappings()
        .all()
    )
    metadata = sa.MetaData()
    matches = sa.Table("reference_matches", metadata, autoload_with=connection)
    overrides = sa.Table("citation_overrides", metadata, autoload_with=connection)
    for group in groups:
        rows = [
            dict(row)
            for row in connection.execute(
                sa.select(matches)
                .where(
                    matches.c.project_id == group["project_id"],
                    matches.c.reference_entry_id == group["reference_entry_id"],
                )
                .order_by(matches.c.id)
            ).mappings()
        ]
        canonical = rows[0]
        human = [
            r
            for r in rows
            if r["match_method"] in {"manual", "manual_rejected", "manual_pending_review"}
        ]
        signatures = {(r["target_paper_id"], r["match_status"], r["match_method"]) for r in human}
        conflict = len(signatures) > 1 or any(
            r["match_method"] == "manual_pending_review" for r in human
        )
        chosen = max(human or rows, key=lambda r: (r["revision"], r["id"]))
        values = {
            key: value
            for key, value in chosen.items()
            if key not in {"id", "reference_entry_id", "project_id"}
        }
        if conflict:
            values.update(
                target_paper_id=None,
                match_status="ambiguous",
                match_method="manual_pending_review",
                library_revision=0,
                match_evidence_json=json.dumps(
                    {
                        "reason": "conflicting_legacy_human_decisions",
                        "legacy_match_ids": [r["id"] for r in rows],
                    }
                ),
            )
        reference = (
            connection.execute(
                sa.text("SELECT snapshot_id, raw_text FROM reference_entries WHERE id=:id"),
                {"id": group["reference_entry_id"]},
            )
            .mappings()
            .one()
        )
        fingerprint = hashlib.sha256(reference["raw_text"].encode("utf-8")).hexdigest()
        for row in rows:
            # Archive the canonical row too: its automatic or human fields may
            # be replaced while consolidating a conflicting set.
            connection.execute(
                overrides.insert().values(
                    id=str(uuid.uuid4()),
                    snapshot_id=reference["snapshot_id"],
                    reference_entry_id=group["reference_entry_id"],
                    reference_match_id=canonical["id"],
                    correction_kind="match",
                    before_json=json.dumps(row, ensure_ascii=False),
                    after_json=json.dumps(
                        {
                            "migration": revision,
                            "canonical_match_id": canonical["id"],
                            "requires_review": conflict,
                        }
                    ),
                    revision=row["revision"],
                    source_fingerprint=fingerprint,
                    status="needs_review" if conflict else "active",
                    created_at=datetime.now(UTC),
                )
            )
            if row["id"] != canonical["id"]:
                connection.execute(
                    overrides.update()
                    .where(overrides.c.reference_match_id == row["id"])
                    .values(reference_match_id=canonical["id"])
                )
                connection.execute(matches.delete().where(matches.c.id == row["id"]))
        connection.execute(matches.update().where(matches.c.id == canonical["id"]).values(**values))
    op.create_index(INDEX, "reference_matches", ["project_id", "reference_entry_id"], unique=True)


def downgrade() -> None:
    op.drop_index(INDEX, table_name="reference_matches")

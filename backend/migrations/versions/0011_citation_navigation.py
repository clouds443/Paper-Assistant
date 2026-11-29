"""Citation navigation snapshots and explicit publication. Frozen schema."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011_citation_navigation"
down_revision = "0010_request_ledger"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.create_table('citation_snapshots',
        sa.Column('id', sa.String(36), primary_key=True, nullable=False),
        sa.Column('project_id', sa.String(36), sa.ForeignKey('projects.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('paper_id', sa.String(36), sa.ForeignKey('papers.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('document_version_id', sa.String(36), sa.ForeignKey('document_versions.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('parsed_artifact_id', sa.String(36), sa.ForeignKey('artifacts.id', ondelete=None), primary_key=False, nullable=False),
        sa.Column('parsed_artifact_sha256', sa.String(64), primary_key=False, nullable=False),
        sa.Column('extractor_version', sa.String(64), primary_key=False, nullable=False),
        sa.Column('configuration_hash', sa.String(64), primary_key=False, nullable=False),
        sa.Column('status', sa.String(24), primary_key=False, nullable=False),
        sa.Column('diagnostics_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
    )
    op.create_index('ix_citation_snapshots_version_created', 'citation_snapshots', ['document_version_id', 'created_at'])
    op.create_table('citation_document_states',
        sa.Column('document_version_id', sa.String(36), sa.ForeignKey('document_versions.id', ondelete='CASCADE'), primary_key=True, nullable=False),
        sa.Column('active_snapshot_id', sa.String(36), sa.ForeignKey('citation_snapshots.id', ondelete=None), primary_key=False, nullable=True),
        sa.Column('revision', sa.Integer(), primary_key=False, nullable=False),
    )
    op.create_table('reference_entries',
        sa.Column('id', sa.String(36), primary_key=True, nullable=False),
        sa.Column('snapshot_id', sa.String(36), sa.ForeignKey('citation_snapshots.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('bibliography_scope', sa.String(64), primary_key=False, nullable=False),
        sa.Column('ordinal', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('label', sa.String(200), primary_key=False, nullable=True),
        sa.Column('raw_text', sa.Text(), primary_key=False, nullable=False),
        sa.Column('title', sa.Text(), primary_key=False, nullable=True),
        sa.Column('authors_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('year', sa.Integer(), primary_key=False, nullable=True),
        sa.Column('year_suffix', sa.String(16), primary_key=False, nullable=True),
        sa.Column('venue', sa.Text(), primary_key=False, nullable=True),
        sa.Column('volume', sa.String(64), primary_key=False, nullable=True),
        sa.Column('issue', sa.String(64), primary_key=False, nullable=True),
        sa.Column('pages', sa.String(64), primary_key=False, nullable=True),
        sa.Column('doi', sa.String(300), primary_key=False, nullable=True),
        sa.Column('arxiv_id', sa.String(100), primary_key=False, nullable=True),
        sa.Column('url', sa.Text(), primary_key=False, nullable=True),
        sa.Column('source_spans_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('parse_status', sa.String(24), primary_key=False, nullable=False),
        sa.Column('field_provenance_json', sa.Text(), primary_key=False, nullable=False),
        sa.UniqueConstraint('snapshot_id', 'bibliography_scope', 'ordinal'),
    )
    op.create_index('ix_reference_entries_label', 'reference_entries', ['snapshot_id', 'bibliography_scope', 'label'])
    op.create_table('citation_mentions',
        sa.Column('id', sa.String(36), primary_key=True, nullable=False),
        sa.Column('snapshot_id', sa.String(36), sa.ForeignKey('citation_snapshots.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('marker_text', sa.Text(), primary_key=False, nullable=False),
        sa.Column('citation_style', sa.String(64), primary_key=False, nullable=False),
        sa.Column('source_spans_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('context_spans_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('section_path_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('page_rects_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('detection_status', sa.String(24), primary_key=False, nullable=False),
        sa.Column('detection_method', sa.String(64), primary_key=False, nullable=False),
        sa.Column('diagnostics_json', sa.Text(), primary_key=False, nullable=False),
    )
    op.create_index('ix_citation_mentions_snapshot_id', 'citation_mentions', ['snapshot_id'])
    op.create_table('citation_mention_pages',
        sa.Column('mention_id', sa.String(36), sa.ForeignKey('citation_mentions.id', ondelete='CASCADE'), primary_key=True, nullable=False),
        sa.Column('page_index', sa.Integer(), primary_key=True, nullable=False),
        sa.CheckConstraint('page_index >= 0', name='ck_citation_page_nonnegative'),
    )
    op.create_index('ix_citation_mentions_page', 'citation_mention_pages', ['page_index', 'mention_id'])
    op.create_table('citation_links',
        sa.Column('id', sa.String(36), primary_key=True, nullable=False),
        sa.Column('mention_id', sa.String(36), sa.ForeignKey('citation_mentions.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('target_ordinal', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('raw_target_token', sa.Text(), primary_key=False, nullable=False),
        sa.Column('reference_entry_id', sa.String(36), sa.ForeignKey('reference_entries.id', ondelete=None), primary_key=False, nullable=True),
        sa.Column('mapping_status', sa.String(24), primary_key=False, nullable=False),
        sa.Column('mapping_method', sa.String(64), primary_key=False, nullable=False),
        sa.Column('candidate_reference_ids_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('reason_codes_json', sa.Text(), primary_key=False, nullable=False),
        sa.UniqueConstraint('mention_id', 'target_ordinal'),
    )
    op.create_index('ix_citation_links_reference_entry_id', 'citation_links', ['reference_entry_id'])
    op.create_index('ix_citation_links_mention_id', 'citation_links', ['mention_id'])
    op.create_table('reference_matches',
        sa.Column('id', sa.String(36), primary_key=True, nullable=False),
        sa.Column('reference_entry_id', sa.String(36), sa.ForeignKey('reference_entries.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('project_id', sa.String(36), sa.ForeignKey('projects.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('target_paper_id', sa.String(36), sa.ForeignKey('papers.id', ondelete='SET NULL'), primary_key=False, nullable=True),
        sa.Column('match_status', sa.String(24), primary_key=False, nullable=False),
        sa.Column('match_method', sa.String(64), primary_key=False, nullable=False),
        sa.Column('ranking_score', sa.Float(), primary_key=False, nullable=True),
        sa.Column('match_evidence_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('candidate_papers_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('library_revision', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('revision', sa.Integer(), primary_key=False, nullable=False),
    )
    op.create_index('ix_reference_matches_project_target', 'reference_matches', ['project_id', 'target_paper_id'])
    op.create_table('citation_target_locations',
        sa.Column('id', sa.String(36), primary_key=True, nullable=False),
        sa.Column('citation_link_id', sa.String(36), sa.ForeignKey('citation_links.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('target_paper_id', sa.String(36), sa.ForeignKey('papers.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('target_document_version_id', sa.String(36), sa.ForeignKey('document_versions.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('target_parsed_artifact_id', sa.String(36), sa.ForeignKey('artifacts.id', ondelete=None), primary_key=False, nullable=True),
        sa.Column('source_context_hash', sa.String(64), primary_key=False, nullable=False),
        sa.Column('resolver_version', sa.String(64), primary_key=False, nullable=False),
        sa.Column('retrieval_index_id', sa.String(100), primary_key=False, nullable=True),
        sa.Column('location_kind', sa.String(32), primary_key=False, nullable=False),
        sa.Column('evidence_refs_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('candidate_locations_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('reason_codes_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('status', sa.String(24), primary_key=False, nullable=False),
    )
    op.create_index('ix_citation_locations_link_version', 'citation_target_locations', ['citation_link_id', 'target_document_version_id'])
    op.create_table('citation_overrides',
        sa.Column('id', sa.String(36), primary_key=True, nullable=False),
        sa.Column('snapshot_id', sa.String(36), sa.ForeignKey('citation_snapshots.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('reference_entry_id', sa.String(36), sa.ForeignKey('reference_entries.id', ondelete=None), primary_key=False, nullable=True),
        sa.Column('citation_link_id', sa.String(36), sa.ForeignKey('citation_links.id', ondelete=None), primary_key=False, nullable=True),
        sa.Column('reference_match_id', sa.String(36), sa.ForeignKey('reference_matches.id', ondelete=None), primary_key=False, nullable=True),
        sa.Column('target_location_id', sa.String(36), sa.ForeignKey('citation_target_locations.id', ondelete=None), primary_key=False, nullable=True),
        sa.Column('correction_kind', sa.String(24), primary_key=False, nullable=False),
        sa.Column('before_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('after_json', sa.Text(), primary_key=False, nullable=False),
        sa.Column('revision', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('source_fingerprint', sa.String(64), primary_key=False, nullable=False),
        sa.Column('status', sa.String(24), primary_key=False, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
    )


    # Guards inspect BOTH old and new membership. Parent deletion cascades are
    # permitted once the owning paper/project/snapshot no longer exists.
    published = ("SELECT 1 FROM citation_snapshots s JOIN papers p ON p.id=s.paper_id "
                 "JOIN projects project ON project.id=s.project_id "
                 "WHERE s.published_at IS NOT NULL AND ")
    membership = {
        "reference_entries": "s.id={row}.snapshot_id",
        "citation_mentions": "s.id={row}.snapshot_id",
        "citation_links": "s.id IN (SELECT snapshot_id FROM citation_mentions WHERE id={row}.mention_id)",
        "citation_mention_pages": "s.id IN (SELECT snapshot_id FROM citation_mentions WHERE id={row}.mention_id)",
    }
    for table, condition in membership.items():
        for operation, rows in (("INSERT", ("NEW",)), ("UPDATE", ("OLD", "NEW")), ("DELETE", ("OLD",))):
            guard = " OR ".join("EXISTS (" + published + condition.format(row=row) + ")" for row in rows)
            op.execute(f"CREATE TRIGGER {table}_immutable_{operation.lower()} BEFORE {operation} ON {table} "
                       f"WHEN {guard} BEGIN SELECT RAISE(ABORT, 'published extraction is immutable'); END")
    op.execute("CREATE TRIGGER citation_snapshot_immutable BEFORE UPDATE ON citation_snapshots "
               "WHEN OLD.published_at IS NOT NULL BEGIN SELECT RAISE(ABORT, 'published snapshot is immutable'); END")
    op.execute("CREATE TRIGGER citation_snapshot_retain BEFORE DELETE ON citation_snapshots "
               "WHEN OLD.published_at IS NOT NULL AND EXISTS (SELECT 1 FROM papers p JOIN projects project "
               "ON project.id=p.project_id WHERE p.id=OLD.paper_id) "
               "BEGIN SELECT RAISE(ABORT, 'published snapshot retention'); END")
    for operation in ("INSERT", "UPDATE"):
        op.execute(f"CREATE TRIGGER citation_snapshot_owner_{operation.lower()} BEFORE {operation} ON citation_snapshots "
                   "WHEN NOT EXISTS (SELECT 1 FROM papers p JOIN document_versions v ON v.paper_id=p.id "
                   "JOIN artifacts a ON a.project_id=p.project_id WHERE p.id=NEW.paper_id "
                   "AND p.project_id=NEW.project_id AND v.id=NEW.document_version_id "
                   "AND v.parsed_artifact_id=NEW.parsed_artifact_id AND a.id=NEW.parsed_artifact_id "
                   "AND a.kind='parsed_document' AND a.sha256=NEW.parsed_artifact_sha256) "
                   "BEGIN SELECT RAISE(ABORT, 'citation source ownership mismatch'); END")
        op.execute(f"CREATE TRIGGER citation_pointer_owner_{operation.lower()} BEFORE {operation} ON citation_document_states "
                   "WHEN NEW.active_snapshot_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM citation_snapshots s "
                   "WHERE s.id=NEW.active_snapshot_id AND s.document_version_id=NEW.document_version_id "
                   "AND s.published_at IS NOT NULL AND s.status IN ('ready','partial','unsupported')) "
                   "BEGIN SELECT RAISE(ABORT, 'snapshot is not publishable for this version'); END")
        op.execute(f"CREATE TRIGGER citation_link_owner_{operation.lower()} BEFORE {operation} ON citation_links "
                   "WHEN NEW.reference_entry_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM citation_mentions m "
                   "JOIN reference_entries r ON r.snapshot_id=m.snapshot_id WHERE m.id=NEW.mention_id AND r.id=NEW.reference_entry_id) "
                   "BEGIN SELECT RAISE(ABORT, 'citation reference belongs to another snapshot'); END")

def downgrade() -> None:
    op.drop_table('citation_overrides')
    op.drop_table('citation_target_locations')
    op.drop_table('reference_matches')
    op.drop_table('citation_links')
    op.drop_table('citation_mention_pages')
    op.drop_table('citation_mentions')
    op.drop_table('reference_entries')
    op.drop_table('citation_document_states')
    op.drop_table('citation_snapshots')

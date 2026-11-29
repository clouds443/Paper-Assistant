"""Citation snapshot persistence, with explicit publication and page lookup."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from paper_assistant.core.time import utcnow
from paper_assistant.infra.database import Base
from paper_assistant.infra.models import _uuid


class CitationSnapshot(Base):
    __tablename__ = "citation_snapshots"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    paper_id: Mapped[str] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    document_version_id: Mapped[str] = mapped_column(ForeignKey("document_versions.id", ondelete="CASCADE"))
    parsed_artifact_id: Mapped[str] = mapped_column(ForeignKey("artifacts.id"))
    parsed_artifact_sha256: Mapped[str] = mapped_column(String(64))
    extractor_version: Mapped[str] = mapped_column(String(64))
    configuration_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="building")
    diagnostics_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_citation_snapshots_version_created", "document_version_id", "created_at"),)


class CitationDocumentState(Base):
    __tablename__ = "citation_document_states"
    document_version_id: Mapped[str] = mapped_column(ForeignKey("document_versions.id", ondelete="CASCADE"), primary_key=True)
    active_snapshot_id: Mapped[str | None] = mapped_column(ForeignKey("citation_snapshots.id"))
    revision: Mapped[int] = mapped_column(Integer, default=0)


class ReferenceEntry(Base):
    __tablename__ = "reference_entries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("citation_snapshots.id", ondelete="CASCADE"))
    bibliography_scope: Mapped[str] = mapped_column(String(64), default="main")
    ordinal: Mapped[int] = mapped_column(Integer)
    label: Mapped[str | None] = mapped_column(String(200))
    raw_text: Mapped[str] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    authors_json: Mapped[str] = mapped_column(Text, default="[]")
    year: Mapped[int | None] = mapped_column(Integer)
    year_suffix: Mapped[str | None] = mapped_column(String(16))
    venue: Mapped[str | None] = mapped_column(Text)
    volume: Mapped[str | None] = mapped_column(String(64))
    issue: Mapped[str | None] = mapped_column(String(64))
    pages: Mapped[str | None] = mapped_column(String(64))
    doi: Mapped[str | None] = mapped_column(String(300))
    arxiv_id: Mapped[str | None] = mapped_column(String(100))
    url: Mapped[str | None] = mapped_column(Text)
    source_spans_json: Mapped[str] = mapped_column(Text, default="[]")
    parse_status: Mapped[str] = mapped_column(String(24), default="unparsed")
    field_provenance_json: Mapped[str] = mapped_column(Text, default="{}")
    __table_args__ = (UniqueConstraint("snapshot_id", "bibliography_scope", "ordinal"), Index("ix_reference_entries_label", "snapshot_id", "bibliography_scope", "label"))


class CitationMention(Base):
    __tablename__ = "citation_mentions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("citation_snapshots.id", ondelete="CASCADE"), index=True)
    marker_text: Mapped[str] = mapped_column(Text)
    citation_style: Mapped[str] = mapped_column(String(64))
    source_spans_json: Mapped[str] = mapped_column(Text, default="[]")
    context_spans_json: Mapped[str] = mapped_column(Text, default="[]")
    section_path_json: Mapped[str] = mapped_column(Text, default="[]")
    page_rects_json: Mapped[str] = mapped_column(Text, default="[]")
    detection_status: Mapped[str] = mapped_column(String(24), default="detected")
    detection_method: Mapped[str] = mapped_column(String(64))
    diagnostics_json: Mapped[str] = mapped_column(Text, default="[]")


class CitationMentionPage(Base):
    __tablename__ = "citation_mention_pages"
    mention_id: Mapped[str] = mapped_column(ForeignKey("citation_mentions.id", ondelete="CASCADE"), primary_key=True)
    page_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    __table_args__ = (CheckConstraint("page_index >= 0", name="ck_citation_page_nonnegative"), Index("ix_citation_mentions_page", "page_index", "mention_id"))


class CitationLink(Base):
    __tablename__ = "citation_links"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    mention_id: Mapped[str] = mapped_column(ForeignKey("citation_mentions.id", ondelete="CASCADE"), index=True)
    target_ordinal: Mapped[int] = mapped_column(Integer)
    raw_target_token: Mapped[str] = mapped_column(Text)
    reference_entry_id: Mapped[str | None] = mapped_column(ForeignKey("reference_entries.id"), index=True)
    mapping_status: Mapped[str] = mapped_column(String(24))
    mapping_method: Mapped[str] = mapped_column(String(64))
    candidate_reference_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    reason_codes_json: Mapped[str] = mapped_column(Text, default="[]")
    __table_args__ = (UniqueConstraint("mention_id", "target_ordinal"),)


class ReferenceMatch(Base):
    __tablename__ = "reference_matches"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    reference_entry_id: Mapped[str] = mapped_column(ForeignKey("reference_entries.id", ondelete="CASCADE"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    target_paper_id: Mapped[str | None] = mapped_column(ForeignKey("papers.id", ondelete="SET NULL"))
    match_status: Mapped[str] = mapped_column(String(24))
    match_method: Mapped[str] = mapped_column(String(64))
    ranking_score: Mapped[float | None] = mapped_column(Float)
    match_evidence_json: Mapped[str] = mapped_column(Text, default="{}")
    candidate_papers_json: Mapped[str] = mapped_column(Text, default="[]")
    library_revision: Mapped[int] = mapped_column(Integer, default=0)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (
        Index("ix_reference_matches_project_target", "project_id", "target_paper_id"),
        Index("uq_reference_matches_project_reference", "project_id", "reference_entry_id", unique=True),
    )


class CitationTargetLocation(Base):
    __tablename__ = "citation_target_locations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    citation_link_id: Mapped[str] = mapped_column(ForeignKey("citation_links.id", ondelete="CASCADE"))
    target_paper_id: Mapped[str] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    target_document_version_id: Mapped[str] = mapped_column(ForeignKey("document_versions.id", ondelete="CASCADE"))
    target_parsed_artifact_id: Mapped[str | None] = mapped_column(ForeignKey("artifacts.id"))
    source_context_hash: Mapped[str] = mapped_column(String(64))
    resolver_version: Mapped[str] = mapped_column(String(64))
    retrieval_index_id: Mapped[str | None] = mapped_column(String(100))
    location_kind: Mapped[str] = mapped_column(String(32))
    evidence_refs_json: Mapped[str] = mapped_column(Text, default="[]")
    candidate_locations_json: Mapped[str] = mapped_column(Text, default="[]")
    reason_codes_json: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String(24))
    __table_args__ = (Index("ix_citation_locations_link_version", "citation_link_id", "target_document_version_id"),)


class CitationOverride(Base):
    __tablename__ = "citation_overrides"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("citation_snapshots.id", ondelete="CASCADE"))
    reference_entry_id: Mapped[str | None] = mapped_column(ForeignKey("reference_entries.id"))
    citation_link_id: Mapped[str | None] = mapped_column(ForeignKey("citation_links.id"))
    reference_match_id: Mapped[str | None] = mapped_column(ForeignKey("reference_matches.id"))
    target_location_id: Mapped[str | None] = mapped_column(ForeignKey("citation_target_locations.id"))
    correction_kind: Mapped[str] = mapped_column(String(24))
    before_json: Mapped[str] = mapped_column(Text, default="{}")
    after_json: Mapped[str] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer)
    source_fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

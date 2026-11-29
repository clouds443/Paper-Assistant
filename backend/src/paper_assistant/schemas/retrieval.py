"""Retrieval contracts: index manifests and evidence bundles."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import EvidenceRef


class RetrievalStatus(Contract):
    """Published index facts; this does not establish latest-version coverage."""

    project_id: str
    has_index: bool
    index_id: str | None
    chunk_count: int = Field(ge=0)
    embedding_model: str | None
    created_at: datetime | None
    checked_at: datetime
    parsed_version_count: int = Field(default=0, ge=0)
    unindexed_parsed_version_count: int = Field(default=0, ge=0)
    stale: bool = False


class IndexManifest(Contract):
    """Immutable description of one published index snapshot."""

    index_id: str
    project_id: str
    version_ids: list[str]
    chunk_ids: list[str]
    embedding_model: str
    embedding_revision: str | None = None
    dimension: int = Field(gt=0)
    normalized: bool = True
    chunker_version: str
    chunk_count: int = Field(ge=0)
    created_at: datetime


class EvidenceChunk(Contract):
    chunk_id: str
    document_version_id: str
    paper_id: str
    section_path: str = ""
    text: str
    token_estimate: int = Field(ge=0)
    score: float
    sources: list[str] = Field(default_factory=list)
    page_start: int | None = None
    page_end: int | None = None
    evidence: list[EvidenceRef] = Field(default_factory=list)


class EvidenceBundle(Contract):
    """What a skill may put into a prompt: original text plus exact references."""

    query: str
    corpus_snapshot_id: str | None = None
    chunks: list[EvidenceChunk] = Field(default_factory=list)
    total_tokens: int = Field(ge=0)
    truncated: bool = False
    insufficient: bool = False
    warnings: list[str] = Field(default_factory=list)


class SearchRequest(Contract):
    query: str = Field(min_length=1, max_length=2000)
    paper_ids: list[str] = Field(default_factory=list, max_length=100)
    top_k: int = Field(default=8, ge=1, le=50)
    token_budget: int | None = Field(default=None, ge=0, le=100_000)

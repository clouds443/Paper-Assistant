"""Retrieval diagnostics: an opt-in trace of how a query became evidence.

The trace exists to answer "where did the target chunk get lost" (E01) without changing
the search behaviour. It is deliberately not part of ``EvidenceBundle``: callers attach a
sink, and production code leaves it unset.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class RetrievalStage:
    """One ordered candidate list produced during retrieval."""

    name: str
    chunk_ids: list[str]
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class RetrievalTrace:
    query: str
    corpus_snapshot_id: str | None = None
    config: dict[str, Any] = field(default_factory=dict)
    stages: list[RetrievalStage] = field(default_factory=list)
    final_chunk_ids: list[str] = field(default_factory=list)
    skipped_by_budget: list[str] = field(default_factory=list)
    scope_size: int = 0
    elapsed_ms: float = 0.0

    def add(self, name: str, chunk_ids: list[str], **detail: Any) -> None:
        self.stages.append(RetrievalStage(name=name, chunk_ids=list(chunk_ids), detail=detail))

    def as_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "corpus_snapshot_id": self.corpus_snapshot_id,
            "config": dict(self.config),
            "stages": [
                {"name": stage.name, "chunk_ids": stage.chunk_ids, "detail": stage.detail}
                for stage in self.stages
            ],
            "final_chunk_ids": self.final_chunk_ids,
            "skipped_by_budget": self.skipped_by_budget,
            "scope_size": self.scope_size,
            "elapsed_ms": self.elapsed_ms,
        }

    def rank_of(self, chunk_id: str) -> dict[str, int | None]:
        """At which rank each stage first contained ``chunk_id`` (1-based, None if absent)."""
        ranks: dict[str, int | None] = {}
        for stage in self.stages:
            ranks[stage.name] = (
                stage.chunk_ids.index(chunk_id) + 1 if chunk_id in stage.chunk_ids else None
            )
        ranks["final"] = (
            self.final_chunk_ids.index(chunk_id) + 1
            if chunk_id in self.final_chunk_ids
            else None
        )
        return ranks

"""Hybrid retrieval: vector + BM25, RRF, neighbour expansion, token budget.

Scope rules (design section 8.2):

* only versions of the requested papers, in this project, may be returned;
* a deleted paper disappears immediately because the allowed set is recomputed
  from the database on every query, even if the index still contains its chunks;
* when the evidence is not enough, the bundle says so instead of padding with
  unrelated text.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from paper_assistant.core.config import Settings
from paper_assistant.core.errors import NotFoundError
from paper_assistant.core.logging import get_logger
from paper_assistant.core.time import utcnow
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Chunk, DocumentVersion, Paper, Project
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.retrieval.academic_query import academic_terms, table_question
from paper_assistant.retrieval.budget import ContextBudget
from paper_assistant.retrieval.diagnostics import RetrievalTrace
from paper_assistant.retrieval.embedding import EmbeddingProvider
from paper_assistant.retrieval.fusion import rrf_fuse
from paper_assistant.retrieval.index_service import ActiveIndex, IndexNotReadyError, IndexService
from paper_assistant.retrieval.lexical import LexicalIndex
from paper_assistant.retrieval.reranker import rank_candidates
from paper_assistant.schemas.documents import ParsedDocument
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.retrieval import EvidenceBundle, EvidenceChunk

logger = get_logger(__name__)

VECTOR_CANDIDATES = 30
LEXICAL_CANDIDATES = 30
# Overridable so the evaluation script can sweep k without editing code:
# PAPER_ASSISTANT_RRF_K=10 python scripts/run_real_paper_eval.py
RRF_K = 60


_NUMERIC_HINTS = (
    "rate",
    "ratio",
    "percent",
    "accuracy",
    "how many",
    "tsr",
    "cr",
    "%",
    "collision",
    "success",
)


def _numeric_intent(query: str) -> bool:
    """Cheap gate: only numeric/comparative questions get the table channel."""
    lowered = query.lower()
    # A bare digit is not enough: "Nav2" is a name, not a numeric question.
    if re.search(r"\d+(?:\.\d+)?\s*%", query) or re.search(r"\b\d+(\.\d+)?\b(?!\w)", query):
        return True
    return table_question(query) or any(hint in lowered for hint in _NUMERIC_HINTS)


def _table_recall() -> bool:
    """Independent table-like recall channel; on by default since E02 measured a win.

    It only fires for numeric-intent questions (see ``_numeric_intent``); disable with
    ``PAPER_ASSISTANT_TABLE_RECALL=0`` to reproduce the pre-E02 baseline.
    """
    return os.environ.get("PAPER_ASSISTANT_TABLE_RECALL", "1") not in {"0", "false", "no"}


def _table_always() -> bool:
    """Debug switch: bypass the numeric-intent gate (PAPER_ASSISTANT_TABLE_ALWAYS=1)."""
    return os.environ.get("PAPER_ASSISTANT_TABLE_ALWAYS", "") in {"1", "true", "yes"}


def _table_weight() -> float:
    raw = os.environ.get("PAPER_ASSISTANT_TABLE_WEIGHT", "0.5")
    try:
        value = float(raw)
    except ValueError:
        return 0.5
    return value


def _vector_candidates() -> int:
    """Raw FAISS depth before scope filtering; env-overridable for E02 experiments."""
    raw = os.environ.get("PAPER_ASSISTANT_VECTOR_CANDIDATES", "")
    try:
        value = int(raw)
    except ValueError:
        return VECTOR_CANDIDATES
    return value if value > 0 else VECTOR_CANDIDATES


def _rrf_weights() -> dict[str, float]:
    """Fusion weights, overridable for ranking experiments (defaults keep behaviour)."""

    def value(name: str) -> float:
        raw = os.environ.get(name, "")
        try:
            parsed = float(raw)
        except ValueError:
            return 1.0
        return parsed if parsed > 0 else 1.0

    return {
        "vector": value("PAPER_ASSISTANT_VECTOR_WEIGHT"),
        "lexical": value("PAPER_ASSISTANT_LEXICAL_WEIGHT"),
    }


# Domain aliases: questions use everyday words ("on land", "at sea") while papers use the
# formal terms. Expansion is additive (the original query is kept) and switchable.
_QUERY_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("at sea", ("maritime",)),
    ("sea", ("maritime",)),
    ("maritime", ("sea",)),
    ("on land", ("terrestrial",)),
    ("land", ("terrestrial",)),
    ("terrestrial", ("land",)),
    ("success rate", ("TSR",)),
    ("task success rate", ("TSR",)),
    ("collision rate", ("CR",)),
    ("real robot", ("deployment",)),
)


def _synonym_expansion() -> bool:
    """Domain alias expansion: on by default (it is additive and regressed nothing).

    Disable with ``PAPER_ASSISTANT_SYNONYM_EXPANSION=0`` to reproduce the pre-C baseline.
    """
    return os.environ.get("PAPER_ASSISTANT_SYNONYM_EXPANSION", "1") not in {"0", "false", "no"}


def _expanded_query(query: str) -> str:
    """Append (or prepend) canonical terms for any alias found in the question."""
    lowered = query.lower()
    additions = academic_terms(query)
    for alias, canonical in _QUERY_ALIASES:
        if alias in lowered:
            for term in canonical:
                if term.lower() not in lowered and term not in additions:
                    additions.append(term)
    if not additions:
        return query
    expanded = " ".join(additions)
    if os.environ.get("PAPER_ASSISTANT_SYNONYM_MODE", "prepend") == "append":
        return f"{query} {expanded}"
    return f"{expanded} {query}"


def _acronym_expansion() -> bool:
    """Experiment switch: add an acronym-only lexical pass for table lookups."""
    return os.environ.get("PAPER_ASSISTANT_ACRONYM_EXPANSION", "") in {"1", "true", "yes"}


def _acronym_query(query: str) -> str | None:
    """Return the 2-6 letter upper-case tokens of a question, or None when there are none."""
    tokens = re.findall(r"\b[A-Z]{2,6}\b", query)
    unique: list[str] = []
    for token in tokens:
        if token not in unique:
            unique.append(token)
    return " ".join(unique[:6]) or None


def _table_diversify() -> bool:
    """Experiment switch: keep one table-like chunk per paper inside the top-k."""
    return os.environ.get("PAPER_ASSISTANT_TABLE_DIVERSIFY", "") in {"1", "true", "yes"}


def _looks_tabular(text: str) -> bool:
    """Heuristic: result tables are digit-dense and carry percentages with deviations."""
    if text.count("%") >= 2 or "±" in text:
        digits = sum(char.isdigit() for char in text)
        return digits >= 12
    return False


def _apply_table_diversity(
    ordered_ids: list[str], records: dict[str, _ChunkRecord], top_k: int
) -> list[str]:
    """Move one table-like chunk per paper into the visible window.

    Table rows carry no query terms, so they rank low even when they hold the answer.
    This only reorders the candidate ids; selection, token accounting and evidence are
    untouched, which keeps the change cheap to reason about and easy to A/B.
    """
    if top_k <= 1:
        return ordered_ids
    by_paper: dict[str, list[int]] = {}
    for position, chunk_id in enumerate(ordered_ids):
        record = records.get(chunk_id)
        if record is not None:
            by_paper.setdefault(record.paper_id, []).append(position)

    reordered = list(ordered_ids)
    for positions in by_paper.values():
        visible = positions[: top_k - 1]
        if any(
            record is not None and _looks_tabular(record.text)
            for record in (records.get(reordered[p]) for p in visible)
        ):
            continue
        table_position = next(
            (p for p in positions if _looks_tabular(records[ordered_ids[p]].text)), None
        )
        if table_position is None or table_position < top_k:
            continue
        chunk_id = reordered.pop(table_position)
        reordered.insert(top_k - 1, chunk_id)
    return reordered


def _page_limit() -> int:
    """Max chunks per page (0 = no cap); experiment knob for ranking studies."""
    raw = os.environ.get("PAPER_ASSISTANT_PAGE_LIMIT", "")
    try:
        value = int(raw)
    except ValueError:
        return 0
    return value if value > 0 else 0


def _rrf_k() -> int:
    raw = os.environ.get("PAPER_ASSISTANT_RRF_K", "")
    try:
        value = int(raw)
    except ValueError:
        return RRF_K
    return value if value > 0 else RRF_K


NEIGHBOUR_EXPANSION = 1


def _neighbour_expansion() -> int:
    """How many sibling chunks each side to add (0 disables); env-overridable for experiments."""
    raw = os.environ.get("PAPER_ASSISTANT_NEIGHBOUR_EXPANSION", "")
    try:
        value = int(raw)
    except ValueError:
        return NEIGHBOUR_EXPANSION
    return max(0, value)


MAX_NEIGHBOURS = 8


@dataclass
class _ChunkRecord:
    chunk_id: str
    document_version_id: str
    paper_id: str
    chunk_index: int
    section_path: str
    text: str
    token_estimate: int
    page_start: int | None
    page_end: int | None
    block_refs: list[dict[str, Any]]


class RetrievalService:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        store: ArtifactStore,
        provider: EmbeddingProvider,
        *,
        index_service: IndexService | None = None,
        trace_sink: Callable[[RetrievalTrace], None] | None = None,
    ) -> None:
        self._database = database
        self._settings = settings
        self._store = store
        self._provider = provider
        self._indexes = index_service or IndexService(database, settings, store, provider)
        self._lexical = LexicalIndex(database)
        self._trace_sink = trace_sink

    # --- scope ------------------------------------------------------------
    def allowed_versions(
        self,
        project_id: str,
        paper_ids: list[str] | None,
        document_version_ids: Collection[str] | None = None,
    ) -> dict[str, str]:
        """Intersect explicit versions with the live project/paper scope.

        ``None`` preserves the legacy all-parsed-versions scope; an empty
        collection selects nothing. Explicit failed/deleted versions are excluded.
        """
        with self._database.session() as session:
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found", details={"project_id": project_id})

            statement = (
                select(DocumentVersion.id, DocumentVersion.paper_id)
                .join(Paper, Paper.id == DocumentVersion.paper_id)
                .where(
                    Paper.project_id == project_id,
                    Paper.deleted_at.is_(None),
                    DocumentVersion.parsed_artifact_id.is_not(None),
                )
            )
            if paper_ids:
                statement = statement.where(Paper.id.in_(paper_ids))
            if document_version_ids is not None:
                statement = statement.where(
                    DocumentVersion.id.in_(list(document_version_ids)),
                    DocumentVersion.status.not_in(["failed", "deleted"]),
                )
            rows = session.execute(statement).all()
        return {str(version_id): str(paper_id) for version_id, paper_id in rows}

    # --- search -----------------------------------------------------------
    def search(
        self,
        query: str,
        *,
        project_id: str,
        paper_ids: list[str] | None = None,
        top_k: int = 8,
        token_budget: int | None = None,
        corpus_snapshot_id: str | None = None,
        document_version_ids: Collection[str] | None = None,
    ) -> EvidenceBundle:
        """Retrieve only allowed versions, without creating or updating an index.

        Missing published indexes raise ``IndexNotReadyError``; a published
        snapshot without the selected version returns an insufficient bundle.
        """
        started = time.monotonic()
        allowed = self.allowed_versions(project_id, paper_ids, document_version_ids)
        warnings: list[str] = []
        if not allowed:
            return EvidenceBundle(
                query=query,
                chunks=[],
                total_tokens=0,
                insufficient=True,
                warnings=["no parsed documents in the selected scope"],
            )

        active = self._require_active_index(project_id, corpus_snapshot_id)
        budget = token_budget if token_budget is not None else self._default_budget()
        if budget <= 0:
            ContextBudget.require_retrieval_room(
                ContextBudget.breakdown(
                    context_window=self._settings.llm_context_window,
                    reserved_output=self._settings.llm_max_output_tokens,
                    system=0,
                    history=0,
                    query=0,
                    margin=max(1, int(self._settings.llm_context_window * 0.1)),
                )
            )

        allowed_chunk_ids = self._allowed_chunk_ids(active.manifest.index_id, allowed)
        missing_versions: list[str] = []
        if document_version_ids is not None:
            with self._database.session() as session:
                covered_versions = set(
                    session.scalars(
                        select(Chunk.document_version_id)
                        .where(
                            Chunk.index_id == active.manifest.index_id,
                            Chunk.document_version_id.in_(list(allowed)),
                        )
                        .distinct()
                    )
                )
            missing_versions = sorted(set(allowed) - covered_versions)
            if missing_versions:
                warnings.append(
                    "index contains no chunks for selected document versions: "
                    + ", ".join(missing_versions)
                )
        if not allowed_chunk_ids:
            return EvidenceBundle(
                query=query,
                corpus_snapshot_id=active.manifest.index_id,
                chunks=[],
                total_tokens=0,
                insufficient=True,
                warnings=["index contains no chunks for the selected documents", *warnings],
            )

        effective_query = _expanded_query(query) if _synonym_expansion() else query
        vector_ids = self._vector_search(effective_query, active, allowed_chunk_ids, top_k)
        lexical_ids = self._lexical_search(effective_query, active, allowed, top_k)

        sources: dict[str, list[str]] = {"vector": vector_ids, "lexical": lexical_ids}
        weights = _rrf_weights()
        # Table rows share no vocabulary with the question beyond the metric acronym
        # ("TSR", "CR"), so they rank far below prose. A second, acronym-only lexical pass
        # gives those rows a chance to enter the candidate pool. Off by default.
        table_ids: list[str] = []
        if _table_recall() and (_table_always() or _numeric_intent(effective_query)):
            table_ids = self._table_candidates(active, allowed_chunk_ids, top_k)
            if table_ids:
                sources["table"] = table_ids
                weights["table"] = _table_weight()
        acronyms = _acronym_query(effective_query) if _acronym_expansion() else None
        acronym_ids: list[str] = []
        if acronyms:
            acronym_ids = self._lexical_search(acronyms, active, allowed, top_k)
            if acronym_ids:
                sources["lexical_acronyms"] = acronym_ids
                weights["lexical_acronyms"] = 0.5

        fused = rrf_fuse(sources, k=_rrf_k(), weights=weights)
        if not fused:
            return EvidenceBundle(
                query=query,
                corpus_snapshot_id=active.manifest.index_id,
                chunks=[],
                total_tokens=0,
                insufficient=True,
                warnings=["no chunk matched the query in the selected scope", *warnings],
            )

        records = {
            chunk_id: record
            for chunk_id, record in self._load_chunks(
                [item.chunk_id for item in fused if item.chunk_id in allowed_chunk_ids]
            ).items()
            if record.document_version_id in allowed
        }
        score_by_id = {item.chunk_id: item.score for item in fused}
        sources_by_id: dict[str, list[str]] = {}
        for chunk_id in vector_ids:
            sources_by_id.setdefault(chunk_id, []).append("vector")
        for chunk_id in lexical_ids:
            sources_by_id.setdefault(chunk_id, []).append("lexical")

        neighbours = self._neighbour_chunks(active.manifest.index_id, records, allowed_chunk_ids)
        for chunk_id, neighbour in neighbours.items():
            records.setdefault(chunk_id, neighbour)

        ordered_ids = [item.chunk_id for item in fused]
        rerank_status = "disabled"
        if self._settings.retrieval_cpu_rerank:
            eligible = [cid for cid in ordered_ids if cid in records and cid in allowed_chunk_ids]
            ordered_ids, rerank_status = rank_candidates(query, eligible, lambda cid: records[cid].text)
            logger.info("CPU rerank: %s", rerank_status, extra={"event_type": "retrieval.rerank"})
        seen = set(ordered_ids)
        ordered_ids.extend(chunk_id for chunk_id in records if chunk_id not in seen)
        if _table_diversify():
            ordered_ids = _apply_table_diversity(ordered_ids, records, top_k)

        selected: list[EvidenceChunk] = []
        used_tokens = 0
        # Neighbour chunks need room in the candidate window, otherwise expansion is lost.
        max_candidates = max(top_k * 2 + _neighbour_expansion() * 2, top_k)
        truncated = False
        parsed_cache: dict[str, ParsedDocument] = {}
        # Neighbour chunks need room in the candidate window, otherwise expansion is lost.\n        max_candidates = max(top_k * 2 + _neighbour_expansion() * 2, top_k)
        # Optional experiment: cap how many chunks one page may contribute. Adjacent chunks
        # from the same page often crowd the head of the ranking, pushing the block that
        # actually answers the question down. 0 disables the cap (default).
        page_limit = _page_limit()
        per_page: dict[tuple[str, int | None], int] = {}
        for chunk_id in ordered_ids[:max_candidates]:
            record = records.get(chunk_id)
            if record is None:
                continue
            if page_limit:
                page_key: tuple[str, int | None] = (record.document_version_id, record.page_end)
                if per_page.get(page_key, 0) >= page_limit:
                    continue
            if used_tokens + record.token_estimate > budget:
                truncated = True
                continue
            if page_limit:
                per_page[page_key] = per_page.get(page_key, 0) + 1
            evidence = self._evidence_for(record, project_id, parsed_cache)
            used_tokens += record.token_estimate
            selected.append(
                EvidenceChunk(
                    chunk_id=record.chunk_id,
                    document_version_id=record.document_version_id,
                    paper_id=record.paper_id,
                    section_path=record.section_path,
                    text=record.text,
                    token_estimate=record.token_estimate,
                    score=score_by_id.get(chunk_id, 0.0),
                    sources=sources_by_id.get(chunk_id, []),
                    page_start=record.page_start,
                    page_end=record.page_end,
                    evidence=evidence,
                )
            )
            if len(selected) >= top_k:
                break

        if not selected:
            warnings.append("all candidate chunks exceeded the token budget")
        if self._trace_sink is not None:
            trace = RetrievalTrace(
                query=query,
                corpus_snapshot_id=active.manifest.index_id,
                config={
                    "top_k": top_k,
                    "rrf_k": _rrf_k(),
                    "rerank_status": rerank_status,
                    "weights": weights,
                    "page_limit": page_limit,
                    "neighbour_expansion": _neighbour_expansion(),
                    "synonym_expansion": _synonym_expansion(),
                },
                scope_size=len(allowed_chunk_ids),
                elapsed_ms=round((time.monotonic() - started) * 1000, 1),
            )
            trace.add("vector", vector_ids)
            trace.add("lexical", lexical_ids)
            if table_ids:
                trace.add("table", table_ids)
            if acronym_ids:
                trace.add("lexical_acronyms", acronym_ids)
            trace.add("fused", [item.chunk_id for item in fused])
            trace.add("ordered", ordered_ids)
            trace.final_chunk_ids = [chunk.chunk_id for chunk in selected]
            try:
                self._trace_sink(trace)
            except Exception:
                logger.warning("retrieval_trace_sink_failed", exc_info=True)

        return EvidenceBundle(
            query=query,
            corpus_snapshot_id=active.manifest.index_id,
            chunks=selected,
            total_tokens=used_tokens,
            truncated=truncated,
            insufficient=not selected or bool(missing_versions),
            warnings=warnings,
        )

    def _table_candidates(
        self, active: ActiveIndex, allowed_chunk_ids: set[str], limit: int
    ) -> list[str]:
        """Chunks that look like result tables, inside the caller's scope.

        Table rows share little vocabulary with a question but carry the numbers; this
        channel only *retrieves* them, citations still point at the original block spans.
        """
        from sqlalchemy import select

        from paper_assistant.infra.models import Chunk

        if limit <= 0 or not allowed_chunk_ids:
            return []
        with self._database.session() as session:
            rows = session.execute(
                select(Chunk.id, Chunk.text).where(
                    Chunk.index_id == active.manifest.index_id,
                    Chunk.id.in_(allowed_chunk_ids),
                )
            ).all()
        scored: list[tuple[float, str]] = []
        for chunk_id, text in rows:
            percents = text.count("%")
            digits = sum(char.isdigit() for char in text)
            if percents < 2 and "±" not in text:
                continue
            if digits < 12:
                continue
            scored.append((percents * 10 + digits / 10, chunk_id))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [chunk_id for _score, chunk_id in scored[:limit]]

    # --- internals --------------------------------------------------------
    def _require_active_index(self, project_id: str, snapshot_id: str | None) -> ActiveIndex:
        active = self._indexes.load_active(project_id, expected_dimension=self._provider.dimension)
        if active.manifest.embedding_model != self._provider.model_id:
            raise IndexNotReadyError(
                "index was built with a different embedding model; rebuild it",
                details={
                    "index_model": active.manifest.embedding_model,
                    "configured_model": self._provider.model_id,
                },
            )
        if active.manifest.dimension != self._provider.dimension:
            raise IndexNotReadyError(
                "index dimension does not match the embedding model; rebuild it",
                details={
                    "index_dimension": active.manifest.dimension,
                    "model_dimension": self._provider.dimension,
                },
            )
        if snapshot_id and snapshot_id != active.manifest.index_id:
            raise IndexNotReadyError(
                "requested corpus snapshot is not the published index",
                details={"requested": snapshot_id, "active": active.manifest.index_id},
            )
        return active

    def _allowed_chunk_ids(self, index_id: str, allowed: dict[str, str]) -> set[str]:
        with self._database.session() as session:
            rows = session.execute(
                select(Chunk.id).where(
                    Chunk.index_id == index_id,
                    Chunk.document_version_id.in_(list(allowed)),
                )
            ).scalars()
            return {str(chunk_id) for chunk_id in rows}

    def _vector_search(
        self,
        query: str,
        active: ActiveIndex,
        allowed_chunk_ids: set[str],
        top_k: int,
    ) -> list[str]:
        vector = self._provider.embed_query(query)
        # Adaptive widening: search more rows than requested so that filtering to
        # the allowed subset does not silently produce "no evidence".
        k = min(active.index.size, max(_vector_candidates(), top_k * 5))
        allowed_ordered = active.manifest.chunk_ids
        while True:
            hits = active.index.search(vector, k)
            selected = [
                allowed_ordered[hit.row]
                for hit in hits
                if 0 <= hit.row < len(allowed_ordered)
                and allowed_ordered[hit.row] in allowed_chunk_ids
            ]
            if len(selected) >= top_k or k >= active.index.size:
                return selected[:top_k]
            # Scope restriction must precede truncation. A narrow version may
            # rank entirely below the initial global window; widen to exhaustion.
            k = min(active.index.size, max(k + 1, k * 2))

    def _lexical_search(
        self, query: str, active: ActiveIndex, allowed: dict[str, str], top_k: int
    ) -> list[str]:
        hits = self._lexical.search(
            query,
            project_id=active.manifest.project_id,
            index_id=active.manifest.index_id,
            allowed_version_ids=list(allowed),
            limit=max(LEXICAL_CANDIDATES, top_k * 3),
        )
        return [hit.chunk_id for hit in hits][: max(LEXICAL_CANDIDATES, top_k)]

    def _load_chunks(self, chunk_ids: list[str]) -> dict[str, _ChunkRecord]:
        if not chunk_ids:
            return {}
        with self._database.session() as session:
            rows = session.execute(
                select(Chunk, DocumentVersion.paper_id)
                .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
                .where(Chunk.id.in_(chunk_ids))
            ).all()
        records: dict[str, _ChunkRecord] = {}
        for chunk, paper_id in rows:
            records[chunk.id] = _to_record(chunk, str(paper_id))
        return records

    def _neighbour_chunks(
        self, index_id: str, records: dict[str, _ChunkRecord], allowed_chunk_ids: set[str]
    ) -> dict[str, _ChunkRecord]:
        expansion = _neighbour_expansion()
        if expansion <= 0:
            return {}
        wanted: list[tuple[str, int]] = []
        for record in records.values():
            for offset in range(1, expansion + 1):
                wanted.append((record.document_version_id, record.chunk_index - offset))
                wanted.append((record.document_version_id, record.chunk_index + offset))
        if not wanted:
            return {}

        found: dict[str, _ChunkRecord] = {}
        with self._database.session() as session:
            for version_id, chunk_index in wanted:
                if chunk_index < 0:
                    continue
                row = session.execute(
                    select(Chunk, DocumentVersion.paper_id)
                    .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
                    .where(
                        Chunk.index_id == index_id,
                        Chunk.document_version_id == version_id,
                        Chunk.chunk_index == chunk_index,
                    )
                ).first()
                if row is None:
                    continue
                chunk, paper_id = row
                if chunk.id in allowed_chunk_ids and chunk.id not in records:
                    found[chunk.id] = _to_record(chunk, str(paper_id))
                if len(found) >= MAX_NEIGHBOURS:
                    return found
        return found

    def _evidence_for(
        self,
        record: _ChunkRecord,
        project_id: str,
        cache: dict[str, ParsedDocument],
    ) -> list[EvidenceRef]:
        parsed = cache.get(record.document_version_id)
        if parsed is None:
            with self._database.session() as session:
                version = session.get(DocumentVersion, record.document_version_id)
                if version is None or version.parsed_artifact_id is None:
                    return []
                parsed_artifact_id = version.parsed_artifact_id
            raw = self._store.read_bytes(project_id, parsed_artifact_id)
            parsed = ParsedDocument.model_validate_json(raw)
            cache[record.document_version_id] = parsed

        evidence: list[EvidenceRef] = []
        for ref in record.block_refs:
            block = parsed.block(str(ref.get("block_id")))
            if block is None:
                continue
            start = int(ref.get("block_start", 0))
            end = int(ref.get("block_end", 0))
            start, end = _clamp_quote_span(block.text, start, end)
            quote = block.text[start:end]
            if not quote:
                continue
            evidence.append(
                EvidenceRef(
                    evidence_id=f"{record.document_version_id}:{block.block_id}:{start}-{end}",
                    source_id=record.paper_id,
                    source_level="full_text",
                    document_version_id=record.document_version_id,
                    page_index=block.page_index,
                    block_id=block.block_id,
                    start_char=start,
                    end_char=end,
                    quote=quote,
                    support_status="supports",
                )
            )
        return evidence

    def _default_budget(self) -> int:
        breakdown = ContextBudget.breakdown(
            context_window=self._settings.llm_context_window,
            reserved_output=self._settings.llm_max_output_tokens,
            system=1200,
            history=1000,
            query=400,
            margin=max(1, int(self._settings.llm_context_window * 0.1)),
        )
        return breakdown.retrieval_limit

    def index_status(self, project_id: str) -> dict[str, Any]:
        manifest = self._indexes.active_manifest(project_id)
        parsed_versions = self.allowed_versions(project_id, None) if manifest else {}
        indexed = set(manifest.version_ids) if manifest else set()
        unindexed = [version for version in parsed_versions if version not in indexed]
        return {
            "project_id": project_id,
            "has_index": manifest is not None,
            "index_id": manifest.index_id if manifest else None,
            "chunk_count": manifest.chunk_count if manifest else 0,
            "embedding_model": manifest.embedding_model if manifest else None,
            "created_at": manifest.created_at.isoformat() if manifest else None,
            "checked_at": utcnow().isoformat(),
            "parsed_version_count": len(parsed_versions),
            "unindexed_parsed_version_count": len(unindexed),
            "stale": manifest is not None and bool(unindexed),
        }


def _to_record(chunk: Chunk, paper_id: str) -> _ChunkRecord:
    try:
        refs = json.loads(chunk.block_refs_json or "[]")
    except json.JSONDecodeError:
        refs = []
    return _ChunkRecord(
        chunk_id=chunk.id,
        document_version_id=chunk.document_version_id,
        paper_id=paper_id,
        chunk_index=chunk.chunk_index,
        section_path=chunk.section_path or "",
        text=chunk.text,
        token_estimate=chunk.token_estimate,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        block_refs=[ref for ref in refs if isinstance(ref, dict)],
    )


# EvidenceRef.quote is capped at 2000 characters (schemas/evidence.py). Real papers have
# blocks longer than that, so a chunk's block span must be clamped before it becomes an
# evidence quote -- otherwise construction raises and the whole search fails.
MAX_QUOTE_CHARS = 2000


def _clamp_quote_span(
    text: str, start: int, end: int, limit: int = MAX_QUOTE_CHARS
) -> tuple[int, int]:
    start = max(0, min(start, len(text)))
    end = max(start, min(end, len(text)))
    if end - start <= limit:
        return start, end
    cut = start + limit
    boundary = text.rfind(" ", start, cut)
    if boundary > start + limit // 2:
        cut = boundary
    return start, cut

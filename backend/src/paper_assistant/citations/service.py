"""Shared citation service for HTTP readers and registered Agent skills."""
from __future__ import annotations

import base64
import hashlib
import json
import uuid
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from paper_assistant.citations.extraction import CitationExtractor
from paper_assistant.citations.location import RESOLVER_VERSION, rank_passages
from paper_assistant.citations.matching import MATCHER_VERSION, confirmed_candidate, rank_candidates
from paper_assistant.core.config import Settings
from paper_assistant.core.errors import ConflictError, NotFoundError, ValidationFailedError
from paper_assistant.core.time import utcnow
from paper_assistant.documents.service import DocumentService
from paper_assistant.infra.citation_models import (
    CitationLink,
    CitationOverride,
    CitationSnapshot,
    CitationTargetLocation,
    ReferenceMatch,
)
from paper_assistant.infra.citation_repository import (
    CitationRepository,
    encode,
    row_values,
    to_view,
)
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Artifact, DocumentVersion, Paper, Project
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.jobs.execution_guard import ExecutionStopped, check_execution
from paper_assistant.jobs.publication import publication
from paper_assistant.providers.protocols import ProviderError
from paper_assistant.retrieval.faiss_index import IndexMismatchError
from paper_assistant.retrieval.index_service import IndexNotReadyError
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.citations import (
    CitationGraphEdge,
    CitationGraphNode,
    CitationGraphReference,
    CitationGraphResponse,
    CitationLinkDetail,
    CitationMentionDetail,
    CitationPageResponse,
    CitationReferenceResponse,
    CitationSnapshotView,
    CitationSpan,
    CitationTargetLocationView,
    PaperMatchCandidate,
    ReferenceEntryView,
    ReferenceMatchView,
)
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.documents import ParsedDocument
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.papers import PaperSummary


def digest(value: object) -> str:
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


class CitationService:
    def __init__(self, database: Database, settings: Settings, store: ArtifactStore,
                 documents: DocumentService, *, retrieval: RetrievalService | None = None) -> None:
        self.database = database
        self.settings = settings
        self.store = store
        self.documents = documents
        self.repository = CitationRepository(database)
        self.retrieval = retrieval

    def _verify_artifacts(self, project_id: str, version: DocumentVersion) -> None:
        expected: list[tuple[str, ArtifactKind, str | None]] = [
            (version.file_key, ArtifactKind.PDF_ORIGINAL, version.sha256)]
        if version.parsed_artifact_id:
            expected.append((version.parsed_artifact_id, ArtifactKind.PARSED_DOCUMENT, None))
        for artifact_id, kind, expected_hash in expected:
            check_execution()
            with self.database.session() as session:
                artifact = session.get(Artifact, artifact_id)
                if artifact is None or artifact.project_id != project_id or artifact.kind != kind.value:
                    raise ConflictError("citation document artifact ownership or kind is invalid")
                digest_expected = artifact.sha256
            if expected_hash is not None and digest_expected != expected_hash:
                raise ConflictError("citation original descriptor differs from document version")
            digest_actual = hashlib.sha256()
            with self.store.resolve(project_id, artifact_id).open("rb") as stream:
                while content := stream.read(1024*1024):
                    check_execution()
                    digest_actual.update(content)
            if digest_actual.hexdigest() != digest_expected:
                raise ConflictError("citation document artifact integrity check failed")

    def source(self, project_id: str, paper_id: str, version_id: str) -> tuple[Paper, DocumentVersion]:
        with self.database.session() as session:
            paper = session.get(Paper, paper_id)
            version = session.get(DocumentVersion, version_id)
            if (paper is None or paper.deleted_at is not None or paper.project_id != project_id
                    or version is None or version.paper_id != paper.id
                    or version.status in {"deleted", "failed"}):
                raise NotFoundError("paper version is unavailable in this project")
            return paper, version

    def checked_snapshot(self, project_id: str, paper_id: str, version_id: str,
                         snapshot_id: str | None = None) -> CitationSnapshotView | None:
        _, version = self.source(project_id, paper_id, version_id)
        snapshot = self.repository.snapshot(project_id, paper_id, version_id, snapshot_id)
        if snapshot_id and snapshot is None:
            raise NotFoundError("citation snapshot is unavailable")
        if snapshot:
            self._verify_artifacts(project_id, version)
            with self.database.session() as session:
                artifact = session.get(Artifact, snapshot.parsed_artifact_id)
                if (version.parsed_artifact_id != snapshot.parsed_artifact_id or artifact is None
                        or artifact.project_id != project_id
                        or artifact.sha256 != snapshot.parsed_artifact_sha256):
                    raise ConflictError("citation snapshot no longer matches parsed text",
                                        details={"reason": "citation_snapshot_stale"})
            payload = self.store.read_bytes(project_id, snapshot.parsed_artifact_id)
            if hashlib.sha256(payload).hexdigest() != snapshot.parsed_artifact_sha256:
                raise ConflictError("citation source integrity check failed")
        return snapshot

    @staticmethod
    def configuration_hash() -> str:
        return digest({"extractor": CitationExtractor.version, "geometry": "1.0.0"})

    def build(self, project_id: str, paper_id: str, version_id: str, *,
              force: bool = False, expected_parsed_artifact_id: str | None = None,
              expected_parsed_artifact_sha256: str | None = None,
              run_id: str | None = None) -> CitationSnapshotView:
        check_execution()
        _, version = self.source(project_id, paper_id, version_id)
        if expected_parsed_artifact_id and version.parsed_artifact_id != expected_parsed_artifact_id:
            raise ConflictError("source changed since citation indexing was requested")
        self._verify_artifacts(project_id, version)
        parsed = self.documents.get_parsed_document(paper_id, version_id)
        assert version.parsed_artifact_id is not None
        payload = self.store.read_bytes(project_id, version.parsed_artifact_id)
        parsed_hash = hashlib.sha256(payload).hexdigest()
        if expected_parsed_artifact_sha256 is not None and parsed_hash != expected_parsed_artifact_sha256:
            raise ConflictError("source bytes changed since citation indexing was requested")
        configuration_hash = self.configuration_hash()
        if run_id is not None:
            pinned = self.repository.run_snapshot(project_id, paper_id, version_id, run_id)
            if pinned is not None:
                if (pinned.parsed_artifact_sha256 != parsed_hash
                        or pinned.configuration_hash != configuration_hash):
                    raise ConflictError("citation run snapshot no longer matches its source or extractor")
                return pinned
        current = self.repository.snapshot(project_id, paper_id, version_id)
        if (not force and current and current.parsed_artifact_sha256 == parsed_hash
                and current.configuration_hash == configuration_hash):
            if run_id is not None:
                self.repository.bind_run(current, run_id)
            return current
        snapshot_id = str(uuid.uuid4())
        original_path, _ = self.documents.open_original(paper_id, version_id)
        extraction = CitationExtractor().extract(parsed, snapshot_id=snapshot_id, pdf_path=original_path)
        self._validate_spans(parsed, extraction.references, extraction.mentions)
        status = "unsupported" if parsed.quality.status == "needs_ocr" else (
            "partial" if parsed.quality.status == "partial"
            or any(link.mapping_status != "resolved" for link in extraction.links)
            or any(ref.parse_status != "parsed" for ref in extraction.references) else "ready")
        check_execution()
        now = utcnow()
        snapshot = CitationSnapshotView(
            id=snapshot_id, project_id=project_id, paper_id=paper_id,
            document_version_id=version_id, parsed_artifact_id=version.parsed_artifact_id,
            parsed_artifact_sha256=parsed_hash, extractor_version=CitationExtractor.version,
            configuration_hash=configuration_hash, status=status,
            diagnostics=extraction.diagnostics, created_at=now, published_at=now,
        )
        return self.repository.publish(snapshot, extraction, run_id=run_id)

    @staticmethod
    def _validate_spans(parsed: ParsedDocument, references: list[ReferenceEntryView],
                        mentions: list[Any]) -> None:
        for entity in [*references, *mentions]:
            parts = entity.source_spans
            if hasattr(entity, "context_spans"):
                parts = [*parts, *entity.context_spans]
            for part in parts:
                block = parsed.block(part.block_id)
                if (block is None or block.page_index != part.page_index
                        or part.end_char > len(block.text)
                        or block.text[part.start_char:part.end_char] != part.quote):
                    raise ConflictError("citation span does not match immutable source")

    @staticmethod
    def _page_slice(items: list[Any], snapshot_id: str, *, scope: str, limit: int,
                    cursor: str | None) -> tuple[list[Any], str | None]:
        if not 1 <= limit <= 200:
            raise ValidationFailedError("invalid citation page limit")
        start = 0
        if cursor:
            try:
                identity, saved_scope, start = json.loads(base64.urlsafe_b64decode(cursor))
                if (identity != snapshot_id or saved_scope != scope
                        or not isinstance(start, int) or start < 0):
                    raise ValueError
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                raise ValidationFailedError("citation cursor does not match request") from exc
        selected = items[start:start+limit]
        following = None
        if start+limit < len(items):
            following = base64.urlsafe_b64encode(
                encode([snapshot_id, scope, start+limit]).encode()).decode()
        return selected, following

    def get_page(self, project_id: str, paper_id: str, version_id: str, *,
                 page_index: int, snapshot_id: str | None = None,
                 limit: int = 200, cursor: str | None = None) -> CitationPageResponse:
        _, version = self.source(project_id, paper_id, version_id)
        if page_index < 0 or (version.page_count is not None and page_index >= version.page_count):
            raise ValidationFailedError("page is outside source PDF")
        snapshot = self.checked_snapshot(project_id, paper_id, version_id, snapshot_id)
        if snapshot is None:
            return CitationPageResponse(paper_id=paper_id, document_version_id=version_id,
                                        snapshot_status="not_ready",
                                        diagnostics=["citation_snapshot_not_built"])
        items, following = self._page_slice(
            self.repository.mentions(snapshot.id, page_index), snapshot.id,
            scope=f"page:{page_index}", limit=limit, cursor=cursor)
        return CitationPageResponse(
            paper_id=paper_id, document_version_id=version_id, snapshot_id=snapshot.id,
            snapshot_status=snapshot.status, mentions=items, next_cursor=following,
            truncated=following is not None, diagnostics=snapshot.diagnostics)

    def get_references(self, project_id: str, paper_id: str, version_id: str, *,
                       snapshot_id: str | None = None, limit: int = 200,
                       cursor: str | None = None) -> CitationReferenceResponse:
        snapshot = self.checked_snapshot(project_id, paper_id, version_id, snapshot_id)
        if snapshot is None:
            raise ConflictError("citation index has not been built", details={"reason": "not_ready"})
        items, following = self._page_slice(
            self.repository.references(snapshot.id), snapshot.id,
            scope="references", limit=limit, cursor=cursor)
        return CitationReferenceResponse(snapshot_id=snapshot.id, items=items,
                                         next_cursor=following, truncated=following is not None)

    def get_detail(self, project_id: str, mention_id: str, *,
                   snapshot_id: str | None = None, include_paragraph: bool = False) -> CitationMentionDetail:
        mention, source = self.repository.mention(project_id, mention_id)
        if snapshot_id and source.id != snapshot_id:
            raise NotFoundError("mention does not belong to requested snapshot")
        self.checked_snapshot(project_id, source.paper_id, source.document_version_id, source.id)
        parsed = self.documents.get_parsed_document(source.paper_id, source.document_version_id)
        self._validate_spans(parsed, [], [mention])
        if include_paragraph:
            contexts: list[CitationSpan] = []
            seen: set[str] = set()
            windowed = False
            for part in mention.source_spans:
                if part.block_id in seen:
                    continue
                seen.add(part.block_id)
                block = parsed.block(part.block_id)
                assert block is not None
                # The immutable ParsedBlock is the existing paragraph unit.
                # Very long paragraphs use an explicit, exact window at the marker.
                start = max(0, min(part.start_char-800, len(block.text)-1600))
                end = min(len(block.text), start+1600)
                windowed = windowed or start > 0 or end < len(block.text)
                contexts.append(CitationSpan(block_id=block.block_id, page_index=block.page_index,
                    start_char=start, end_char=end, quote=block.text[start:end]))
            mention = mention.model_copy(update={"context_spans": contexts,
                "diagnostics": [*mention.diagnostics, *(["paragraph_context_windowed"] if windowed else [])]})
        details = []
        for link in self.repository.links(mention_id):
            reference = None
            match = None
            if link.reference_entry_id:
                reference, owner = self.repository.reference(project_id, link.reference_entry_id)
                if owner.id != source.id:
                    raise ConflictError("citation link crosses snapshots")
                self._validate_spans(parsed, [reference], [])
                match = self.match_reference(project_id, reference)
            details.append(CitationLinkDetail(link=link, reference=reference, match=match))
        with self.database.session() as session:
            pending = session.scalar(select(func.count()).select_from(CitationOverride).where(
                CitationOverride.snapshot_id == source.id, CitationOverride.status == "needs_review")) or 0
        return CitationMentionDetail(source=source, mention=mention, links=details,pending_review_count=pending)

    def _papers(self, project_id: str) -> tuple[list[PaperSummary], int]:
        with self.database.session() as session:
            if session.get(Project, project_id) is None:
                raise NotFoundError("project is unavailable")
            rows = session.scalars(select(Paper).where(
                Paper.project_id == project_id, Paper.deleted_at.is_(None)).order_by(Paper.id)).all()
            identities = [(r.id, r.title, r.authors_json, r.year, r.doi, r.arxiv_id) for r in rows]
            paper_ids = [r.id for r in rows]
        papers = [self.documents.get_paper(paper_id) for paper_id in paper_ids]
        revision = int(digest([MATCHER_VERSION, identities])[:15], 16)
        return papers, revision

    def search(self, project_id: str, reference_id: str, *, query: str | None = None,
               limit: int = 10) -> list[PaperMatchCandidate]:
        reference, source = self.repository.reference(project_id, reference_id)
        self.checked_snapshot(project_id, source.paper_id, source.document_version_id, source.id)
        papers, _ = self._papers(project_id)
        return rank_candidates(reference, papers, query=query, limit=max(1, min(20, limit)))

    def match_reference(self, project_id: str, reference: ReferenceEntryView) -> ReferenceMatchView:
        papers, library_revision = self._papers(project_id)
        visible = {paper.paper_id for paper in papers}
        with self.database.session() as session:
            pending = session.execute(select(CitationOverride.id,CitationOverride.revision).where(
                CitationOverride.snapshot_id == reference.snapshot_id,
                CitationOverride.status == "needs_review",
                or_(CitationOverride.reference_entry_id.is_(None),
                    CitationOverride.reference_entry_id == reference.id)
            ).order_by(CitationOverride.id)).all()
            library_revision = int(digest([library_revision,[list(row) for row in pending]])[:15],16)
            previous_row = session.scalar(select(ReferenceMatch).where(
                ReferenceMatch.reference_entry_id == reference.id,
                ReferenceMatch.project_id == project_id))
            previous = to_view(previous_row, ReferenceMatchView) if previous_row else None
        if previous and previous.library_revision == library_revision:
            return previous
        candidates = rank_candidates(reference, papers)
        selected = confirmed_candidate(candidates)
        target_id, method = selected if selected else (None, "candidate_search")
        status = "matched" if target_id else ("ambiguous" if candidates else "not_found")
        evidence: dict[str, Any] = {"source": "project_metadata"}
        if previous and previous.match_method in {"manual", "manual_rejected", "manual_pending_review"}:
            method = previous.match_method
            target_id = previous.target_paper_id if previous.target_paper_id in visible else None
            status = "rejected" if method == "manual_rejected" else (
                "matched" if target_id else "not_found")
            if method == "manual_pending_review":
                target_id, status = None, "ambiguous"
            evidence = previous.match_evidence
        elif pending:
            # Unresolved carried human decisions must not be replaced by an
            # automatic DOI/title match, nor used to derive a new read grant.
            target_id,status,method = None,"ambiguous","candidate_pending_review"
            evidence = {"source":"project_metadata","reason":"human_review_required"}
        view = ReferenceMatchView(
            id=previous.id if previous else str(uuid.uuid4()), reference_entry_id=reference.id,
            project_id=project_id, target_paper_id=target_id, match_status=status,
            match_method=method, ranking_score=candidates[0].score if candidates else None,
            match_evidence=evidence,
            candidate_papers=[c.model_dump(mode="json") for c in candidates],
            library_revision=library_revision, revision=(previous.revision+1 if previous else 0),
        )
        with publication(self.database, project_id=project_id) as session:
            # Recheck the business identity under the publication write lock.
            # Two first readers can both compute outside this lock; checking
            # their distinct generated UUIDs would insert two competing facts.
            row = session.scalar(select(ReferenceMatch).where(
                ReferenceMatch.reference_entry_id == reference.id,
                ReferenceMatch.project_id == project_id))
            if row is not None and (previous is None or row.id != previous.id):
                return to_view(row, ReferenceMatchView)
            if row is None:
                session.add(ReferenceMatch(**row_values(view, ReferenceMatch)))
            else:
                # A concurrent human decision wins; never overwrite it with an
                # automatic computation based on an earlier read.
                if previous is not None and row.revision != previous.revision:
                    return to_view(row, ReferenceMatchView)
                for name, value in row_values(view, ReferenceMatch).items():
                    setattr(row, name, value)
        return view

    def correct_match(self, project_id: str, reference_id: str, target_paper_id: str | None, *,
                      decision: Literal["confirm", "reject", "clear"], revision: int,
                      reason: str | None = None) -> ReferenceMatchView:
        reference, source = self.repository.reference(project_id, reference_id)
        self.checked_snapshot(project_id, source.paper_id, source.document_version_id, source.id)
        current = self.match_reference(project_id, reference)
        if decision == "confirm":
            if target_paper_id is None:
                raise ValidationFailedError("confirmation requires a target paper")
            paper = self.documents.get_paper(target_paper_id)
            if paper.project_id != project_id:
                raise NotFoundError("target is outside this project")
        with publication(self.database, project_id=project_id) as session:
            return self._publish_match_correction(session,project_id,reference,source,current,
                target_paper_id,decision=decision,revision=revision,reason=reason)

    def _publish_match_correction(self, session: Session, project_id: str,
            reference: ReferenceEntryView, source: CitationSnapshotView, current: ReferenceMatchView,
            target_paper_id: str | None, *, decision: Literal["confirm", "reject", "clear"],
            revision: int, reason: str | None) -> ReferenceMatchView:
        """SQL-only mutation shared by normal correction and atomic review resolution."""
        owner = session.get(Paper,source.paper_id)
        version = session.get(DocumentVersion,source.document_version_id)
        persisted = session.get(CitationSnapshot,source.id)
        if (owner is None or owner.deleted_at is not None or owner.project_id != project_id
                or version is None or version.paper_id != source.paper_id or persisted is None
                or version.status in {"failed","deleted"}
                or version.parsed_artifact_id != source.parsed_artifact_id):
            raise ConflictError("citation source changed before correction publication")
        if decision == "confirm":
            target = session.get(Paper,target_paper_id) if target_paper_id else None
            if target is None or target.deleted_at is not None or target.project_id != project_id:
                raise NotFoundError("target is unavailable in this project")
        row = session.get(ReferenceMatch,current.id)
        if row is None or row.revision != revision or row.reference_entry_id != reference.id:
            raise ConflictError("reference matching changed; reload before editing")
        before = to_view(row,ReferenceMatchView).model_dump(mode="json")
        row.target_paper_id = target_paper_id if decision == "confirm" else None
        row.match_status = "matched" if decision == "confirm" else ("rejected" if decision == "reject" else "not_found")
        row.match_method = "manual" if decision == "confirm" else ("manual_rejected" if decision == "reject" else "candidate_search")
        row.revision += 1
        if decision == "clear":
            row.library_revision = 0
        row.match_evidence_json = encode({"decision":decision,"reason":reason})
        session.add(CitationOverride(snapshot_id=source.id,reference_entry_id=reference.id,
            reference_match_id=row.id,correction_kind="match",before_json=encode(before),
            after_json=encode(to_view(row,ReferenceMatchView).model_dump(mode="json")),
            revision=row.revision,source_fingerprint=digest(reference.raw_text)))
        return to_view(row,ReferenceMatchView)

    def network(self, project_id: str, *, paper_id: str | None = None,
                depth: int = 1, max_nodes: int = 100, max_edges: int = 300,
                allowed_source_paper_ids: set[str] | None = None,
                pinned_snapshots: dict[str, CitationSnapshotView] | None = None) -> CitationGraphResponse:
        if not 1 <= depth <= 2 or not 1 <= max_nodes <= 200 or not 1 <= max_edges <= 500:
            raise ValidationFailedError("citation network exceeds its bounds")
        papers, _ = self._papers(project_id)
        catalog = {paper.paper_id: paper for paper in papers}
        def paper_node(identifier: str) -> CitationGraphNode:
            paper = catalog[identifier]
            return CitationGraphNode(id=identifier, kind="paper", title=paper.title,
                                     paper_id=identifier, authors=paper.authors, year=paper.year)

        if paper_id is not None and paper_id not in catalog:
            raise NotFoundError("root paper is outside this project")
        roots = [paper_id] if paper_id else list(catalog)
        nodes: dict[str, CitationGraphNode] = {}
        edges: dict[tuple[str, str], CitationGraphEdge] = {}
        diagnostics = []
        truncated = False
        pending = [(root, 0) for root in roots]
        visited: set[str] = set()
        while pending:
            current, level = pending.pop(0)
            if current in visited:
                continue
            visited.add(current)
            if current not in nodes:
                if len(nodes) >= max_nodes:
                    truncated = True
                    break
                nodes[current] = paper_node(current)
            if level >= depth or (allowed_source_paper_ids is not None
                                  and current not in allowed_source_paper_ids):
                continue
            pinned = (pinned_snapshots or {}).get(current)
            version = next((v for v in catalog[current].versions
                            if (pinned is None or v.document_version_id == pinned.document_version_id)
                            and v.status not in {"failed", "deleted", "uploaded", "parsing"}), None)
            if version is None:
                diagnostics.append(f"source_not_parsed:{current}")
                continue
            snapshot = self.checked_snapshot(project_id, current, version.document_version_id,
                                               pinned.id if pinned else None)
            if snapshot is None:
                diagnostics.append(f"citation_snapshot_missing:{current}")
                continue
            for mention in self.repository.mentions(snapshot.id):
                for link in self.repository.links(mention.id):
                    reference = None
                    if link.reference_entry_id:
                        reference, owner = self.repository.reference(project_id, link.reference_entry_id)
                        if owner.id != snapshot.id:
                            raise ConflictError("citation link crosses source snapshots")
                        match = self.match_reference(project_id, reference)
                        target = match.target_paper_id
                        if target and target in catalog:
                            target_node = paper_node(target)
                        else:
                            target = f"reference:{reference.id}"
                            target_node = CitationGraphNode(
                                id=target, kind="external_reference",
                                title=reference.title or "题名待核对",
                                authors=reference.authors, year=reference.year,
                                reference_entry_id=reference.id)
                    else:
                        target = f"unresolved:{link.id}"
                        token = link.raw_target_token
                        marker = f"[{token}]" if token.isdecimal() else token
                        target_node = CitationGraphNode(
                            id=target, kind="external_reference",
                            title=f"引用 {marker} · 书目待核对")
                    key = (current, target)
                    if target not in nodes and len(nodes) >= max_nodes:
                        truncated = True
                        continue
                    if key not in edges and len(edges) >= max_edges:
                        truncated = True
                        continue
                    nodes[target] = target_node
                    if key not in edges:
                        edges[key] = CitationGraphEdge(
                            id=digest(key)[:32], source=current, target=target,
                            mention_ids=[], reference_entry_ids=[])
                    edge = edges[key]
                    if mention.id not in edge.mention_ids:
                        edge.mention_ids.append(mention.id)
                    edge.count = len(edge.mention_ids)
                    if reference is not None:
                        if reference.id not in edge.bibliography:
                            edge.bibliography[reference.id] = CitationGraphReference(
                                label=reference.label, authors=reference.authors,
                                year=reference.year, raw_text=reference.raw_text)
                            edge.reference_entry_ids = sorted(edge.bibliography)
                        occurrences = edge.bibliography[reference.id].mention_ids
                        if mention.id not in occurrences:
                            occurrences.append(mention.id)
                    if target in catalog and level+1 < depth:
                        pending.append((target, level+1))
        return CitationGraphResponse(nodes=list(nodes.values()), edges=list(edges.values()),
                                      truncated=truncated, diagnostics=sorted(set(diagnostics)))

    def location_identity(self, project_id: str, link_id: str, target_paper_id: str,
                        target_version_id: str) -> tuple[CitationMentionDetail, CitationLinkDetail, DocumentVersion]:
        """Check source, edge and target metadata without reading target bytes."""
        with self.database.session() as session:
            link = session.get(CitationLink, link_id)
            if link is None:
                raise NotFoundError("citation link is unavailable")
            mention_id = link.mention_id
        detail = self.get_detail(project_id, mention_id)
        selected = next(item for item in detail.links if item.link.id == link_id)
        _, target_version = self.source(project_id, target_paper_id, target_version_id)
        if selected.reference is None or selected.match is None:
            raise ValidationFailedError("unresolved bibliography cannot identify a target")
        possible = {str(p.get("paper_id")) for p in selected.match.candidate_papers}
        if selected.match.target_paper_id:
            possible.add(selected.match.target_paper_id)
        if target_paper_id not in possible:
            raise ValidationFailedError("target is not a match or candidate for this reference")
        return detail, selected, target_version

    def location_source(self, project_id: str, link_id: str, target_paper_id: str,
                        target_version_id: str) -> tuple[CitationMentionDetail, CitationLinkDetail, DocumentVersion]:
        detail, selected, target_version = self.location_identity(
            project_id, link_id, target_paper_id, target_version_id)
        self._verify_artifacts(project_id, target_version)
        return detail, selected, target_version

    def _location_strategy(self, project_id: str) -> tuple[str, str | None, str | None]:
        if not self.settings.citation_semantic_locator_enabled:
            return RESOLVER_VERSION, None, None
        try:
            status = self.retrieval.index_status(project_id) if self.retrieval else {}
        except (OSError, ValueError, IndexMismatchError, IndexNotReadyError):
            # Optional index metadata is not an authority over the verified PDF.
            # ExecutionStopped is deliberately outside this catch.
            return RESOLVER_VERSION+"+hybrid-v1", None, "semantic_index_invalid"
        index_id = status.get("index_id")
        return RESOLVER_VERSION+"+hybrid-v1", str(index_id) if index_id else None, None

    @staticmethod
    def _location_context_hash(detail: CitationMentionDetail, selected: CitationLinkDetail) -> str:
        return digest([detail.source.id,[part.model_dump() for part in detail.mention.context_spans],
            selected.link.mapping_revision,selected.link.reference_entry_id,
            selected.match.id if selected.match else None,
            selected.match.revision if selected.match else None])

    def _validate_target_evidence(self, evidence: EvidenceRef, paper_id: str, version_id: str) -> None:
        # Validate indirect IDs before DocumentService resolves any document.
        if (evidence.source_id != paper_id or evidence.document_version_id != version_id
                or evidence.evidence_id.rsplit(":", 2)[0] != version_id):
            raise ConflictError("recommendation evidence crosses target versions")
        resolved = self.documents.get_evidence_by_id(evidence.evidence_id)
        comparable = resolved.model_copy(update={"support_status": evidence.support_status})
        if comparable.model_dump() != evidence.model_dump():
            raise ConflictError("recommendation evidence differs from its original source")

    def get_location(self, project_id: str, link_id: str, target_paper_id: str,
                     target_version_id: str) -> CitationTargetLocationView | None:
        detail, selected, target = self.location_source(project_id, link_id, target_paper_id, target_version_id)
        context_hash = self._location_context_hash(detail,selected)
        resolver_version, index_id, strategy_error = self._location_strategy(project_id)
        fallback = CitationTargetLocationView(
            id=str(uuid.uuid5(uuid.NAMESPACE_URL, digest([link_id, target_version_id,
                target.parsed_artifact_id, context_hash, resolver_version, index_id]))),
            citation_link_id=link_id, target_paper_id=target_paper_id,
            target_document_version_id=target_version_id, target_parsed_artifact_id=target.parsed_artifact_id,
            source_context_hash=context_hash, resolver_version=resolver_version,
            retrieval_index_id=index_id, location_kind="full_document", status="ready",
            reason_codes=[strategy_error or "cached_recommendation_invalid", "no_reliable_target_span"])
        if strategy_error:
            return fallback
        with self.database.session() as session:
            row = session.scalar(select(CitationTargetLocation).where(
                CitationTargetLocation.citation_link_id == link_id,
                CitationTargetLocation.target_paper_id == target_paper_id,
                CitationTargetLocation.target_document_version_id == target_version_id,
                CitationTargetLocation.source_context_hash == context_hash,
                CitationTargetLocation.resolver_version == resolver_version,
                CitationTargetLocation.retrieval_index_id == index_id,
                CitationTargetLocation.target_parsed_artifact_id == target.parsed_artifact_id,
            ))
            if row is None:
                return None
            try:
                location = to_view(row, CitationTargetLocationView)
            except (ValidationError, ValueError, TypeError):
                return fallback
        try:
            for evidence in location.evidence_refs:
                self._validate_target_evidence(evidence, target_paper_id, target_version_id)
                if evidence.support_status != "unverified":
                    raise ConflictError("a recommendation cannot establish semantic support")
            for candidate in location.candidate_locations:
                evidence = EvidenceRef.model_validate(candidate["evidence_ref"])
                self._validate_target_evidence(evidence, target_paper_id, target_version_id)
                if evidence.support_status != "unverified":
                    raise ConflictError("a recommendation cannot establish semantic support")
        except (ConflictError, NotFoundError, ValidationFailedError, ValidationError, KeyError, TypeError):
            return fallback
        return location

    def compute_location(self, project_id: str, link_id: str, target_paper_id: str,
                         target_version_id: str) -> CitationTargetLocationView:
        check_execution()
        detail, selected, target = self.location_source(
            project_id, link_id, target_paper_id, target_version_id)
        cached = self.get_location(project_id, link_id, target_paper_id, target_version_id)
        transient_failures = {"semantic_retrieval_unavailable", "semantic_index_invalid",
                              "semantic_recommendation_invalid"}
        if cached and not transient_failures.intersection(cached.reason_codes):
            return cached
        self.documents.open_original(target_paper_id, target_version_id)
        context_hash = self._location_context_hash(detail,selected)
        resolver_version, index_id, strategy_error = self._location_strategy(project_id)
        evidence_refs: list[EvidenceRef] = []
        candidates = []
        reasons = ["no_reliable_target_span"]
        invalid_recommendation = strategy_error is not None
        if target.parsed_artifact_id:
            parsed = self.documents.get_parsed_document(target_paper_id, target_version_id)
            query = " ".join(s.quote for s in detail.mention.context_spans)
            if selected.reference and selected.reference.title:
                query += " "+selected.reference.title
            if self.settings.citation_semantic_locator_enabled:
                if strategy_error:
                    reasons.append(strategy_error)
                elif self.retrieval is None or index_id is None:
                    reasons.append("semantic_index_unavailable")
                else:
                    try:
                        bundle = self.retrieval.search(query, project_id=project_id,
                            paper_ids=[target_paper_id], document_version_ids=[target_version_id],
                            corpus_snapshot_id=index_id, top_k=8, token_budget=6000)
                    except IndexNotReadyError:
                        reasons.append("semantic_index_unavailable")
                    except (IndexMismatchError, ValidationError):
                        invalid_recommendation = True
                        reasons.append("semantic_index_invalid")
                    except ExecutionStopped:
                        raise
                    except (ProviderError, RuntimeError, OSError, ImportError):
                        # Optional retrieval may fail independently of verified
                        # PDF navigation; cancellation must never become fallback.
                        reasons.append("semantic_retrieval_unavailable")
                    else:
                        if bundle.insufficient:
                            reasons.append("semantic_evidence_insufficient")
                        for chunk in bundle.chunks:
                            check_execution()
                            if chunk.paper_id != target_paper_id or chunk.document_version_id != target_version_id:
                                invalid_recommendation = True
                                break
                            for evidence in chunk.evidence:
                                try:
                                    self._validate_target_evidence(evidence, target_paper_id, target_version_id)
                                except (ConflictError, NotFoundError, ValidationFailedError):
                                    invalid_recommendation = True
                                    break
                                if ("reference" in chunk.section_path.casefold()
                                        or len(evidence.quote) < 40
                                        or any(e.evidence_id == evidence.evidence_id for e in evidence_refs)):
                                    continue
                                if len(evidence_refs) < 3:
                                    evidence = evidence.model_copy(update={"support_status": "unverified"})
                                    evidence_refs.append(evidence)
                                    candidates.append({"section_path": chunk.section_path,
                                        "score": chunk.score, "method": "hybrid",
                                        "evidence_ref": evidence.model_dump(mode="json")})
                            if invalid_recommendation:
                                break
                        if invalid_recommendation:
                            evidence_refs.clear()
                            candidates.clear()
                            reasons.append("semantic_recommendation_invalid")
                        if evidence_refs:
                            reasons.append("hybrid_recommendation")
            lexical = [] if evidence_refs or invalid_recommendation else rank_passages(parsed, query)
            for block, score in lexical:
                evidence = self.documents.get_evidence_span(
                    target_paper_id, version_id=target_version_id, block_id=block.block_id,
                    start_char=0, end_char=min(len(block.text), 1600))
                evidence = evidence.model_copy(update={"support_status": "unverified"})
                candidates.append({
                    "section_path": block.section_path, "score": score,
                    "evidence_ref": evidence.model_dump(mode="json"),
                })
                if not evidence_refs:
                    evidence_refs.append(evidence)
            if evidence_refs:
                reasons = [r for r in reasons if r != "no_reliable_target_span"]
                if lexical:
                    reasons.append("local_lexical_recommendation")
                reasons.append("citation_intent_not_confirmed")
        else:
            reasons = ["target_not_parsed"]
        if selected.match and selected.match.match_status != "matched":
            reasons.append("unconfirmed_paper_candidate")
        location = CitationTargetLocationView(
            id=str(uuid.uuid5(uuid.NAMESPACE_URL, digest([
                link_id, target_version_id, target.parsed_artifact_id,
                context_hash, resolver_version, index_id]))),
            citation_link_id=link_id, target_paper_id=target_paper_id,
            target_document_version_id=target_version_id,
            target_parsed_artifact_id=target.parsed_artifact_id,
            source_context_hash=context_hash, resolver_version=resolver_version,
            retrieval_index_id=index_id,
            location_kind="recommended" if evidence_refs else "full_document",
            evidence_refs=evidence_refs, candidate_locations=candidates,
            reason_codes=reasons, status="ready",
        )
        check_execution()
        with publication(self.database, project_id=project_id) as session:
            paper = session.get(Paper, target_paper_id)
            current = session.get(DocumentVersion, target_version_id)
            if (paper is None or paper.project_id != project_id or paper.deleted_at is not None
                    or current is None or current.paper_id != target_paper_id
                    or current.status in {"failed", "deleted"}
                    or current.parsed_artifact_id != target.parsed_artifact_id):
                raise ConflictError("target changed before location publication")
            previous = session.get(CitationTargetLocation, location.id)
            if previous is None:
                session.add(CitationTargetLocation(**row_values(location, CitationTargetLocation)))
            else:
                for key, value in row_values(location, CitationTargetLocation).items():
                    setattr(previous, key, value)
        return location

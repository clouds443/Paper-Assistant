"""Immutable citation publication and typed readback."""
from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from typing import Any, TypeVar

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from paper_assistant.citations.extraction import ExtractionResult
from paper_assistant.core.errors import ConflictError, NotFoundError
from paper_assistant.infra.citation_models import (
    CitationDocumentState,
    CitationLink,
    CitationMention,
    CitationMentionPage,
    CitationOverride,
    CitationSnapshot,
    ReferenceEntry,
    ReferenceMatch,
)
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Artifact, DocumentVersion, Paper, Run
from paper_assistant.jobs.publication import publication
from paper_assistant.schemas.citations import (
    CitationLinkView,
    CitationMentionView,
    CitationSnapshotView,
    ReferenceEntryView,
)

View = TypeVar("View", bound=BaseModel)


def encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def to_view(row: object, model: type[View]) -> View:
    values = {}
    for name in model.model_fields:
        if hasattr(row, name):
            values[name] = getattr(row, name)
        elif hasattr(row, name+"_json"):
            values[name] = json.loads(getattr(row, name+"_json"))
    return model.model_validate(values)


def row_values(view: BaseModel, row_type: type[object]) -> dict[str, Any]:
    values = {}
    for key, value in view.model_dump(mode="json").items():
        if hasattr(row_type, key):
            values[key] = value
        elif hasattr(row_type, key+"_json"):
            values[key+"_json"] = encode(value)
    return values


def mapping_view(view: CitationLinkView, override: CitationOverride | None) -> CitationLinkView:
    """Apply an audited sidecar to a copy of the immutable extracted link."""
    if override is None:
        return view
    after = json.loads(override.after_json)
    decision = after.get("decision")
    if decision not in {"confirm","unresolved","clear"}:
        raise ConflictError("mapping correction is corrupt")
    view = view.model_copy(deep=True)
    view.mapping_revision = override.revision
    if decision != "clear":
        view.reference_entry_id = after.get("reference_entry_id")
        view.mapping_status = "resolved" if decision == "confirm" else "unresolved"
        view.mapping_method = "manual"
        view.candidate_reference_ids = []
        view.reason_codes = [] if decision == "confirm" else ["manual_unresolved"]
    return view


class CitationRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def _validate_source(session: Session, snapshot: CitationSnapshotView) -> None:
        version = session.get(DocumentVersion, snapshot.document_version_id)
        paper = session.get(Paper, snapshot.paper_id)
        artifact = session.get(Artifact, snapshot.parsed_artifact_id)
        if (paper is None or paper.deleted_at is not None or paper.project_id != snapshot.project_id
                or version is None or version.paper_id != paper.id
                or version.status in {"failed", "deleted"}):
            raise NotFoundError("citation source is unavailable")
        if (version.parsed_artifact_id != snapshot.parsed_artifact_id or artifact is None
                or artifact.project_id != snapshot.project_id or artifact.kind != "parsed_document"
                or artifact.sha256 != snapshot.parsed_artifact_sha256):
            raise ConflictError("citation source changed before publication",
                                details={"reason": "citation_snapshot_stale"})

    @staticmethod
    def _source_run(session: Session, project_id: str, version_id: str, run_id: str) -> Run:
        run = session.get(Run, run_id)
        if (run is None or run.project_id != project_id
                or run.operation not in {"citation.extract", "document.ingest"}
                or json.loads(run.input_snapshot_json or "{}").get("document_version_id") != version_id):
            raise NotFoundError("citation publication run does not own this source")
        return run

    def run_snapshot(self, project_id: str, paper_id: str, version_id: str,
                      run_id: str) -> CitationSnapshotView | None:
        with self.database.session() as session:
            run = self._source_run(session, project_id, version_id, run_id)
            snapshot_id = json.loads(run.output_refs_json or "{}").get("citation_snapshot_id")
        return self.snapshot(project_id, paper_id, version_id, snapshot_id) if snapshot_id else None

    def _bind_run(self, session: Session, snapshot: CitationSnapshotView, run_id: str | None) -> None:
        if run_id is None:
            return
        run = self._source_run(session, snapshot.project_id, snapshot.document_version_id, run_id)
        outputs = json.loads(run.output_refs_json or "{}")
        if outputs.get("citation_snapshot_id") not in {None, snapshot.id}:
            raise ConflictError("citation run already published a different snapshot")
        outputs["citation_snapshot_id"] = snapshot.id
        run.output_refs_json = encode(outputs)

    def bind_run(self, snapshot: CitationSnapshotView, run_id: str) -> None:
        with publication(self.database, project_id=snapshot.project_id, run_id=run_id) as session:
            self._validate_source(session, snapshot)
            self._bind_run(session, snapshot, run_id)

    @staticmethod
    def _inherit_manual_matches(session: Session, snapshot: CitationSnapshotView,
                                 previous_id: str, references: list[ReferenceEntryView]) -> None:
        """Copy human facts only across an exact, unique immutable source identity.

        This executes inside snapshot publication: no reader sees a new pointer
        before its inherited decisions and audit records have been committed.
        """
        previous = session.get(CitationSnapshot, previous_id)
        if (previous is None or previous.project_id != snapshot.project_id
                or previous.document_version_id != snapshot.document_version_id):
            return
        for pending in session.scalars(select(CitationOverride).where(
                CitationOverride.snapshot_id == previous_id,
                CitationOverride.status == "needs_review")).all():
            after = json.loads(pending.after_json)
            after["previous_review_id"] = pending.id
            session.add(CitationOverride(snapshot_id=snapshot.id,
                correction_kind=pending.correction_kind, before_json=pending.before_json,
                after_json=encode(after), revision=pending.revision,
                source_fingerprint=pending.source_fingerprint, status="needs_review"))
        old_entries = session.scalars(select(ReferenceEntry).where(
            ReferenceEntry.snapshot_id == previous_id)).all()
        old_by_id = {entry.id: entry for entry in old_entries}
        old_keys: dict[str, list[str]] = defaultdict(list)
        new_keys: dict[str, list[ReferenceEntryView]] = defaultdict(list)
        def fingerprint(scope: str, raw: str, spans: str) -> str:
            return hashlib.sha256(encode([scope, raw, json.loads(spans)]).encode()).hexdigest()
        for old in old_entries:
            old_keys[fingerprint(old.bibliography_scope, old.raw_text, old.source_spans_json)].append(old.id)
        for new in references:
            key = fingerprint(new.bibliography_scope, new.raw_text,
                encode([part.model_dump(mode="json") for part in new.source_spans]))
            new_keys[key].append(new)
        old_mentions = {m.id:m for m in session.scalars(select(CitationMention).where(
            CitationMention.snapshot_id == previous_id)).all()}
        new_mentions = {m.id:m for m in session.scalars(select(CitationMention).where(
            CitationMention.snapshot_id == snapshot.id)).all()}
        old_links = session.scalars(select(CitationLink).where(
            CitationLink.mention_id.in_(list(old_mentions)))).all()
        new_links = session.scalars(select(CitationLink).where(
            CitationLink.mention_id.in_(list(new_mentions)))).all()
        def link_key(link: CitationLink, mention: CitationMention) -> str:
            return encode([json.loads(mention.source_spans_json),link.target_ordinal,link.raw_target_token])
        old_link_keys: dict[str,list[CitationLink]] = defaultdict(list)
        new_link_keys: dict[str,list[CitationLink]] = defaultdict(list)
        for link in old_links:
            old_link_keys[link_key(link,old_mentions[link.mention_id])].append(link)
        for link in new_links:
            new_link_keys[link_key(link,new_mentions[link.mention_id])].append(link)
        old_link_by_id = {link.id:link for link in old_links}
        mappings = session.scalars(select(CitationOverride).where(
            CitationOverride.snapshot_id == previous_id,CitationOverride.correction_kind == "mapping",
            CitationOverride.status == "active")).all()
        for mapping in mappings:
            after = json.loads(mapping.after_json)
            if after.get("decision") == "clear":
                continue
            old_link = old_link_by_id.get(mapping.citation_link_id or "")
            key = link_key(old_link,old_mentions[old_link.mention_id]) if old_link else ""
            mapping_replacements = new_link_keys.get(key,[])
            target_reference = None
            if after.get("decision") == "confirm":
                original_reference = old_by_id.get(after.get("reference_entry_id",""))
                if original_reference:
                    ref_key = fingerprint(original_reference.bibliography_scope,
                        original_reference.raw_text,original_reference.source_spans_json)
                    possible = new_keys.get(ref_key,[])
                    if len(old_keys[ref_key]) == 1 and len(possible) == 1:
                        target_reference = possible[0].id
            unique = (previous.parsed_artifact_sha256 == snapshot.parsed_artifact_sha256
                and len(old_link_keys.get(key,[])) == 1 and len(mapping_replacements) == 1
                and (after.get("decision") != "confirm" or target_reference is not None))
            provenance = {**after,"inherited_from_override_id":mapping.id}
            if unique:
                new_link = mapping_replacements[0]
                provenance["reference_entry_id"] = target_reference
                session.add(CitationOverride(snapshot_id=snapshot.id,citation_link_id=new_link.id,
                    reference_entry_id=target_reference,correction_kind="mapping",
                    before_json=encode(to_view(new_link,CitationLinkView).model_dump(mode="json")),
                    after_json=encode(provenance),revision=1,
                    source_fingerprint=hashlib.sha256(encode([snapshot.parsed_artifact_sha256,*json.loads(key)]).encode()).hexdigest()))
            else:
                session.add(CitationOverride(snapshot_id=snapshot.id,correction_kind="mapping",
                    before_json=encode({"link_id":mapping.citation_link_id,**after,
                        "source_spans":json.loads(old_mentions[old_link.mention_id].source_spans_json) if old_link else [],
                        "raw_target_token":old_link.raw_target_token if old_link else None}),
                    after_json=encode({"reason":"source_identity_changed_or_ambiguous"}),revision=0,
                    source_fingerprint=mapping.source_fingerprint,status="needs_review"))
        matches = session.scalars(select(ReferenceMatch).where(
            ReferenceMatch.reference_entry_id.in_(list(old_by_id)),
            ReferenceMatch.match_method.in_(["manual", "manual_rejected"]))).all()
        for old_match in matches:
            old = old_by_id[old_match.reference_entry_id]
            key = fingerprint(old.bibliography_scope, old.raw_text, old.source_spans_json)
            replacements = new_keys.get(key, [])
            before = {"reference_id": old.id, "snapshot_id": previous_id,
                "target_paper_id": old_match.target_paper_id, "decision": old_match.match_method}
            if (previous.parsed_artifact_sha256 != snapshot.parsed_artifact_sha256
                    or len(old_keys[key]) != 1 or len(replacements) != 1):
                session.add(CitationOverride(snapshot_id=snapshot.id, correction_kind="match",
                    before_json=encode(before), after_json=encode({"reason":"source_identity_changed_or_ambiguous"}),
                    revision=0, source_fingerprint=key, status="needs_review"))
                continue
            new = replacements[0]
            evidence = json.loads(old_match.match_evidence_json or "{}")
            evidence.update({"inherited_from_reference_id": old.id,
                "inherited_from_snapshot_id": previous_id})
            copied = ReferenceMatch(id=str(uuid.uuid4()), reference_entry_id=new.id,
                project_id=snapshot.project_id, target_paper_id=old_match.target_paper_id,
                match_status=old_match.match_status, match_method=old_match.match_method,
                ranking_score=old_match.ranking_score, match_evidence_json=encode(evidence),
                candidate_papers_json=old_match.candidate_papers_json,
                library_revision=old_match.library_revision, revision=1)
            session.add(copied)
            session.flush()
            session.add(CitationOverride(snapshot_id=snapshot.id, reference_entry_id=new.id,
                reference_match_id=copied.id, correction_kind="match", before_json=encode(before),
                after_json=encode({"match_id":copied.id,"target_paper_id":copied.target_paper_id,
                    "decision":copied.match_method}), revision=1, source_fingerprint=key))

    def publish(self, snapshot: CitationSnapshotView, result: ExtractionResult, *,
                run_id: str | None = None) -> CitationSnapshotView:
        with publication(self.database, project_id=snapshot.project_id, run_id=run_id) as session:
            self._validate_source(session, snapshot)
            existing = session.get(CitationSnapshot, snapshot.id)
            if existing:
                self._bind_run(session, snapshot, run_id)
                return to_view(existing, CitationSnapshotView)
            row = CitationSnapshot(**row_values(snapshot, CitationSnapshot))
            row.created_at = snapshot.created_at
            row.published_at = None
            row.status = "building"
            session.add(row)
            session.flush()
            for reference in result.references:
                session.add(ReferenceEntry(**row_values(reference, ReferenceEntry)))
            session.flush()
            for mention in result.mentions:
                session.add(CitationMention(**row_values(mention, CitationMention)))
            session.flush()
            for mention in result.mentions:
                for page_index in sorted({part.page_index for part in mention.source_spans}):
                    session.add(CitationMentionPage(mention_id=mention.id, page_index=page_index))
            for link in result.links:
                session.add(CitationLink(**row_values(link, CitationLink)))
            session.flush()
            state = session.get(CitationDocumentState, snapshot.document_version_id)
            if state is not None and state.active_snapshot_id is not None:
                self._inherit_manual_matches(session, snapshot, state.active_snapshot_id, result.references)
            row.status = snapshot.status
            row.published_at = snapshot.published_at
            session.flush()
            if state is None:
                state = CitationDocumentState(document_version_id=snapshot.document_version_id,
                                               active_snapshot_id=snapshot.id, revision=1)
                session.add(state)
            else:
                state.active_snapshot_id = snapshot.id
                state.revision += 1
            session.flush()
            self._bind_run(session, snapshot, run_id)
            return to_view(row, CitationSnapshotView)

    def snapshot(self, project_id: str, paper_id: str, version_id: str,
                 snapshot_id: str | None = None) -> CitationSnapshotView | None:
        with self.database.session() as session:
            if snapshot_id is None:
                state = session.get(CitationDocumentState, version_id)
                snapshot_id = state.active_snapshot_id if state else None
            row = session.get(CitationSnapshot, snapshot_id) if snapshot_id else None
            if row is None:
                return None
            if (row.project_id != project_id or row.paper_id != paper_id
                    or row.document_version_id != version_id or row.published_at is None):
                raise NotFoundError("citation snapshot is unavailable in this scope")
            return to_view(row, CitationSnapshotView)

    def references(self, snapshot_id: str) -> list[ReferenceEntryView]:
        with self.database.session() as session:
            rows = session.scalars(select(ReferenceEntry).where(
                ReferenceEntry.snapshot_id == snapshot_id).order_by(ReferenceEntry.ordinal)).all()
            return [to_view(row, ReferenceEntryView) for row in rows]

    def mentions(self, snapshot_id: str, page_index: int | None = None) -> list[CitationMentionView]:
        with self.database.session() as session:
            query = select(CitationMention).where(CitationMention.snapshot_id == snapshot_id)
            if page_index is not None:
                query = query.join(CitationMentionPage).where(
                    CitationMentionPage.page_index == page_index)
            rows = session.scalars(query).all()
            views = [to_view(row, CitationMentionView) for row in rows]
            return sorted(views, key=lambda m: (
                m.source_spans[0].page_index, m.source_spans[0].block_id,
                m.source_spans[0].start_char))

    def links(self, mention_id: str) -> list[CitationLinkView]:
        with self.database.session() as session:
            rows = session.scalars(select(CitationLink).where(
                CitationLink.mention_id == mention_id).order_by(CitationLink.target_ordinal)).all()
            overrides = session.scalars(select(CitationOverride).where(
                CitationOverride.citation_link_id.in_([row.id for row in rows]),
                CitationOverride.correction_kind == "mapping",CitationOverride.status == "active"
            ).order_by(CitationOverride.revision,CitationOverride.id)).all()
            latest = {item.citation_link_id:item for item in overrides}
            result = []
            for row in rows:
                result.append(mapping_view(to_view(row,CitationLinkView),latest.get(row.id)))
            return result

    def mention(self, project_id: str, mention_id: str) -> tuple[CitationMentionView, CitationSnapshotView]:
        with self.database.session() as session:
            row = session.get(CitationMention, mention_id)
            snapshot = session.get(CitationSnapshot, row.snapshot_id) if row else None
            if row is None or snapshot is None or snapshot.project_id != project_id:
                raise NotFoundError("citation mention is unavailable in this project")
            return to_view(row, CitationMentionView), to_view(snapshot, CitationSnapshotView)

    def reference(self, project_id: str, reference_id: str) -> tuple[ReferenceEntryView, CitationSnapshotView]:
        with self.database.session() as session:
            row = session.get(ReferenceEntry, reference_id)
            snapshot = session.get(CitationSnapshot, row.snapshot_id) if row else None
            if row is None or snapshot is None or snapshot.project_id != project_id:
                raise NotFoundError("reference is unavailable in this project")
            return to_view(row, ReferenceEntryView), to_view(snapshot, CitationSnapshotView)

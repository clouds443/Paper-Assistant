"""Explicit human review of carried corrections; ordinary Agent reads never write here."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from paper_assistant.core.errors import ConflictError, NotFoundError
from paper_assistant.infra.citation_models import (
    CitationLink,
    CitationMention,
    CitationOverride,
    CitationSnapshot,
)
from paper_assistant.infra.citation_repository import encode, mapping_view, to_view
from paper_assistant.infra.models import DocumentVersion, Paper
from paper_assistant.jobs.publication import publication
from paper_assistant.schemas.citations import (
    CitationLinkView,
    CitationMappingCandidate,
    CitationMappingCandidatePage,
    CitationMappingCorrection,
    CitationMappingReviewRequest,
    CitationMatchReviewRequest,
    CitationMentionView,
    CitationReviewPage,
    CitationReviewResolution,
    CitationReviewView,
    CitationSnapshotView,
)

if TYPE_CHECKING:
    from paper_assistant.citations.service import CitationService


class CitationCorrections:
    def __init__(self, service: CitationService):
        self.service = service

    def mapping_candidates(
        self, project_id: str, snapshot_id: str, *, limit: int = 50, cursor: str | None = None
    ) -> CitationMappingCandidatePage:
        self.source(project_id, snapshot_id)
        with self.service.database.session() as session:
            rows = session.execute(
                select(CitationLink, CitationMention)
                .join(CitationMention, CitationMention.id == CitationLink.mention_id)
                .where(CitationMention.snapshot_id == snapshot_id)
            ).all()
            overrides = session.scalars(
                select(CitationOverride)
                .where(
                    CitationOverride.snapshot_id == snapshot_id,
                    CitationOverride.correction_kind == "mapping",
                    CitationOverride.status == "active",
                )
                .order_by(CitationOverride.revision, CitationOverride.id)
            ).all()
            latest = {override.citation_link_id: override for override in overrides}
            items = []
            for link, mention in rows:
                view = to_view(mention, CitationMentionView)
                items.append(
                    CitationMappingCandidate(
                        link=mapping_view(to_view(link, CitationLinkView), latest.get(link.id)),
                        mention_id=mention.id,
                        marker_text=view.marker_text,
                        source_spans=view.source_spans,
                        context_spans=view.context_spans,
                    )
                )
        items.sort(
            key=lambda item: (
                item.source_spans[0].page_index,
                item.source_spans[0].block_id,
                item.source_spans[0].start_char,
                item.link.target_ordinal,
            )
        )
        selected, next_cursor = self.service._page_slice(
            items,
            snapshot_id,
            scope="mapping_candidates",
            limit=max(1, min(limit, 100)),
            cursor=cursor,
        )
        return CitationMappingCandidatePage(
            snapshot_id=snapshot_id, items=selected, next_cursor=next_cursor
        )

    def correct_mapping(
        self, project_id: str, link_id: str, payload: CitationMappingCorrection
    ) -> CitationLinkView:
        source, mention_spans = self._prepare_mapping(project_id, link_id, payload)
        with publication(self.service.database, project_id=project_id) as session:
            return self._publish_mapping(
                session, project_id, link_id, payload, source, mention_spans
            )

    def _prepare_mapping(
        self, project_id: str, link_id: str, payload: CitationMappingCorrection
    ) -> tuple[CitationSnapshotView, list[dict[str, object]]]:
        source = self.source(project_id, payload.snapshot_id)
        with self.service.database.session() as session:
            raw = session.get(CitationLink, link_id)
            mention = session.get(CitationMention, raw.mention_id) if raw else None
            if raw is None or mention is None or mention.snapshot_id != source.id:
                raise NotFoundError("link is outside the selected source snapshot")
            mention_spans = json.loads(mention.source_spans_json)
        if payload.reference_entry_id:
            _, owner = self.service.repository.reference(project_id, payload.reference_entry_id)
            if owner.id != source.id:
                raise NotFoundError("mapping entry belongs to another snapshot")
        return source, mention_spans

    def _publish_mapping(
        self,
        session: Session,
        project_id: str,
        link_id: str,
        payload: CitationMappingCorrection,
        source: CitationSnapshotView,
        mention_spans: list[dict[str, object]],
    ) -> CitationLinkView:
        version = session.get(DocumentVersion, source.document_version_id)
        paper = session.get(Paper, source.paper_id)
        if (
            version is None
            or version.status in {"failed", "deleted"}
            or version.parsed_artifact_id != source.parsed_artifact_id
            or paper is None
            or paper.project_id != project_id
            or paper.deleted_at is not None
        ):
            raise ConflictError("mapping source changed before publication")
        previous = session.scalar(
            select(CitationOverride)
            .where(
                CitationOverride.citation_link_id == link_id,
                CitationOverride.correction_kind == "mapping",
                CitationOverride.status == "active",
            )
            .order_by(CitationOverride.revision.desc())
        )
        revision = previous.revision if previous else 0
        if revision != payload.revision:
            raise ConflictError("mapping changed; reload before editing")
        raw_link = session.get(CitationLink, link_id)
        if raw_link is None:
            raise NotFoundError("mapping link disappeared before publication")
        original = to_view(raw_link, CitationLinkView)
        current = mapping_view(original, previous)
        if previous:
            previous.status = "superseded"
        from paper_assistant.citations.service import digest

        correction = CitationOverride(
            snapshot_id=source.id,
            citation_link_id=link_id,
            reference_entry_id=payload.reference_entry_id,
            correction_kind="mapping",
            before_json=encode(current.model_dump(mode="json")),
            after_json=encode(
                {
                    "decision": payload.decision,
                    "reference_entry_id": payload.reference_entry_id,
                    "reason": payload.reason,
                }
            ),
            revision=revision + 1,
            source_fingerprint=digest(
                [
                    source.parsed_artifact_sha256,
                    mention_spans,
                    current.target_ordinal,
                    current.raw_target_token,
                ]
            ),
        )
        session.add(correction)
        result = mapping_view(original, correction)
        return result

    def source(self, project_id: str, snapshot_id: str) -> CitationSnapshotView:
        with self.service.database.session() as session:
            row = session.get(CitationSnapshot, snapshot_id)
            if row is None or row.project_id != project_id or row.published_at is None:
                raise NotFoundError("citation snapshot is unavailable in this project")
            source = to_view(row, CitationSnapshotView)
        self.service.checked_snapshot(
            project_id, source.paper_id, source.document_version_id, source.id
        )
        return source

    def pending(
        self, project_id: str, snapshot_id: str, *, limit: int = 50, cursor: str | None = None
    ) -> CitationReviewPage:
        self.source(project_id, snapshot_id)
        with self.service.database.session() as session:
            rows = session.scalars(
                select(CitationOverride)
                .where(
                    CitationOverride.snapshot_id == snapshot_id,
                    CitationOverride.status == "needs_review",
                )
                .order_by(CitationOverride.id)
            ).all()
            items = [to_view(row, CitationReviewView) for row in rows]
        page, next_cursor = self.service._page_slice(
            items, snapshot_id, scope="reviews", limit=max(1, min(limit, 100)), cursor=cursor
        )
        return CitationReviewPage(snapshot_id=snapshot_id, items=page, next_cursor=next_cursor)

    def resolve(
        self, project_id: str, review_id: str, payload: CitationReviewResolution
    ) -> CitationReviewView:
        source = self.source(project_id, payload.snapshot_id)
        with self.service.database.session() as session:
            review = session.get(CitationOverride, review_id)
            if review is None or review.snapshot_id != source.id:
                raise NotFoundError("review does not belong to the selected snapshot")
            if review.status != "needs_review" or review.revision != payload.revision:
                raise ConflictError("review changed; reload before resolving")
            correction_kind = review.correction_kind
        request = payload.request
        reference = current = None
        mapping = None
        mapping_spans: list[dict[str, object]] = []
        if isinstance(request, CitationMatchReviewRequest):
            if correction_kind != "match":
                raise ConflictError("this review requires a different correction operation")
            reference, owner = self.service.repository.reference(
                project_id, request.reference_entry_id
            )
            if owner.id != source.id:
                raise NotFoundError("reference is outside the selected review snapshot")
            current = self.service.match_reference(project_id, reference)
            if current.revision != request.match_revision:
                raise ConflictError("reference matching changed; reload before resolving")
        elif isinstance(request, CitationMappingReviewRequest):
            if correction_kind != "mapping":
                raise ConflictError("this review requires a different correction operation")
            mapping = CitationMappingCorrection(
                snapshot_id=source.id,
                reference_entry_id=request.reference_entry_id,
                decision=request.decision,
                revision=request.mapping_revision,
                reason=request.reason,
            )
            _, mapping_spans = self._prepare_mapping(project_id, request.link_id, mapping)
        with publication(self.service.database, project_id=project_id) as session:
            row = session.get(CitationOverride, review_id)
            if (
                row is None
                or row.snapshot_id != source.id
                or row.status != "needs_review"
                or row.revision != payload.revision
            ):
                raise ConflictError("review changed before publication")
            if isinstance(request, CitationMatchReviewRequest):
                assert reference is not None and current is not None
                self.service._publish_match_correction(
                    session,
                    project_id,
                    reference,
                    source,
                    current,
                    request.target_paper_id,
                    decision=request.decision,
                    revision=request.match_revision,
                    reason=request.reason,
                )
            elif isinstance(request, CitationMappingReviewRequest):
                assert mapping is not None
                self._publish_mapping(
                    session, project_id, request.link_id, mapping, source, mapping_spans
                )
            # Multiple legacy conflicting facts are one logical review group.
            # Preserve every before payload; resolve only this source identity.
            related = session.scalars(
                select(CitationOverride).where(
                    CitationOverride.snapshot_id == source.id,
                    CitationOverride.status == "needs_review",
                    CitationOverride.source_fingerprint == row.source_fingerprint,
                    CitationOverride.reference_entry_id == row.reference_entry_id,
                    CitationOverride.correction_kind == row.correction_kind,
                )
            ).all()
            for item in related:
                after = json.loads(item.after_json)
                after["resolution"] = request.model_dump(mode="json")
                item.after_json = encode(after)
                item.status = "dismissed" if request.kind == "dismiss" else "resolved"
                item.revision += 1
            session.flush()
            return to_view(row, CitationReviewView)

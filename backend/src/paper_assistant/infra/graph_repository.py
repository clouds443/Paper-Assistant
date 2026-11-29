"""SQLite persistence for knowledge graphs and reviews.

Tables ``graph_nodes``/``graph_edges``/``reviews`` back the design's "first version
uses SQLite" decision; the earlier JSON-snapshot artifact is no longer written.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime

from sqlalchemy import and_, func, or_, select

from paper_assistant.core.errors import ConflictError, NotFoundError, ValidationFailedError
from paper_assistant.infra.database import Database
from paper_assistant.infra.graph_models import GraphEdgeRow, GraphNodeRow, ReviewRow
from paper_assistant.jobs.publication import publication
from paper_assistant.schemas.common import Page
from paper_assistant.schemas.graph import GraphEdge, GraphNode, KnowledgeGraph
from paper_assistant.schemas.review import ReviewDocument, ReviewHistoryItem, ReviewSelector


class GraphRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def replace(self, graph: KnowledgeGraph) -> None:
        """Store a graph, replacing any previous snapshot of the project."""
        with publication(self._database, project_id=graph.project_id) as session:
            for row in session.execute(
                select(GraphEdgeRow).where(GraphEdgeRow.project_id == graph.project_id)
            ).scalars():
                session.delete(row)
            for node_row in session.execute(
                select(GraphNodeRow).where(GraphNodeRow.project_id == graph.project_id)
            ).scalars():
                session.delete(node_row)
            session.flush()

            for node in graph.nodes:
                session.add(
                    GraphNodeRow(
                        id=node.node_id,
                        project_id=graph.project_id,
                        type=node.type,
                        label=node.label,
                        canonical_key=node.canonical_key,
                        evidence_ids_json=json.dumps(node.evidence_ids, ensure_ascii=False),
                        paper_id=node.paper_id,
                        status=node.status,
                    )
                )
            session.flush()
            for edge in graph.edges:
                session.add(
                    GraphEdgeRow(
                        id=edge.edge_id,
                        project_id=graph.project_id,
                        source_id=edge.source_id,
                        target_id=edge.target_id,
                        type=edge.type,
                        evidence_ids_json=json.dumps(edge.evidence_ids, ensure_ascii=False),
                        source_level=edge.source_level,
                        status=edge.status,
                    )
                )

    def load(self, project_id: str) -> KnowledgeGraph | None:
        with self._database.session() as session:
            nodes = (
                session.execute(
                    select(GraphNodeRow).where(GraphNodeRow.project_id == project_id)
                )
                .scalars()
                .all()
            )
            if not nodes:
                return None
            edges = (
                session.execute(
                    select(GraphEdgeRow).where(GraphEdgeRow.project_id == project_id)
                )
                .scalars()
                .all()
            )
            return KnowledgeGraph(
                project_id=project_id,
                nodes=[
                    GraphNode(
                        node_id=row.id,
                        type=row.type,  # type: ignore[arg-type]
                        label=row.label,
                        canonical_key=row.canonical_key,
                        evidence_ids=json.loads(row.evidence_ids_json or "[]"),
                        paper_id=row.paper_id,
                        status=row.status,  # type: ignore[arg-type]
                    )
                    for row in nodes
                ],
                edges=[
                    GraphEdge(
                        edge_id=row.id,
                        source_id=row.source_id,
                        target_id=row.target_id,
                        type=row.type,  # type: ignore[arg-type]
                        evidence_ids=json.loads(row.evidence_ids_json or "[]"),
                        source_level=row.source_level,  # type: ignore[arg-type]
                        status=row.status,  # type: ignore[arg-type]
                    )
                    for row in edges
                ],
            )


class ReviewRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def next_revision(self, project_id: str, topic: str) -> int:
        with self._database.session() as session:
            revisions = session.execute(
                select(ReviewRow.revision).where(
                    ReviewRow.project_id == project_id, ReviewRow.topic == topic
                )
            ).scalars()
            return max(list(revisions) or [0]) + 1

    def publish(self, document: ReviewDocument) -> ReviewDocument:
        """Allocate the final revision after generation, under the publication fence."""
        with publication(self._database, project_id=document.project_id) as session:
            last = session.scalar(select(func.max(ReviewRow.revision)).where(
                ReviewRow.project_id == document.project_id, ReviewRow.topic == document.topic,
            )) or 0
            document = document.model_copy(update={"revision": last + 1})
            self.save(review_id=document.review_id, project_id=document.project_id,
                      topic=document.topic, corpus_snapshot_id=document.corpus_snapshot_id,
                      revision=document.revision, document=document.model_dump(mode="json"))
            return document

    def exact(self, project_id: str, selector: ReviewSelector) -> dict[str, object]:
        with self._database.session() as session:
            row = session.get(ReviewRow, selector.review_id)
            if row is None or row.project_id != project_id or (
                selector.topic is not None and row.topic != selector.topic
            ):
                raise NotFoundError("review not found in this project and topic")
            if row.revision != selector.revision:
                raise ConflictError("review revision does not match", details={"reason": "review_revision_mismatch"})
            try:
                doc = ReviewDocument.model_validate_json(row.document_json)
            except ValueError as exc:
                raise ConflictError("stored review is unavailable", details={"reason": "review_corrupt"}) from exc
            if (doc.review_id, doc.project_id, doc.topic, doc.revision, doc.corpus_snapshot_id) != (
                row.id, row.project_id, row.topic, row.revision, row.corpus_snapshot_id,
            ):
                raise ConflictError("stored review identity mismatch", details={"reason": "review_identity_mismatch"})
            return doc.model_dump(mode="json")

    def list_page(self, project_id: str, *, topic: str | None = None,
                  limit: int = 25, cursor: str | None = None) -> Page[ReviewHistoryItem]:
        statement = select(ReviewRow).where(ReviewRow.project_id == project_id)
        if topic is not None:
            statement = statement.where(ReviewRow.topic == topic)
        if cursor:
            try:
                scope, cursor_topic, created, identity = json.loads(base64.urlsafe_b64decode(cursor))
                if scope != project_id or cursor_topic != topic:
                    raise ValueError("cursor scope mismatch")
                created_at = datetime.fromisoformat(created)
                if not isinstance(identity, str):
                    raise ValueError("cursor identity invalid")
            except (ValueError, TypeError) as exc:
                raise ValidationFailedError("invalid review history cursor") from exc
            statement = statement.where(or_(ReviewRow.created_at < created_at,
                and_(ReviewRow.created_at == created_at, ReviewRow.id < identity)))
        with self._database.session() as session:
            rows = list(session.scalars(statement.order_by(ReviewRow.created_at.desc(), ReviewRow.id.desc()).limit(limit + 1)))
            items = [ReviewHistoryItem(review_id=row.id, project_id=row.project_id,
                topic=row.topic, revision=row.revision, corpus_snapshot_id=row.corpus_snapshot_id,
                created_at=row.created_at, paper_count=len(json.loads(row.document_json).get("matrix", [])))
                for row in rows[:limit]]
            next_cursor = None
            if len(rows) > limit:
                row = rows[limit - 1]
                next_cursor = base64.urlsafe_b64encode(json.dumps([
                    project_id, topic, row.created_at.isoformat(), row.id,
                ]).encode()).decode()
            return Page(items=items, next_cursor=next_cursor)

    def save(
        self,
        *,
        review_id: str,
        project_id: str,
        topic: str,
        corpus_snapshot_id: str | None,
        revision: int,
        document: dict[str, object],
    ) -> None:
        with publication(self._database, project_id=project_id) as session:
            session.add(
                ReviewRow(
                    id=review_id,
                    project_id=project_id,
                    topic=topic,
                    corpus_snapshot_id=corpus_snapshot_id,
                    revision=revision,
                    document_json=json.dumps(document, ensure_ascii=False, sort_keys=True),
                )
            )

    def latest(self, project_id: str, topic: str | None = None) -> dict[str, object] | None:
        with self._database.session() as session:
            statement = select(ReviewRow).where(ReviewRow.project_id == project_id)
            if topic:
                statement = statement.where(ReviewRow.topic == topic)
            row = session.execute(
                statement.order_by(ReviewRow.revision.desc()).limit(1)
            ).scalar_one_or_none()
            if row is None:
                return None
            payload = json.loads(row.document_json)
            return payload if isinstance(payload, dict) else None

"""Build an export document from a stored review.

Shared by the HTTP export route and the ``report.export`` skill so both produce the same
sections, paragraphs, evidence ids and sources from the same revision.
"""

from __future__ import annotations

from paper_assistant.exports.bibliography import SourceMetadata
from paper_assistant.exports.html import SectionView
from paper_assistant.exports.service import ExportDocument
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Paper
from paper_assistant.research.presentation import render_claims
from paper_assistant.research.review_selection import review_digest
from paper_assistant.schemas.review import ReviewDocument, ReviewSelector


def build_export_document(
    project_id: str,
    review: ReviewDocument,
    *,
    database: Database,
    title: str | None = None,
) -> ExportDocument:
    sections = [
        SectionView(
            title=section.title,
            paragraphs=[render_claims(section.claims, limit=6000)],
            claims=[
                {
                    "kind": claim.kind,
                    "support_status": claim.support_status,
                    "text": claim.text,
                    "evidence_labels": "、".join(claim.evidence_ids[:3]) or "无证据",
                }
                for claim in section.claims
            ],
        )
        for section in review.sections
    ]
    document = ExportDocument(
        project_id=project_id,
        title=title or f"综述：{review.topic}",
        subtitle=f"覆盖 {len(review.matrix)} 篇论文",
        revision=f"r{review.revision}",
        summary="；".join(review.themes) or review.topic,
        sections=sections,
        evidence=review.evidence,
        warnings=review.warnings,
        source_review=ReviewSelector(review_id=review.review_id, revision=review.revision, topic=review.topic),
        validated_sha256=review_digest(review),
        corpus_snapshot_id=review.corpus_snapshot_id,
        matrix=review.matrix,
    )
    with database.session() as session:
        papers = {
            row.id: row for row in session.query(Paper).filter(Paper.project_id == project_id).all()
        }
    document.sources = [
        SourceMetadata(
            source_id=row.paper_id,
            title=paper.title,
            authors=[
                name for name in paper.authors_json.strip("[]").replace('"', "").split(",") if name
            ],
            year=paper.year,
            doi=paper.doi,
            arxiv_id=paper.arxiv_id,
        )
        for row in review.matrix
        if (paper := papers.get(row.paper_id)) is not None
    ]
    document.paper_titles = {item.source_id: item.title for item in document.sources}
    return document

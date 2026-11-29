"""One original-source revalidation boundary for reads and both export entry points."""
from __future__ import annotations

import hashlib
import json

from paper_assistant.core.errors import ConflictError, NotFoundError
from paper_assistant.documents.service import DocumentService
from paper_assistant.infra.database import Database
from paper_assistant.infra.graph_repository import ReviewRepository
from paper_assistant.research.review_validation import validate_saved_review
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.review import ReviewDocument, ReviewSelector, SelectedReview


def review_digest(review: ReviewDocument) -> str:
    return hashlib.sha256(json.dumps(review.model_dump(mode="json"), sort_keys=True,
                                    ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def select_saved_review(
    project_id: str, *, database: Database, documents: DocumentService,
    retrieval: RetrievalService, review_id: str | None = None,
    review_revision: int | None = None, topic: str | None = None,
    expected_sha256: str | None = None,
) -> SelectedReview:
    repository = ReviewRepository(database)
    stored: dict[str, object] | None
    if review_id is not None and review_revision is not None:
        stored = repository.exact(project_id, ReviewSelector(
            review_id=review_id, revision=review_revision, topic=topic))
    else:
        stored = repository.latest(project_id, topic)
        if stored is None:
            raise NotFoundError("no review to export yet; build one first")
        # Legacy selection still verifies row/document identity using the same boundary.
        doc = ReviewDocument.model_validate(stored)
        stored = repository.exact(project_id, ReviewSelector(
            review_id=doc.review_id, revision=doc.revision, topic=topic))
    review = validate_saved_review(ReviewDocument.model_validate(stored), documents,
                                   retrieval.allowed_versions(project_id, None))
    digest = review_digest(review)
    if expected_sha256 is not None and expected_sha256 != digest:
        raise ConflictError("review source validation changed; reload this exact revision before exporting",
                            details={"reason": "review_revalidation_changed"})
    return SelectedReview(review=review, validated_sha256=digest)

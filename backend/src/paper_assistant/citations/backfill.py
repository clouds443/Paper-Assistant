"""Bounded old-document backfill; each version is an independent durable job."""
from __future__ import annotations

import base64
import json
from typing import Literal

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import aliased

from paper_assistant.citations.extraction import CitationExtractor
from paper_assistant.citations.jobs import CITATION_EXTRACT_OPERATION
from paper_assistant.citations.service import CitationService, digest
from paper_assistant.core.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    ValidationFailedError,
)
from paper_assistant.infra.models import Artifact, DocumentVersion, Paper, Project, Run
from paper_assistant.jobs.publication import publication
from paper_assistant.jobs.service import JobService, request_fingerprint, to_run_summary
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.runs import RunSummary


class BackfillItem(Contract):
    paper_id: str
    document_version_id: str
    parsed_artifact_id: str
    action: Literal["would_queue", "queued", "existing_run", "already_current", "error"]
    run_id: str | None = None
    run_status: str | None = None
    snapshot_id: str | None = None
    citation_status: str | None = None
    error_code: str | None = None
    message: str | None = None


class BackfillPage(Contract):
    project_id: str
    dry_run: bool
    all_versions: bool
    extractor_version: str
    items: list[BackfillItem] = Field(default_factory=list)
    next_cursor: str | None = None


def submit_citation_index(service: CitationService, jobs: JobService, project_id: str,
                          paper_id: str, version_id: str, *, force: bool = False,
                          retry_failed: bool = False) -> RunSummary:
    _, version = service.source(project_id, paper_id, version_id)
    if version.parsed_artifact_id is None:
        raise ConflictError("source PDF has not been parsed", details={"reason": "not_ready"})
    with service.database.session() as session:
        artifact = session.get(Artifact, version.parsed_artifact_id)
        if artifact is None or artifact.project_id != project_id or artifact.kind != "parsed_document":
            raise ConflictError("citation source artifact is unavailable")
        artifact_hash = artifact.sha256
    payload = {"paper_id": paper_id, "document_version_id": version.id,
               "parsed_artifact_id": version.parsed_artifact_id,
               "parsed_artifact_sha256": artifact_hash,
               "extractor_version": CitationExtractor.version,
               "configuration_hash": service.configuration_hash(), "force": force}
    fingerprint = request_fingerprint(CITATION_EXTRACT_OPERATION, "citation.index", payload)
    key = "citation:"+digest(payload)
    # Serialize the latest-attempt read with receipt publication. No PDF parsing,
    # hashing, network request or queued child execution takes place in this lock.
    with publication(service.database, project_id=project_id) as session:
        latest = session.scalar(select(Run).where(
            Run.project_id == project_id, Run.operation == CITATION_EXTRACT_OPERATION,
            Run.request_hash == fingerprint).order_by(Run.created_at.desc(), Run.id.desc()).limit(1))
        if not force and latest is not None:
            if not retry_failed or latest.status not in {"failed", "cancelled"}:
                return to_run_summary(latest)
            key += ":after:"+latest.id
        return jobs.submit(project_id=project_id, operation=CITATION_EXTRACT_OPERATION,
            task_type="citation.index", payload=payload, idempotency_key=None if force else key)


def backfill_page(service: CitationService, jobs: JobService, project_id: str, *,
                  dry_run: bool = True, all_versions: bool = False, limit: int = 50,
                  cursor: str | None = None, force: bool = False,
                  retry_failed: bool = False) -> BackfillPage:
    if not 1 <= limit <= 100:
        raise ValidationFailedError("backfill page size must be between one and one hundred")
    after = ""
    if cursor:
        try:
            if len(cursor) > 2048:
                raise ValueError
            scope, versions, after = json.loads(base64.urlsafe_b64decode(cursor))
            if scope != project_id or versions is not all_versions or not isinstance(after, str):
                raise ValueError
        except (ValueError, TypeError, UnicodeError) as exc:
            raise ValidationFailedError("backfill cursor does not match this project or version mode") from exc
    with service.database.session() as session:
        if session.get(Project, project_id) is None:
            raise NotFoundError("project not found")
        query = select(DocumentVersion).join(Paper, DocumentVersion.paper_id == Paper.id).where(
            Paper.project_id == project_id, Paper.deleted_at.is_(None),
            DocumentVersion.parsed_artifact_id.is_not(None),
            DocumentVersion.status.not_in(["failed", "deleted"]), DocumentVersion.id > after)
        if not all_versions:
            newer = aliased(DocumentVersion)
            newest = select(newer.id).where(newer.paper_id == DocumentVersion.paper_id,
                newer.parsed_artifact_id.is_not(None), newer.status.not_in(["failed", "deleted"])
            ).order_by(newer.created_at.desc(), newer.id.desc()).limit(1).correlate(DocumentVersion).scalar_subquery()
            query = query.where(DocumentVersion.id == newest)
        versions_page = session.scalars(query.order_by(DocumentVersion.id).limit(limit+1)).all()
    result = BackfillPage(project_id=project_id, dry_run=dry_run, all_versions=all_versions,
                          extractor_version=CitationExtractor.version)
    for version in versions_page[:limit]:
        assert version.parsed_artifact_id is not None
        item = BackfillItem(paper_id=version.paper_id, document_version_id=version.id,
                            parsed_artifact_id=version.parsed_artifact_id, action="would_queue")
        try:
            current = service.repository.snapshot(project_id, version.paper_id, version.id)
            if (not force and current and current.parsed_artifact_id == version.parsed_artifact_id
                    and current.configuration_hash == service.configuration_hash()):
                service.checked_snapshot(project_id, version.paper_id, version.id, current.id)
                item.action, item.snapshot_id = "already_current", current.id
                item.citation_status = current.status
            elif not dry_run:
                run = submit_citation_index(service, jobs, project_id, version.paper_id,
                                             version.id, force=force, retry_failed=retry_failed)
                item.action, item.run_id, item.run_status = "queued", run.run_id, run.status
                if run.status not in {"queued", "running"}:
                    item.action = "existing_run"
        except AppError as exc:
            item.action, item.error_code, item.message = "error", exc.code.value, exc.message
        result.items.append(item)
    if len(versions_page) > limit:
        result.next_cursor = base64.urlsafe_b64encode(json.dumps(
            [project_id, all_versions, versions_page[limit-1].id]).encode()).decode()
    return result

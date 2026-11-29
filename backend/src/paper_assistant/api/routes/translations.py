"""Published bilingual artifacts, scoped to the owning project and document version."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from paper_assistant.agent.step_repository import StepRepository
from paper_assistant.api.deps import get_artifact_store, get_database, get_document_service
from paper_assistant.core.errors import NotFoundError
from paper_assistant.documents.service import DocumentService
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Artifact
from paper_assistant.infra.storage import ArtifactNotFoundError, ArtifactStore
from paper_assistant.research.translation_reader_checkpoint import latest_translation_checkpoint
from paper_assistant.research.translation_reviews import build_translation_reviews
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.translation_artifacts import TranslationList

router = APIRouter(tags=["translations"])


def _legacy_reviews(
    database: Database, store: ArtifactStore, project_id: str, artifact_id: str, run_id: str | None,
    metadata: dict[str, Any], mapping: dict[str, Any],
) -> list[dict[str, Any]]:
    """Read old receipts in place. A different run attempt or manifest cannot supply locations."""
    regions: dict[str, dict[str, Any]] = {}
    units = []
    manifest_id = metadata.get("manifest_artifact_id")
    if manifest_id and mapping.get("manifest_artifact_id") == manifest_id:
        try:
            manifest = store.read_json(project_id, manifest_id)
        except (ArtifactNotFoundError, json.JSONDecodeError):
            manifest = {}
        if all(manifest.get(k) == metadata.get(k) for k in (
                "paper_id", "document_version_id", "target_language", "operation_id", "manifest_sha256")):
            regions.update((r["block_id"], r) for r in manifest.get("regions", []) if r.get("block_id"))
            units = manifest.get("units", [])
    warnings: list[str] = []
    if run_id:
        for step in StepRepository(database, store).list_for_run(run_id):
            result = step.result
            if (step.project_id == project_id and step.skill_id == "paper.translate" and isinstance(result, dict)
                    and result.get("alignment_artifact_id") == artifact_id
                    and all(result.get(k) == metadata.get(k) for k in (
                        "paper_id", "document_version_id", "pdf_artifact_id", "target_language"))):
                warnings.extend([*step.warnings, *result.get("warnings", [])])
                for segment in result.get("segments", []):
                    block = segment.get("block_id")
                    if block:
                        regions.setdefault(block, {"block_id": block, "source_text": segment.get("original"),
                                                   "page_index": segment.get("page_index")})
    pairs = {(p.get("source_page_index"), p.get("translated_page_index")) for p in mapping.get("pages", [])}
    sources = {source for source, _ in pairs}
    targets = {target for _, target in pairs}
    anchors = []
    for anchor in mapping.get("anchors", []):
        block = anchor.get("block_id")
        source, target = anchor.get("source_page_index"), anchor.get("translated_page_index")
        if not block or (source is None and target is None):
            continue
        known_source = regions.get(block, {}).get("page_index") if source is None else source
        if ((target is not None and target not in targets)
                or (known_source is not None and known_source not in sources)
                or (known_source is not None and target is not None and (known_source, target) not in pairs)):
            continue
        anchors.append(anchor)
        regions.setdefault(block, {"block_id": block})
    return [r.model_dump() for r in build_translation_reviews(regions.values(), anchors, warnings, units)]


@router.get("/projects/{project_id}/papers/{paper_id}/translations", response_model=TranslationList)
def list_translations(
    project_id: str, paper_id: str,
    document_version_id: str | None = Query(default=None, max_length=64),
    pdf_artifact_id: str | None = Query(default=None, max_length=64),
    target_language: str = Query(default="zh-CN", min_length=2, max_length=32),
    database: Database = Depends(get_database),
    store: ArtifactStore = Depends(get_artifact_store),
    documents: DocumentService = Depends(get_document_service),
) -> TranslationList:
    if documents.get_paper(paper_id).project_id != project_id:
        raise NotFoundError("paper not found in this project")
    # Resolve the version through DocumentService: prevents other-paper version probes.
    parsed = documents.get_parsed_document(paper_id, document_version_id)
    with database.session() as session:
        rows = session.scalars(select(Artifact).where(
            Artifact.project_id == project_id,
            Artifact.kind == ArtifactKind.TRANSLATION_ALIGNMENT.value,
        ).order_by(Artifact.created_at.desc(), Artifact.id.desc())).all()
        snapshots = [(row.id, row.run_id, json.loads(row.provenance_json or "{}")) for row in rows]
    items = []
    for artifact_id, run_id, metadata in snapshots:
        if ((pdf_artifact_id is None and metadata.get("scope", {}).get("kind", "document") != "document")
                or (pdf_artifact_id is not None and metadata.get("pdf_artifact_id") != pdf_artifact_id)
                or metadata.get("paper_id") != paper_id
                or metadata.get("document_version_id") != parsed.document_version_id
                or metadata.get("target_language") != target_language):
            continue
        pdf_id = metadata.get("pdf_artifact_id")
        if not pdf_id:
            continue
        try:
            store.resolve(project_id, artifact_id)
            store.resolve(project_id, pdf_id)
            if "review_items" not in metadata and metadata.get("status") == "needs_review":
                mapping = store.read_json(project_id, artifact_id)
                if any(mapping.get(k) != metadata.get(k) for k in (
                        "paper_id", "document_version_id", "target_language", "pdf_artifact_id")):
                    continue
                metadata["review_items"] = _legacy_reviews(database, store, project_id, artifact_id,
                                                          run_id, metadata, mapping)
        except (ArtifactNotFoundError, json.JSONDecodeError):
            continue
        items.append({**metadata, "project_id": project_id, "pdf_artifact_id": pdf_id,
                      "alignment_artifact_id": artifact_id, "run_id": run_id})
    checkpoint = None
    if not items and pdf_artifact_id is None:
        checkpoint = latest_translation_checkpoint(database, store, project_id, paper_id,
                                                  parsed.document_version_id, target_language)
    return TranslationList.model_validate({"items": items, "checkpoint": checkpoint})

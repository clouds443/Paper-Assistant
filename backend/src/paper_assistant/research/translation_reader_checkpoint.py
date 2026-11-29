"""Read the last saved whole-document translation receipt for the comparison reader."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select

from paper_assistant.agent.step_repository import StepRecord, StepRepository
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Run, RunStep
from paper_assistant.infra.storage import ArtifactNotFoundError, ArtifactStore
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.translation_artifacts import TranslationCheckpoint


def latest_translation_checkpoint(
    database: Database, store: ArtifactStore, project_id: str, paper_id: str, version: str, language: str,
) -> TranslationCheckpoint | None:
    snapshot = Run.input_snapshot_json
    with database.session() as session:
        candidates = session.scalars(select(RunStep.id).join(Run, Run.id == RunStep.run_id).where(
            Run.project_id == project_id, Run.task_type == "translate", Run.status == "partial",
            RunStep.project_id == project_id, RunStep.skill_id == "paper.translate", RunStep.status == "partial",
            func.json_valid(snapshot) == 1, func.json_array_length(snapshot, "$.paper_ids") == 1,
            func.json_extract(snapshot, "$.paper_ids[0]") == paper_id,
            func.json_extract(snapshot, "$._reading_request.document_version_id") == version,
            func.json_extract(snapshot, "$._reading_request.scope.kind") == "document",
            func.json_extract(snapshot, "$._reading_request.target_language") == language,
        ).order_by(Run.created_at.desc(), RunStep.seq.desc(), RunStep.id.desc())).all()
    steps = StepRepository(database, store)
    identity = {"paper_id": paper_id, "document_version_id": version, "target_language": language}
    for candidate in candidates:
        step = steps.get(candidate)
        if step is not None:
            checkpoint = _from_step(store, step, identity)
            if checkpoint is not None:
                return checkpoint
    return None


def _from_step(store: ArtifactStore, step: StepRecord, identity: dict[str, str]) -> TranslationCheckpoint | None:
    # An unpublished translate step binds only its final manifest. Large results can
    # exceed the step payload limit, but the manifest ID and warnings are always saved.
    if len(step.artifact_ids) != 1:
        return None
    manifest_id = step.artifact_ids[0]
    if store.kind_of(manifest_id) != ArtifactKind.TRANSLATION_MANIFEST.value:
        return None
    try:
        manifest = store.read_json(step.project_id, manifest_id)
    except (ArtifactNotFoundError, ValueError):
        return None
    if (not isinstance(manifest, dict) or manifest.get("scope") != {"kind": "document"}
            or any(manifest.get(k) != v for k, v in identity.items())):
        return None
    coverage = manifest.get("coverage")
    units = manifest.get("units")
    if not isinstance(coverage, dict) or not isinstance(units, list):
        return None
    total = len(units)
    pending: dict[str, int] = {}
    for unit in units:
        if not isinstance(unit, dict) or unit.get("status") not in ("translated", "pending"):
            return None
        if unit["status"] == "pending":
            key, page = unit.get("unit_id"), unit.get("page_index")
            if not isinstance(key, str) or type(page) is not int or page < 0 or key in pending:
                return None
            pending[key] = page
    translated = total - len(pending)
    counts = {"total_units": total, "translated_units": translated}
    if any(coverage.get(k) != v for k, v in counts.items()):
        return None
    stop_reason = manifest.get("stop_reason")
    warnings = list(step.warnings)
    result: Any = step.result
    if result is not None:
        if (not isinstance(result, dict) or result.get("manifest_artifact_id") != manifest_id
                or not result.get("operation_id") or result["operation_id"] != manifest.get("operation_id")
                or any(result.get(k) != v for k, v in identity.items())
                or not isinstance(result.get("coverage"), dict)
                or any(result["coverage"].get(k) != v for k, v in counts.items())
                or result.get("pdf_artifact_id") or result.get("alignment_artifact_id")):
            return None
        warnings.extend(result.get("warnings") or [])
        stop_reason = result["coverage"].get("stop_reason", stop_reason)
    if not isinstance(stop_reason, str):
        return None
    reasons: dict[str, None] = {}
    for warning in warnings:
        if isinstance(warning, str):
            key, _, reason = warning.partition(": ")
            if key in pending and reason.strip():
                reasons[reason.strip()] = None
    return TranslationCheckpoint(project_id=step.project_id, run_id=step.run_id, **identity,
                                 total_units=total, translated_units=translated,
                                 pending_page_indices=sorted(set(pending.values())),
                                 reasons=list(reasons), stop_reason=stop_reason)

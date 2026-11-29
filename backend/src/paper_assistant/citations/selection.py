"""Read only the citation result published by one exact durable attempt."""
import hashlib

from pydantic import ValidationError

from paper_assistant.agent.step_repository import StepRepository
from paper_assistant.citations.service import CitationService
from paper_assistant.core.errors import ConflictError, NotFoundError
from paper_assistant.infra.artifact_registry import SqlArtifactRegistry
from paper_assistant.infra.models import Run
from paper_assistant.schemas.citation_tools import CitationChainResult, RunCitationSnapshot
from paper_assistant.schemas.common import ArtifactKind


def select_citation_result(service: CitationService, project_id: str, run_id: str,
                           step_id: str, attempt: int, result_ref: str) -> RunCitationSnapshot:
    with service.database.session() as session:
        run = session.get(Run, run_id)
        if run is None or run.project_id != project_id:
            raise NotFoundError("run not found in project")
    row = StepRepository(service.database, service.store).for_attempt(run_id, step_id, attempt)
    if row is None or row.project_id != project_id:
        raise NotFoundError("citation attempt unavailable")
    if (row.id != result_ref or row.skill_id != "paper.citation_chain"
            or row.status not in {"succeeded", "partial"}):
        raise ConflictError("attempt is not the selected citation result")
    try:
        result = CitationChainResult.model_validate(row.result)
        if result.source.project_id != project_id:
            raise ConflictError("citation result source is invalid")
        registry = SqlArtifactRegistry(service.database)
        artifacts: list[str] = []
        for artifact_id in row.artifact_ids:
            descriptor = registry.get(artifact_id)
            if descriptor is None:
                raise NotFoundError("citation result artifact expired")
            if descriptor.kind != ArtifactKind.CITATION_CHAIN_JSON:
                continue
            if descriptor.project_id != project_id:
                raise ConflictError("citation result artifact ownership mismatch")
            content = service.store.read_bytes(project_id, artifact_id)
            if hashlib.sha256(content).hexdigest() != descriptor.sha256:
                raise ConflictError("citation result artifact digest mismatch")
            if CitationChainResult.model_validate_json(content) != result:
                raise ConflictError("citation result representations disagree")
            artifacts.append(artifact_id)
        if len(artifacts) != 1:
            raise ConflictError("citation attempt must have one fixed result artifact")
    except (ValidationError, ValueError) as exc:
        raise ConflictError("citation result is corrupt") from exc
    source = result.source
    service.checked_snapshot(project_id, source.paper_id, source.document_version_id, source.id)
    return RunCitationSnapshot(project_id=project_id, run_id=run_id, step_id=step_id,
        attempt=attempt, result_ref=row.id, artifact_id=artifacts[0], result=result,
        warnings=row.warnings, evidence_ids=row.evidence_ids)

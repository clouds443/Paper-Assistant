"""Select only a graph owned by an exact durable attempt."""
import hashlib

from pydantic import ValidationError

from paper_assistant.agent.step_repository import StepRepository
from paper_assistant.core.errors import AppError, ConflictError, NotFoundError
from paper_assistant.infra.artifact_registry import SqlArtifactRegistry
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Run
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.graph import KnowledgeGraph, RunGraphSnapshot


def select_graph(project_id: str, run_id: str, step_id: str, attempt: int, result_ref: str,
                 database: Database, store: ArtifactStore) -> RunGraphSnapshot:
    with database.session() as session:
        run = session.get(Run, run_id)
        if run is None or run.project_id != project_id:
            raise NotFoundError("run not found in project")
    row = StepRepository(database, store).for_attempt(run_id, step_id, attempt)
    if row is None or row.project_id != project_id:
        raise NotFoundError("graph attempt unavailable")
    if row.id != result_ref or row.skill_id != "graph.build" or row.status not in {"succeeded", "partial"}:
        raise ConflictError("attempt is not the selected successful graph result")
    graphs: list[tuple[str | None, KnowledgeGraph]] = []
    try:
        if isinstance(row.result, dict):
            graphs.append((None, KnowledgeGraph.model_validate(row.result.get("data", row.result))))
        registry = SqlArtifactRegistry(database)
        for artifact_id in row.artifact_ids:
            descriptor = registry.get(artifact_id)
            if descriptor is None:
                raise NotFoundError("graph artifact expired")
            if descriptor.kind != ArtifactKind.KNOWLEDGE_GRAPH_JSON:
                continue
            if descriptor.project_id != project_id:
                raise ConflictError("graph artifact belongs to another project")
            content = store.read_bytes(project_id, artifact_id)
            if hashlib.sha256(content).hexdigest() != descriptor.sha256:
                raise ConflictError("graph artifact digest mismatch")
            graphs.append((artifact_id, KnowledgeGraph.model_validate_json(content)))
    except (ValidationError, ValueError) as exc:
        raise ConflictError("graph snapshot is corrupt") from exc
    except AppError:
        raise
    if not graphs:
        raise NotFoundError("graph snapshot unavailable; current project graph is not a substitute")
    graph = graphs[0][1]
    if graph.project_id != project_id or any(other != graph for _, other in graphs):
        raise ConflictError("graph snapshot representations disagree")
    return RunGraphSnapshot(project_id=project_id, run_id=run_id, step_id=step_id, attempt=attempt,
                            result_ref=row.id, artifact_id=next((key for key, _ in graphs if key), None), graph=graph)

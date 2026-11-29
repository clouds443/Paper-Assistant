"""Persist a knowledge-graph snapshot as a project artifact.

First version stores the validated graph as a JSON artifact (immutable snapshot).
The design's SQLite node/edge tables are still pending; until they exist this keeps
the API honest: what you read back is exactly the validated graph that was built.
"""

from __future__ import annotations

import json

from paper_assistant.core.errors import NotFoundError
from paper_assistant.infra.storage import ArtifactNotFoundError, ArtifactStore
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.graph import KnowledgeGraph


class KnowledgeGraphStore:
    def __init__(self, store: ArtifactStore) -> None:
        self._store = store

    def save(self, graph: KnowledgeGraph) -> str:
        payload = graph.model_dump_json().encode("utf-8")
        descriptor = self._store.put_bytes(
            graph.project_id,
            ArtifactKind.KNOWLEDGE_GRAPH_JSON,
            payload,
            metadata={"node_count": str(len(graph.nodes)), "edge_count": str(len(graph.edges))},
        )
        return descriptor.artifact_id

    def load(self, project_id: str, artifact_id: str | None = None) -> KnowledgeGraph:
        if artifact_id is None:
            raise NotFoundError(
                "no knowledge graph has been built for this project yet",
                details={"project_id": project_id},
            )
        try:
            raw = self._store.read_bytes(project_id, artifact_id)
        except ArtifactNotFoundError as exc:
            raise NotFoundError(
                "knowledge graph artifact not found",
                details={"artifact_id": artifact_id},
            ) from exc
        return KnowledgeGraph.model_validate_json(raw)


def artifact_ids_from_metadata(metadata: dict[str, str] | None) -> str | None:
    if not metadata:
        return None
    return metadata.get("graph_artifact_id") or json.loads(json.dumps(metadata)).get(
        "graph_artifact_id"
    )

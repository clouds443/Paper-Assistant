"""SQLite-backed implementation of the artefact registry protocol."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import select

from paper_assistant.core.time import as_utc
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Artifact
from paper_assistant.jobs.publication import publication
from paper_assistant.schemas.common import ArtifactDescriptor


class SqlArtifactRegistry:
    """Registers artefacts in the fact store and resolves them by id."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def register(self, descriptor: ArtifactDescriptor) -> ArtifactDescriptor:
        with publication(self._database, project_id=descriptor.project_id) as session:
            existing = session.scalar(select(Artifact).where(
                Artifact.project_id == descriptor.project_id,
                Artifact.relative_key == descriptor.relative_key,
            ))
            if existing is not None:
                return self._to_descriptor(existing)
            row = Artifact(
                id=descriptor.artifact_id, project_id=descriptor.project_id,
                kind=descriptor.kind.value, relative_key=descriptor.relative_key,
                sha256=descriptor.sha256, mime=descriptor.mime,
                size_bytes=descriptor.size_bytes,
                run_id=descriptor.metadata.get("run_id"),
                provenance_json=json.dumps(descriptor.metadata, ensure_ascii=False, allow_nan=False),
            )
            session.add(row)
            session.flush()
        return descriptor.model_copy(update={"created_at": descriptor.created_at or datetime.now(UTC)})

    def get(self, artifact_id: str) -> ArtifactDescriptor | None:
        with self._database.session() as session:
            row = session.get(Artifact, artifact_id)
            if row is None:
                return None
            return self._to_descriptor(row)

    def list_for_project(self, project_id: str, limit: int = 100) -> list[ArtifactDescriptor]:
        with self._database.session() as session:
            rows = (
                session.execute(
                    select(Artifact)
                    .where(Artifact.project_id == project_id)
                    .order_by(Artifact.created_at.desc())
                    .limit(limit)
                )
                .scalars()
                .all()
            )
            return [self._to_descriptor(row) for row in rows]

    def delete(self, artifact_id: str) -> bool:
        """Remove the registry row (the caller deletes the file)."""
        with self._database.session() as session:
            row = session.get(Artifact, artifact_id)
            if row is None:
                return False
            session.delete(row)
            return True

    @staticmethod
    def _to_descriptor(row: Artifact) -> ArtifactDescriptor:
        return ArtifactDescriptor(
            artifact_id=row.id,
            project_id=row.project_id,
            kind=row.kind,
            relative_key=row.relative_key,
            sha256=row.sha256,
            mime=row.mime,
            size_bytes=row.size_bytes,
            created_at=as_utc(row.created_at),
            metadata=json.loads(row.provenance_json) if row.provenance_json else {},
        )

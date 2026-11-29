"""Index lifecycle: build a snapshot, validate it, publish it atomically.

Publishing is a pointer swap (``indices/active.json``). A build that fails at any
step never touches the pointer, so the previously published snapshot keeps
answering queries (design section 12.3).
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from paper_assistant.core.config import Settings
from paper_assistant.core.errors import AppError, ErrorCode, NotFoundError
from paper_assistant.core.ids import is_safe_identifier, new_id
from paper_assistant.core.logging import get_logger
from paper_assistant.core.time import utcnow
from paper_assistant.documents.chunker import CHUNKER_VERSION, Chunker
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Chunk, DocumentVersion, Paper, Project
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.retrieval.embedding import EmbeddingProvider
from paper_assistant.retrieval.faiss_index import FaissIndex, IndexMismatchError
from paper_assistant.retrieval.lexical import LexicalIndex
from paper_assistant.schemas.documents import ParsedDocument
from paper_assistant.schemas.retrieval import IndexManifest

logger = get_logger(__name__)

ACTIVE_POINTER = "active.json"


class IndexNotReadyError(AppError):
    code = ErrorCode.CAPABILITY_UNAVAILABLE
    status_code = 409


@dataclass
class ActiveIndex:
    manifest: IndexManifest
    index: FaissIndex
    directory: Path


class IndexService:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        store: ArtifactStore,
        provider: EmbeddingProvider,
        *,
        chunker: Chunker | None = None,
    ) -> None:
        self._database = database
        self._settings = settings
        self._store = store
        self._provider = provider
        self._chunker = chunker or Chunker()
        self._lexical = LexicalIndex(database)

    # --- paths ------------------------------------------------------------
    def indices_dir(self, project_id: str) -> Path:
        if not is_safe_identifier(project_id):
            raise NotFoundError("invalid project id", details={"project_id": project_id[:80]})
        return self._settings.paths.project_dir(project_id) / "indices"

    def active_pointer_path(self, project_id: str) -> Path:
        return self.indices_dir(project_id) / ACTIVE_POINTER

    # --- build ------------------------------------------------------------
    def build(
        self,
        project_id: str,
        version_ids: list[str],
        *,
        publish: bool = True,
    ) -> IndexManifest:
        if not version_ids:
            raise NotFoundError("no document versions to index")
        parsed_documents = self._load_parsed_documents(project_id, version_ids)

        chunk_rows: list[Chunk] = []
        fts_rows: dict[str, list[tuple[str, str]]] = {}
        index_id = new_id()

        for version_id, parsed in parsed_documents.items():
            drafts = self._chunker.split(parsed)
            fts_rows[version_id] = []
            for draft in drafts:
                chunk_id = new_id()
                payload = draft.to_row(chunker_version=self._chunker.version)
                chunk_rows.append(
                    Chunk(
                        id=chunk_id,
                        index_id=index_id,
                        document_version_id=version_id,
                        chunk_index=draft.chunk_index,
                        section_path=draft.section_path or None,
                        text=draft.text,
                        token_estimate=draft.token_estimate,
                        content_hash=draft.content_hash,
                        block_refs_json=json.dumps(payload["block_refs"], ensure_ascii=False),
                        page_start=draft.page_start,
                        page_end=draft.page_end,
                        chunker_version=self._chunker.version,
                        embedding_model=self._provider.model_id,
                        embedding_dim=None,
                    )
                )
                fts_rows[version_id].append((chunk_id, draft.text))

        texts = [chunk.text for chunk in chunk_rows]
        if not texts:
            raise IndexNotReadyError("documents produced no chunks to index")

        embedded = self._provider.embed_documents(texts)
        dimension = self._provider.dimension
        if any(len(vector) != dimension for vector in embedded):
            raise IndexMismatchError("embedding provider returned inconsistent dimensions")
        for chunk in chunk_rows:
            chunk.embedding_dim = dimension

        index = FaissIndex.from_vectors(embedded, dimension=dimension)
        manifest = IndexManifest(
            index_id=index_id,
            project_id=project_id,
            version_ids=sorted(parsed_documents),
            chunk_ids=[row.id for row in chunk_rows],
            embedding_model=self._provider.model_id,
            embedding_revision=getattr(self._provider, "revision", None),
            dimension=dimension,
            normalized=self._provider.normalized,
            chunker_version=self._chunker.version,
            chunk_count=len(chunk_rows),
            created_at=utcnow(),
        )

        # Files first: a failed write leaves no pointer change.
        directory = self.indices_dir(project_id) / index_id
        index.save(directory / "index.faiss")
        _atomic_write_json(directory / "manifest.json", manifest.model_dump(mode="json"))

        # Then the database rows, in one transaction.
        with self._database.session() as session:
            session.add_all(chunk_rows)
            session.flush()
        for version_id, rows in fts_rows.items():
            self._lexical.replace_version(
                document_version_id=version_id,
                project_id=project_id,
                index_id=index_id,
                rows=rows,
            )

        if publish:
            self.publish(manifest)
        logger.info(
            "index_built",
            extra={
                "event_type": "index.built",
                "status_code": manifest.chunk_count,
                "run_id": index_id,
            },
        )
        return manifest

    # --- publish ----------------------------------------------------------
    def publish(self, manifest: IndexManifest) -> None:
        directory = self.indices_dir(manifest.project_id) / manifest.index_id
        if not (directory / "index.faiss").is_file():
            raise IndexNotReadyError(
                "index file is missing; build it before publishing",
                details={"index_id": manifest.index_id},
            )
        # Validate before switching the pointer.
        FaissIndex.load(directory / "index.faiss", expected_dimension=manifest.dimension)
        _atomic_write_json(
            self.active_pointer_path(manifest.project_id),
            {"index_id": manifest.index_id, "published_at": utcnow().isoformat()},
        )

    def active_manifest(self, project_id: str) -> IndexManifest | None:
        pointer = self.active_pointer_path(project_id)
        if not pointer.is_file():
            return None
        try:
            payload = json.loads(pointer.read_text(encoding="utf-8"))
            index_id = str(payload["index_id"])
        except (json.JSONDecodeError, KeyError, OSError):
            return None
        if not is_safe_identifier(index_id):
            return None
        manifest_path = self.indices_dir(project_id) / index_id / "manifest.json"
        if not manifest_path.is_file():
            return None
        return IndexManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))

    def load_active(self, project_id: str, *, expected_dimension: int | None = None) -> ActiveIndex:
        manifest = self.active_manifest(project_id)
        if manifest is None:
            raise IndexNotReadyError(
                "no published index for this project; build one first",
                details={"project_id": project_id},
            )
        directory = self.indices_dir(project_id) / manifest.index_id
        index = FaissIndex.load(
            directory / "index.faiss",
            expected_dimension=expected_dimension or manifest.dimension,
        )
        return ActiveIndex(manifest=manifest, index=index, directory=directory)

    # --- helpers ----------------------------------------------------------
    def _load_parsed_documents(
        self, project_id: str, version_ids: list[str]
    ) -> dict[str, ParsedDocument]:
        documents: dict[str, ParsedDocument] = {}
        with self._database.session() as session:
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found", details={"project_id": project_id})
            for version_id in version_ids:
                version = session.get(DocumentVersion, version_id)
                if version is None or version.parsed_artifact_id is None:
                    raise NotFoundError(
                        "document version is not parsed",
                        details={"document_version_id": version_id},
                    )
                paper = session.get(Paper, version.paper_id)
                if paper is None or paper.project_id != project_id:
                    raise NotFoundError(
                        "document version does not belong to this project",
                        details={"document_version_id": version_id},
                    )
                raw = self._store.read_bytes(project_id, version.parsed_artifact_id)
                documents[version_id] = ParsedDocument.model_validate_json(raw)
        return documents

    def delete_index(self, project_id: str, index_id: str) -> None:
        """Remove snapshot rows atomically, never active or another project's rows.

        This low-level helper retains its existing row-only semantics. Filesystem
        collection belongs to IndexGCService and requires offline maintenance.
        """
        from paper_assistant.maintenance.index_gc import (
            active_index_id,
            delete_index_rows,
            safe_index_directory,
        )

        directory = safe_index_directory(self._settings.paths, project_id, index_id)
        if active_index_id(self._settings.paths, project_id) == index_id:
            raise ValueError("active index cannot be deleted")
        manifest_file = directory / "manifest.json"
        if manifest_file.exists():
            manifest = IndexManifest.model_validate_json(manifest_file.read_text(encoding="utf-8"))
            if manifest.project_id != project_id or manifest.index_id != index_id:
                raise ValueError("manifest ownership mismatch")
        with self._database.session() as session:
            delete_index_rows(session, project_id, index_id)

    def chunker_version(self) -> str:
        return CHUNKER_VERSION


def _atomic_write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, tmp_name = tempfile.mkstemp(dir=path.parent, prefix="meta-", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def version_ids_of_project(session, project_id: str) -> dict[str, str]:  # type: ignore[no-untyped-def]
    """Map ``document_version_id -> paper_id`` for all non-deleted papers."""
    rows = session.execute(
        select(DocumentVersion.id, DocumentVersion.paper_id)
        .join(Paper, Paper.id == DocumentVersion.paper_id)
        .where(Paper.project_id == project_id, Paper.deleted_at.is_(None))
    ).all()
    return {str(version_id): str(paper_id) for version_id, paper_id in rows}

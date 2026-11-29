"""Controlled artefact storage.

Rules (design sections 6.1, 12.3, 17):
* callers never supply absolute paths or free-form relative keys;
* the on-disk key is derived from ``project_id`` + ``kind`` + content hash;
* files are written to a temp file, flushed, then atomically renamed;
* resolving an artefact requires a *registered* descriptor and re-validates that
  the final path stays inside the project's artefact root.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from paper_assistant.core.config import AppPaths
from paper_assistant.core.errors import AppError, ErrorCode
from paper_assistant.core.ids import is_safe_identifier, new_id
from paper_assistant.schemas.common import ArtifactDescriptor, ArtifactKind

EXTENSIONS: dict[ArtifactKind, str] = {
    ArtifactKind.TRANSLATION_CHECKPOINT: ".json",
    ArtifactKind.TRANSLATION_MANIFEST: ".json",
    ArtifactKind.TRANSLATION_ALIGNMENT: ".json",
    ArtifactKind.TRANSLATED_PDF: ".pdf",
    ArtifactKind.CITATION_CHAIN_JSON: ".json",
    ArtifactKind.EXTERNAL_RESOURCES_JSON: ".json",
    ArtifactKind.PDF_ORIGINAL: ".pdf",
    ArtifactKind.PARSED_DOCUMENT: ".json",
    ArtifactKind.PAPER_ANALYSIS_JSON: ".json",
    ArtifactKind.READING_NOTE_MD: ".md",
    ArtifactKind.REVIEW_DOCUMENT_JSON: ".json",
    ArtifactKind.INDEX_MANIFEST: ".json",
    ArtifactKind.DATASET_SNAPSHOT: ".json",
    ArtifactKind.PLOT_SPEC_JSON: ".json",
    ArtifactKind.PLOT_SCRIPT: ".py",
    ArtifactKind.PLOT_DATA_MANIFEST: ".json",
    ArtifactKind.PLOT_PNG: ".png",
    ArtifactKind.PLOT_SVG: ".svg",
    ArtifactKind.REPORT_HTML: ".html",
    ArtifactKind.REPORT_PDF: ".pdf",
    ArtifactKind.BIBLIOGRAPHY_BIB: ".bib",
    ArtifactKind.BIBLIOGRAPHY_RIS: ".ris",
    ArtifactKind.EXPORT_BUNDLE: ".zip",
    ArtifactKind.KNOWLEDGE_GRAPH_JSON: ".json",
    ArtifactKind.RUN_STEP_RESULT: ".json",
    ArtifactKind.OCR_PAGE_RESULT: ".json",  # OCR page checkpoint (contract JSON)
    ArtifactKind.OCR_SOURCE_PDF: ".pdf",  # searchable derivative
    ArtifactKind.OCR_SOURCE_MANIFEST: ".json",
    ArtifactKind.OCR_SOURCE_REVISION: ".json",
    ArtifactKind.OCR_WORD_BOXES: ".json",
}

MIME_TYPES: dict[ArtifactKind, str] = {
    ArtifactKind.TRANSLATION_CHECKPOINT: "application/json",
    ArtifactKind.TRANSLATION_MANIFEST: "application/json",
    ArtifactKind.TRANSLATION_ALIGNMENT: "application/json",
    ArtifactKind.TRANSLATED_PDF: "application/pdf",
    ArtifactKind.CITATION_CHAIN_JSON: "application/json",
    ArtifactKind.EXTERNAL_RESOURCES_JSON: "application/json",
    ArtifactKind.PDF_ORIGINAL: "application/pdf",
    ArtifactKind.PARSED_DOCUMENT: "application/json",
    ArtifactKind.PAPER_ANALYSIS_JSON: "application/json",
    ArtifactKind.READING_NOTE_MD: "text/markdown; charset=utf-8",
    ArtifactKind.REVIEW_DOCUMENT_JSON: "application/json",
    ArtifactKind.INDEX_MANIFEST: "application/json",
    ArtifactKind.DATASET_SNAPSHOT: "application/json",
    ArtifactKind.PLOT_SPEC_JSON: "application/json",
    ArtifactKind.PLOT_SCRIPT: "text/x-python; charset=utf-8",
    ArtifactKind.PLOT_DATA_MANIFEST: "application/json",
    ArtifactKind.PLOT_PNG: "image/png",
    ArtifactKind.PLOT_SVG: "image/svg+xml",
    ArtifactKind.REPORT_HTML: "text/html; charset=utf-8",
    ArtifactKind.REPORT_PDF: "application/pdf",
    ArtifactKind.BIBLIOGRAPHY_BIB: "application/x-bibtex; charset=utf-8",
    ArtifactKind.BIBLIOGRAPHY_RIS: "application/x-research-info-systems; charset=utf-8",
    ArtifactKind.EXPORT_BUNDLE: "application/zip",
    ArtifactKind.KNOWLEDGE_GRAPH_JSON: "application/json",
    ArtifactKind.RUN_STEP_RESULT: "application/json",
    ArtifactKind.OCR_PAGE_RESULT: "application/json",
    ArtifactKind.OCR_SOURCE_PDF: "application/pdf",
    ArtifactKind.OCR_SOURCE_MANIFEST: "application/json",
    ArtifactKind.OCR_SOURCE_REVISION: "application/json",
    ArtifactKind.OCR_WORD_BOXES: "application/json",
}


class StoragePathRejected(AppError):
    """A storage key or identifier was rejected by the path policy."""

    code = ErrorCode.STORAGE_PATH_REJECTED
    status_code = 400


class ArtifactNotFoundError(AppError):
    """The artefact is unknown or does not belong to this project."""

    code = ErrorCode.ARTIFACT_NOT_FOUND
    status_code = 404


class ArtifactRegistry(Protocol):
    """Minimal registry the store needs to resolve artefacts."""

    def register(self, descriptor: ArtifactDescriptor) -> ArtifactDescriptor: ...

    def get(self, artifact_id: str) -> ArtifactDescriptor | None: ...

    def delete(self, artifact_id: str) -> bool: ...


@dataclass
class InMemoryArtifactRegistry:
    """Registry used by unit tests and the seed script."""

    _items: dict[str, ArtifactDescriptor] = field(default_factory=dict)

    def register(self, descriptor: ArtifactDescriptor) -> ArtifactDescriptor:
        self._items[descriptor.artifact_id] = descriptor
        return descriptor

    def get(self, artifact_id: str) -> ArtifactDescriptor | None:
        return self._items.get(artifact_id)

    def __len__(self) -> int:
        return len(self._items)


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class ArtifactStore:
    """Filesystem-backed artefact store with a registry-backed resolver."""

    def __init__(self, paths: AppPaths, registry: ArtifactRegistry) -> None:
        self._paths = paths
        self._registry = registry

    # --- path policy -------------------------------------------------------
    @staticmethod
    def _require_safe(identifier: str, *, what: str) -> str:
        if not is_safe_identifier(identifier):
            raise StoragePathRejected(
                f"invalid {what}",
                details={"identifier": identifier[:80], "reason": "unexpected characters"},
            )
        return identifier

    def project_dir(self, project_id: str) -> Path:
        self._require_safe(project_id, what="project id")
        return self._paths.project_root / project_id

    def artifacts_root(self, project_id: str) -> Path:
        return self.project_dir(project_id) / "artifacts"

    def originals_root(self, project_id: str) -> Path:
        return self.project_dir(project_id) / "originals"

    def tmp_root(self, project_id: str) -> Path:
        return self.project_dir(project_id) / "tmp"

    # --- write -------------------------------------------------------------
    def put_bytes(
        self,
        project_id: str,
        kind: ArtifactKind,
        content: bytes,
        *,
        metadata: dict[str, Any] | None = None,
        run_id: str | None = None,
        artifact_id: str | None = None,
        register: bool = True,
    ) -> ArtifactDescriptor:
        """Store ``content`` and return its registered descriptor."""
        if not content:
            raise StoragePathRejected("refusing to store an empty artefact", details={"kind": kind.value})
        digest = _sha256(content)
        relative_key = self.build_relative_key(project_id, kind, digest)
        target = self.artifacts_root(project_id) / relative_key
        target.parent.mkdir(parents=True, exist_ok=True)

        if not target.exists() or target.stat().st_size != len(content):
            self._atomic_write(project_id, target, content)

        descriptor = ArtifactDescriptor(
            artifact_id=artifact_id or new_id(),
            project_id=project_id,
            kind=kind,
            relative_key=relative_key,
            sha256=digest,
            mime=MIME_TYPES[kind],
            size_bytes=len(content),
            created_at=datetime.now(UTC),
            metadata={**(metadata or {}), **({"run_id": run_id} if run_id is not None else {})},
        )
        if register:
            descriptor = self._registry.register(descriptor)
        return descriptor

    def publish(self, descriptor: ArtifactDescriptor) -> ArtifactDescriptor:
        """Register staged bytes. Failed publication retains invisible content orphans.

        Content-addressed files can be shared by prior valid registrations, so a
        failed database transaction must never unlink them.
        """
        return self._registry.register(descriptor)

    def build_relative_key(self, project_id: str, kind: ArtifactKind, digest: str) -> str:
        self._require_safe(project_id, what="project id")
        extension = EXTENSIONS[kind]
        return f"{kind.value}/{digest[:2]}/{digest}{extension}"

    def _atomic_write(self, project_id: str, target: Path, content: bytes) -> None:
        tmp_dir = self.tmp_root(project_id)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        file_descriptor, tmp_name = tempfile.mkstemp(dir=tmp_dir, prefix="artifact-", suffix=".part")
        try:
            with os.fdopen(file_descriptor, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    # --- read --------------------------------------------------------------
    def resolve(self, project_id: str, artifact_id: str) -> Path:
        """Resolve a registered artefact to a real path inside its project root."""
        self._require_safe(project_id, what="project id")
        self._require_safe(artifact_id, what="artifact id")
        descriptor = self._registry.get(artifact_id)
        if descriptor is None or descriptor.project_id != project_id:
            raise ArtifactNotFoundError(
                "artifact not found in this project",
                details={"artifact_id": artifact_id},
            )

        root = self.artifacts_root(project_id).resolve()
        candidate = (root / descriptor.relative_key).resolve()
        if not candidate.is_relative_to(root):
            raise StoragePathRejected(
                "artifact key escapes the project artifact root",
                details={"artifact_id": artifact_id},
            )
        if not candidate.is_file():
            raise ArtifactNotFoundError(
                "artifact file is missing on disk",
                details={"artifact_id": artifact_id},
            )
        return candidate

    def read_bytes(self, project_id: str, artifact_id: str) -> bytes:
        return self.resolve(project_id, artifact_id).read_bytes()

    def read_json(self, project_id: str, artifact_id: str) -> Any:
        return json.loads(self.read_bytes(project_id, artifact_id).decode("utf-8"))

    def delete(self, project_id: str, artifact_id: str) -> bool:
        """Delete one artifact file and its registry row; returns True if it existed."""
        self._require_safe(artifact_id, what="artifact id")
        try:
            path = self.resolve(project_id, artifact_id)
        except (ArtifactNotFoundError, StoragePathRejected):
            path = None
        removed = self._registry.delete(artifact_id)
        if path is not None:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
        return bool(removed)

    def kind_of(self, artifact_id: str) -> str | None:
        """Return the ArtifactKind value for an artifact id, if the registry knows it."""
        descriptor = self._registry.get(artifact_id)
        return descriptor.kind.value if descriptor is not None else None

    def exists(self, artifact_id: str) -> bool:
        return self._registry.get(artifact_id) is not None

"""Validate a frozen OCR publication and resolve its evidence without looking up latest state."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from paper_assistant.core.errors import NotFoundError, ValidationFailedError
from paper_assistant.documents.repository import DocumentVersionRepository, PaperRepository
from paper_assistant.infra.artifact_registry import SqlArtifactRegistry
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Run, RunEvent
from paper_assistant.infra.storage import ArtifactNotFoundError, ArtifactStore, StoragePathRejected
from paper_assistant.schemas.common import ArtifactDescriptor, ArtifactKind
from paper_assistant.schemas.documents import BBox
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.ocr import COORDINATE_SPACE_REVISION, OCRPublicationResponse

_UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
_LOCATOR_NUMBER = r"(0|[1-9][0-9]{0,19})"
_EVIDENCE_ID = re.compile(
    rf"ocr:({_UUID}):{_LOCATOR_NUMBER}:([no]){_LOCATOR_NUMBER}:{_LOCATOR_NUMBER}-{_LOCATOR_NUMBER}"
)
_BLOCK_ID = re.compile(rf"(native|ocr):{_LOCATOR_NUMBER}")
_Identifier = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")]
_SourceHash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _PublicationBinding(BaseModel):
    paper_id: _Identifier
    document_version_id: _Identifier
    source_sha256: _SourceHash


class _Manifest(_PublicationBinding):
    pdf_artifact_id: _Identifier
    revision_artifact_id: _Identifier
    engine: str | None = None
    config_hash: str | None = None


class _RevisionBlock(BaseModel):
    text: str
    bbox: BBox

    @field_validator("bbox")
    @classmethod
    def _finite_box(cls, box: BBox) -> BBox:
        if not all(math.isfinite(value) for value in (box.x0, box.y0, box.x1, box.y1)):
            raise ValueError("bbox coordinates must be finite")
        return box


class _RevisionPage(BaseModel):
    page_index: int = Field(ge=0, strict=True)
    status: str
    native_blocks: list[_RevisionBlock]
    ocr_regions: list[_RevisionBlock]


class _Revision(_PublicationBinding):
    engine: str
    config_hash: str
    geometry_revision: str
    pages: list[_RevisionPage]


class OCRPublicationReader:
    def __init__(self, database: Database, store: ArtifactStore) -> None:
        self._database = database
        self._registry = SqlArtifactRegistry(database)
        self._store = store

    def get_publication(
        self, paper_id: str, manifest_id: str, *, version_id: str | None = None,
    ) -> OCRPublicationResponse:
        publication, _ = self._load_publication(manifest_id, paper_id=paper_id, version_id=version_id)
        return publication

    def get_evidence_span(
        self,
        paper_id: str,
        *,
        publication_id: str,
        page_index: int | None,
        block_id: str,
        start_char: int | None,
        end_char: int | None,
        version_id: str | None,
    ) -> EvidenceRef:
        block = _BLOCK_ID.fullmatch(block_id)
        if page_index is None or block is None:
            raise ValidationFailedError("OCR evidence requires a page index and a native:<index> or ocr:<index> block")
        publication, revision = self._load_publication(publication_id, paper_id=paper_id, version_id=version_id)
        return _revision_evidence(publication, revision, page_index, block[1], int(block[2]), start_char, end_char)

    def get_evidence_by_id(self, evidence_id: str) -> EvidenceRef:
        match = _EVIDENCE_ID.fullmatch(evidence_id)
        if match is None:
            raise ValidationFailedError("OCR evidence ID must look like ocr:manifest:page:block:start-end")
        manifest_id, page, kind, ordinal, start, end = match.groups()
        publication, revision = self._load_publication(manifest_id)
        return _revision_evidence(
            publication, revision, int(page), "native" if kind == "n" else "ocr",
            int(ordinal), int(start), int(end),
        )

    def _load_publication(
        self, manifest_id: str, *, paper_id: str | None = None, version_id: str | None = None,
    ) -> tuple[OCRPublicationResponse, _Revision]:
        if re.fullmatch(_UUID, manifest_id) is None:
            raise NotFoundError("OCR publication manifest not found")
        manifest_artifact = self._require_artifact(manifest_id, ArtifactKind.OCR_SOURCE_MANIFEST)
        manifest = _validate_manifest(self._read_json(manifest_artifact))
        if paper_id is not None and paper_id != manifest.paper_id:
            raise NotFoundError("OCR publication does not belong to the requested paper")
        if version_id is not None and version_id != manifest.document_version_id:
            raise NotFoundError("OCR publication does not belong to the requested document version")

        child_ids = {"pdf_artifact_id": manifest.pdf_artifact_id,
                     "revision_artifact_id": manifest.revision_artifact_id}
        _validate_child_ids(manifest_artifact.metadata, child_ids, "registry")
        project_id = manifest_artifact.project_id
        with self._database.session() as session:
            paper = PaperRepository(session).get(manifest.paper_id)
            if paper is None or paper.deleted_at is not None or paper.project_id != project_id:
                raise NotFoundError("OCR publication paper not found in this project")
            version = DocumentVersionRepository(session).get(manifest.document_version_id)
            if version is None or version.paper_id != paper.id or version.status == "deleted":
                raise NotFoundError("OCR publication document version not found in this paper")
            if manifest.source_sha256 != version.sha256:
                raise ValidationFailedError("OCR publication source SHA-256 differs from its document version")
            page_count = version.page_count
            if not child_ids.keys() <= manifest_artifact.metadata.keys():
                _validate_legacy_publication_event(session, manifest_artifact, child_ids)

        pdf = self._require_artifact(manifest.pdf_artifact_id, ArtifactKind.OCR_SOURCE_PDF, project_id)
        revision_artifact = self._require_artifact(
            manifest.revision_artifact_id, ArtifactKind.OCR_SOURCE_REVISION, project_id,
        )
        for descriptor in (manifest_artifact, pdf, revision_artifact):
            _validate_provenance(descriptor, manifest)
        self._verify_pdf(pdf)
        payload = self._read_json(revision_artifact)
        revision = _validate_revision(payload, manifest, page_count)
        return OCRPublicationResponse(
            manifest_artifact_id=manifest_id,
            pdf_artifact_id=pdf.artifact_id,
            revision_artifact_id=revision_artifact.artifact_id,
            paper_id=manifest.paper_id,
            document_version_id=manifest.document_version_id,
            source_sha256=manifest.source_sha256,
            revision=payload,
        ), revision

    def _require_artifact(
        self, artifact_id: str, kind: ArtifactKind, project_id: str | None = None,
    ) -> ArtifactDescriptor:
        try:
            artifact = self._registry.get(artifact_id)
        except ValueError as exc:
            raise ValidationFailedError(f"OCR publication artifact registry entry is invalid ({kind.value})") from exc
        if artifact is None or artifact.kind != kind or (
            project_id is not None and artifact.project_id != project_id
        ):
            raise NotFoundError(f"OCR publication artifact not found ({kind.value})")
        return artifact

    def _resolve(self, artifact: ArtifactDescriptor) -> Path:
        try:
            return self._store.resolve(artifact.project_id, artifact.artifact_id)
        except (ArtifactNotFoundError, StoragePathRejected) as exc:
            raise NotFoundError(f"OCR publication artifact file is unavailable ({artifact.kind.value})") from exc

    def _verify_pdf(self, pdf: ArtifactDescriptor) -> None:
        try:
            with self._resolve(pdf).open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
        except OSError as exc:
            raise NotFoundError("OCR publication PDF file is unavailable") from exc
        if digest != pdf.sha256:
            raise ValidationFailedError("OCR publication PDF checksum mismatch")

    def _read_json(self, artifact: ArtifactDescriptor) -> dict[str, Any]:
        try:
            data = self._resolve(artifact).read_bytes()
        except OSError as exc:
            raise NotFoundError(f"OCR publication artifact file is unavailable ({artifact.kind.value})") from exc
        if hashlib.sha256(data).hexdigest() != artifact.sha256:
            raise ValidationFailedError(f"OCR publication artifact checksum mismatch ({artifact.kind.value})")
        try:
            payload = json.loads(data)
        except (ValueError, RecursionError) as exc:
            raise ValidationFailedError(f"OCR publication artifact has invalid JSON ({artifact.kind.value})") from exc
        if not isinstance(payload, dict):
            raise ValidationFailedError(f"OCR publication artifact must be a JSON object ({artifact.kind.value})")
        return payload


def _validate_manifest(payload: dict[str, Any]) -> _Manifest:
    try:
        return _Manifest.model_validate(payload)
    except ValidationError as exc:
        raise ValidationFailedError(
            "OCR publication manifest lacks a valid paper, version, source SHA-256, PDF or revision binding",
        ) from exc


def _validate_child_ids(record: dict[str, Any], child_ids: dict[str, str], record_kind: str) -> None:
    for key, expected in child_ids.items():
        if key in record and record[key] != expected:
            raise ValidationFailedError(f"OCR publication {key} differs from the {record_kind} binding")


def _validate_legacy_publication_event(
    session: Session, artifact: ArtifactDescriptor, child_ids: dict[str, str],
) -> None:
    run_id = artifact.metadata.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        return
    # Content-addressed artifacts may be reused by later runs. The known creator
    # is the only indexed candidate, and only an event for this manifest binds it.
    events = session.scalars(
        select(RunEvent.payload_json)
        .join(Run, Run.id == RunEvent.run_id)
        .where(RunEvent.run_id == run_id, Run.project_id == artifact.project_id,
               Run.operation == "document.ocr", RunEvent.event_type == "artifact.ready")
    )
    for data in events:
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if (isinstance(event, dict) and event.get("phase") == "ocr.source.published"
                and event.get("manifest_artifact_id") == artifact.artifact_id):
            _validate_child_ids(event, child_ids, "publication event")


def _validate_provenance(artifact: ArtifactDescriptor, manifest: _Manifest) -> None:
    metadata = artifact.metadata
    # Searchable PDFs already published by O05-B carry source provenance only.
    if (
        (artifact.kind == ArtifactKind.OCR_SOURCE_PDF or "source_sha256" in metadata)
        and metadata.get("source_sha256") != manifest.source_sha256
    ):
        raise ValidationFailedError(f"OCR publication source SHA-256 mismatch ({artifact.kind.value})")
    for key, expected in (("paper_id", manifest.paper_id), ("document_version_id", manifest.document_version_id)):
        if key in metadata and metadata[key] != expected:
            raise ValidationFailedError(f"OCR publication {key} mismatch ({artifact.kind.value})")


def _validate_revision(payload: dict[str, Any], manifest: _Manifest, page_count: int | None) -> _Revision:
    try:
        revision = _Revision.model_validate(payload)
    except ValidationError as exc:
        raise ValidationFailedError("OCR publication revision has invalid page or text geometry") from exc
    if revision.geometry_revision != COORDINATE_SPACE_REVISION:
        raise ValidationFailedError("OCR publication revision uses an unsupported coordinate space")
    if (
        revision.paper_id != manifest.paper_id
        or revision.document_version_id != manifest.document_version_id
        or revision.source_sha256 != manifest.source_sha256
        or (manifest.engine is not None and revision.engine != manifest.engine)
        or (manifest.config_hash is not None and revision.config_hash != manifest.config_hash)
    ):
        raise ValidationFailedError("OCR publication revision does not match the manifest binding")
    indexes = {page.page_index for page in revision.pages}
    if len(indexes) != len(revision.pages) or (page_count is not None and any(i >= page_count for i in indexes)):
        raise ValidationFailedError("OCR publication revision contains invalid or duplicate page indexes")
    return revision


def _revision_evidence(
    publication: OCRPublicationResponse,
    revision: _Revision,
    page_index: int,
    kind: str,
    ordinal: int,
    start_char: int | None,
    end_char: int | None,
) -> EvidenceRef:
    page = next((item for item in revision.pages if item.page_index == page_index), None)
    if page is None:
        raise NotFoundError("page not found in the OCR publication revision")
    blocks = page.native_blocks if kind == "native" else page.ocr_regions
    if ordinal >= len(blocks):
        raise NotFoundError("block not found on the OCR publication page")

    block = blocks[ordinal]
    start = 0 if start_char is None else start_char
    end = len(block.text) if end_char is None else end_char
    if not 0 <= start < end <= len(block.text):
        raise ValidationFailedError("character span is outside the OCR publication block text")
    if end - start > 2000:
        raise ValidationFailedError("OCR publication evidence quote exceeds 2000 characters")
    evidence_id = f"ocr:{publication.manifest_artifact_id}:{page_index}:{kind[0]}{ordinal}:{start}-{end}"
    return EvidenceRef(
        evidence_id=evidence_id,
        source_id=publication.paper_id,
        source_level="full_text",
        document_version_id=publication.document_version_id,
        page_index=page_index,
        block_id=f"{kind}:{ordinal}",
        start_char=start,
        end_char=end,
        quote=block.text[start:end],
        support_status="supports",
        publication_id=publication.manifest_artifact_id,
        revision_artifact_id=publication.revision_artifact_id,
        bbox=block.bbox,
    )

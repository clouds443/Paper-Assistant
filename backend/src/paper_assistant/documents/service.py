"""Document application service: upload, ingestion, structured content, evidence.

Boundary rules:

* uploads are validated by content, never by extension alone;
* originals and parsed results are stored through :class:`ArtifactStore`; the
  database only keeps artefact ids;
* parsing runs inside the durable worker, never inside the API request;
* evidence spans are always resolved against the stored parsed document of a
  specific version, so a quote can be re-verified later.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from paper_assistant.core.config import Settings
from paper_assistant.core.errors import AppError, ErrorCode, NotFoundError, ValidationFailedError
from paper_assistant.core.logging import get_logger
from paper_assistant.documents.ocr_reader import OCRPublicationReader
from paper_assistant.documents.parser import PdfParser
from paper_assistant.documents.repository import DocumentVersionRepository, PaperRepository
from paper_assistant.documents.validation import check_upload_shape, validate_pdf
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Artifact, DocumentVersion, Paper
from paper_assistant.infra.storage import ArtifactNotFoundError, ArtifactStore
from paper_assistant.jobs.publication import publication
from paper_assistant.jobs.service import JobService
from paper_assistant.schemas.common import ArtifactKind, Page, clamp_limit
from paper_assistant.schemas.documents import (
    PaperContentResponse,
    ParsedDocument,
)
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.ocr import OCRPublicationResponse
from paper_assistant.schemas.papers import (
    DocumentVersionSummary,
    PaperSummary,
    UploadReceipt,
)

logger = get_logger(__name__)

INGEST_OPERATION = "document.ingest"


class DocumentNotReadyError(AppError):
    code = ErrorCode.DOCUMENT_NOT_READY
    status_code = 409


class DocumentService:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        store: ArtifactStore,
        *,
        jobs: JobService | None = None,
        parser: PdfParser | None = None,
    ) -> None:
        self._database = database
        self._settings = settings
        self._store = store
        self._jobs = jobs or JobService(database, settings)
        self._parser = parser or PdfParser()
        self._ocr_reader = OCRPublicationReader(database, store)

    # --- upload -----------------------------------------------------------
    def upload(self, project_id: str, content: bytes, filename: str) -> UploadReceipt:
        project = self._require_project(project_id)
        check_upload_shape(
            filename,
            len(content),
            max_bytes=self._settings.max_upload_mb * 1024 * 1024,
        )
        info = validate_pdf(content, max_pages=self._settings.max_pdf_pages)
        digest = hashlib.sha256(content).hexdigest()

        with self._database.session() as session:
            existing = PaperRepository(session).find_version_by_sha(project.id, digest)
            if existing is not None:
                stored_paper = session.get(Paper, existing.paper_id)
                if (existing.parsed_artifact_id and stored_paper is not None
                        and stored_paper.title == Path(filename).stem[:500]):
                    try:
                        parsed = self.get_parsed_document(existing.paper_id, existing.id)
                    except (ArtifactNotFoundError, OSError, ValueError):
                        # Replaying a duplicate upload must also work for an older
                        # version whose optional parsed artifact cannot be read.
                        pass
                    else:
                        self._promote_parsed_title(session, stored_paper, existing, parsed)
                return UploadReceipt(
                    paper_id=existing.paper_id,
                    document_version_id=existing.id,
                    ingestion_run_id=existing.last_ingestion_run_id or "",
                    status=existing.status,  # type: ignore[arg-type]
                    duplicate_of_document_version_id=existing.id,
                )

            artifact = self._store.put_bytes(
                project.id,
                ArtifactKind.PDF_ORIGINAL,
                content,
                metadata={"filename": filename, "sha256": digest},
            )
            paper_repo = PaperRepository(session)
            paper = paper_repo.add(
                project_id=project.id,
                title=_title_for(info.metadata, filename),
                authors=_authors_for(info.metadata),
                year=_year_for(info.metadata),
            )
            version = DocumentVersionRepository(session).add(
                paper_id=paper.id,
                sha256=digest,
                file_key=artifact.artifact_id,
                parser_version=self._parser.parser_version,
                page_count=info.page_count,
                status="uploaded",
            )
            paper_id, version_id = paper.id, version.id

        run = self._jobs.submit(
            project_id=project.id,
            operation=INGEST_OPERATION,
            task_type=INGEST_OPERATION,
            payload={"document_version_id": version_id, "paper_id": paper_id},
        )
        with self._database.session() as session:
            stored = DocumentVersionRepository(session).get(version_id)
            if stored is not None:
                stored.last_ingestion_run_id = run.run_id

        logger.info(
            "document_uploaded",
            extra={
                "event_type": "document.uploaded",
                "status_code": info.page_count,
                "run_id": run.run_id,
            },
        )
        return UploadReceipt(
            paper_id=paper_id,
            document_version_id=version_id,
            ingestion_run_id=run.run_id,
            status="uploaded",
        )

    def reparse(self, project_id: str, paper_id: str, version_id: str) -> UploadReceipt:
        """Queue a new immutable version; repeat requests reuse the same parser revision."""
        from sqlalchemy import select

        with publication(self._database, project_id=project_id) as session:
            paper = session.get(Paper, paper_id)
            source = session.get(DocumentVersion, version_id)
            if (paper is None or paper.deleted_at is not None or paper.project_id != project_id
                    or source is None or source.paper_id != paper_id):
                raise NotFoundError("paper version not found")
            revision = session.scalar(select(DocumentVersion).where(
                DocumentVersion.paper_id == paper_id,
                DocumentVersion.sha256 == source.sha256,
                DocumentVersion.parser_version == self._parser.parser_version,
            ))
            if revision is None:
                revision = DocumentVersionRepository(session).add(
                    paper_id=paper_id, sha256=source.sha256, file_key=source.file_key,
                    parser_version=self._parser.parser_version, page_count=source.page_count,
                )
            new_id = revision.id
            previous_run = revision.last_ingestion_run_id
            status = revision.status

        if previous_run is None:
            run = self._jobs.submit(
                project_id=project_id, operation=INGEST_OPERATION, task_type=INGEST_OPERATION,
                payload={"document_version_id": new_id, "paper_id": paper_id},
                idempotency_key=f"parser-revision:{new_id}",
            )
            previous_run = run.run_id
            with publication(self._database, project_id=project_id) as session:
                stored = session.get(DocumentVersion, new_id)
                assert stored is not None
                stored.last_ingestion_run_id = previous_run
        return UploadReceipt(paper_id=paper_id, document_version_id=new_id,
                             ingestion_run_id=previous_run, status=status)  # type: ignore[arg-type]

    # --- ingestion (runs in the worker) -----------------------------------
    def run_ingestion(self, document_version_id: str) -> dict[str, Any]:
        """Parse one document version and persist the result. Safe to retry."""
        with self._database.session() as session:
            version = DocumentVersionRepository(session).get(document_version_id)
            if version is None:
                raise NotFoundError(
                    "document version not found", details={"document_version_id": document_version_id}
                )
            paper = PaperRepository(session).get(version.paper_id)
            if paper is None:  # pragma: no cover - foreign key guarantees this
                raise NotFoundError("paper not found", details={"paper_id": version.paper_id})
            project_id = paper.project_id
            artifact_id = version.file_key
            existing_parse = version.parsed_artifact_id
            if existing_parse is None:
                version.status = "parsing"

        if existing_parse is not None:
            # Retrying an ingestion must keep block IDs and evidence spans immutable.
            parsed = self.get_parsed_document(paper.id, document_version_id)
            return {
                "artifact_ids": [existing_parse],
                "parsed_artifact_id": existing_parse,
                "status": parsed.quality.status,
                "page_count": parsed.quality.page_count,
                "blocks": len(parsed.blocks),
            }

        try:
            source = self._store.resolve(project_id, artifact_id)
        except ArtifactNotFoundError as exc:
            self._mark_failed(document_version_id, "original PDF is missing from storage")
            raise AppError(
                "original PDF is missing from storage",
                code=ErrorCode.PDF_INVALID,
                status_code=409,
            ) from exc

        parsed = self._parser.parse(source, document_version_id)
        payload = parsed.model_dump_json().encode("utf-8")
        parsed_artifact = self._store.put_bytes(
            project_id,
            ArtifactKind.PARSED_DOCUMENT,
            payload,
            metadata={
                "document_version_id": document_version_id,
                "parser_version": parsed.parser_version,
            },
        )

        with self._database.session() as session:
            version = DocumentVersionRepository(session).get(document_version_id)
            if version is None:  # pragma: no cover
                raise NotFoundError("document version disappeared")
            DocumentVersionRepository(session).update_ingestion(
                version,
                status=parsed.quality.status,
                page_count=parsed.quality.page_count,
                parsed_artifact_id=parsed_artifact.artifact_id,
                quality=parsed.quality.model_dump(mode="json"),
            )
            saved_paper = session.get(Paper, version.paper_id)
            if saved_paper is not None:
                self._promote_parsed_title(session, saved_paper, version, parsed)

        return {
            "artifact_ids": [parsed_artifact.artifact_id],
            "parsed_artifact_id": parsed_artifact.artifact_id,
            "status": parsed.quality.status,
            "page_count": parsed.quality.page_count,
            "blocks": len(parsed.blocks),
        }

    @staticmethod
    def _promote_parsed_title(session: Session, paper: Paper, version: DocumentVersion,
                              parsed: ParsedDocument) -> None:
        """Only replace the upload filename fallback, using a prominent first-page heading."""
        if not parsed.pages or parsed.metadata.get("Title", "").strip():
            return
        original = session.get(Artifact, version.file_key)
        if original is None:
            return
        filename = json.loads(original.provenance_json or "{}").get("filename")
        if not filename or paper.title != Path(filename).stem[:500]:
            return
        page = parsed.pages[0]
        for block in parsed.blocks:
            if block.page_index != 0 or block.bbox is None or block.bbox.y0 > page.height * 0.35:
                return
            title = " ".join(block.text.split())
            if not title or title.isdecimal():
                continue
            centered = abs((block.bbox.x0 + block.bbox.x1) / 2 - page.width / 2) < page.width * 0.12
            if (block.kind == "heading" and block.heading_level == 1 and centered
                    and 8 <= len(title) <= 500 and not re.match(
                        r"(?i)^(?:\d+[.\s]|abstract\b|introduction\b|proceedings\b|arxiv\b|摘要|引言)", title
                    )):
                paper.title = title
            return

    def _mark_failed(self, document_version_id: str, reason: str) -> None:
        with self._database.session() as session:
            version = DocumentVersionRepository(session).get(document_version_id)
            if version is not None:
                version.status = "failed"
                version.quality_json = json.dumps({"status": "failed", "notes": [reason]})

    # --- reads ------------------------------------------------------------
    def get_paper(self, paper_id: str) -> PaperSummary:
        with self._database.session() as session:
            paper = PaperRepository(session).get(paper_id)
            if paper is None or paper.deleted_at is not None:
                raise NotFoundError("paper not found", details={"paper_id": paper_id})
            versions = DocumentVersionRepository(session).list_for_paper(paper_id)
            return _paper_summary(paper, versions)

    def list_papers(
        self,
        project_id: str,
        *,
        status: str | None = None,
        query: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[PaperSummary]:
        self._require_project(project_id)
        page_size = clamp_limit(limit)
        with self._database.session() as session:
            papers, next_cursor = PaperRepository(session).list_page_by_project(
                project_id, limit=page_size, cursor=cursor, query=query, status=status
            )
            items: list[PaperSummary] = []
            for paper in papers:
                versions = DocumentVersionRepository(session).list_for_paper(paper.id)
                summary = _paper_summary(paper, versions)
                items.append(summary)
            return Page[PaperSummary](items=items, next_cursor=next_cursor)

    def get_evidence_by_id(self, evidence_id: str) -> EvidenceRef:
        """Resolve a version or publication locator back to its frozen reference."""
        if evidence_id.startswith("ocr:"):
            return self._ocr_reader.get_evidence_by_id(evidence_id)
        if evidence_id.startswith("eq:"):
            from paper_assistant.research.equation_sources import original_equation_sources

            match = re.fullmatch(r"eq:([^:]+):\d+:[0-9a-f]{24}", evidence_id)
            if not match:
                raise ValidationFailedError("malformed original equation locator")
            with self._database.session() as session:
                version = DocumentVersionRepository(session).get(match[1])
                if version is None:
                    raise NotFoundError("equation document version not found")
                paper_id = version.paper_id
            parsed = self.get_parsed_document(paper_id, match[1])
            for ref in original_equation_sources(self, parsed, paper_id):
                if ref.evidence_id == evidence_id:
                    return ref
            raise NotFoundError("equation does not exist in this document version")
        parts = evidence_id.rsplit(":", 2)
        if len(parts) != 3:
            raise ValidationFailedError(
                "evidence id must look like version:block:start-end",
                details={"evidence_id": evidence_id[:120]},
            )
        version_id, block_id, span = parts
        page_anchor = span=="unverified" and re.fullmatch(r"page-\d+(?:-[\w-]+)?",block_id)
        if not page_anchor:
            start_raw, _, end_raw = span.partition("-")
            try:
                start, end = int(start_raw), int(end_raw)
            except ValueError as exc:
                raise ValidationFailedError(
                    "evidence id has a malformed span",
                    details={"evidence_id": evidence_id[:120]},
                ) from exc

        with self._database.session() as session:
            version = DocumentVersionRepository(session).get(version_id)
            if version is None or version.parsed_artifact_id is None:
                raise NotFoundError(
                    "evidence refers to an unknown or unparsed document version",
                    details={"document_version_id": version_id},
                )
            paper = PaperRepository(session).get(version.paper_id)
            if paper is None:  # pragma: no cover
                raise NotFoundError("paper not found")
            paper_id = paper.id

        if page_anchor:
            from paper_assistant.research.table_sources import original_table_sources
            parsed = self.get_parsed_document(paper_id,version_id)
            for ref in original_table_sources(self,parsed,paper_id):
                if ref.evidence_id==evidence_id:
                    return ref
            raise NotFoundError("page anchor does not exist in this document version")
        return self.get_evidence_span(
            paper_id,
            block_id=block_id,
            start_char=start,
            end_char=end,
            version_id=version_id,
            evidence_id=evidence_id,
        )

    def get_content(
        self,
        paper_id: str,
        *,
        version_id: str | None = None,
        page_index: int | None = None,
        max_blocks: int = 400,
    ) -> PaperContentResponse:
        paper, version = self._resolve_version(paper_id, version_id)
        parsed = self._load_parsed(version)

        blocks = (
            parsed.blocks_for_page(page_index) if page_index is not None else parsed.blocks
        )
        truncated = len(blocks) > max_blocks
        return PaperContentResponse(
            paper_id=paper.id,
            document_version_id=version.id,
            status=version.status,
            page_index=page_index,
            page_count=version.page_count,
            blocks=blocks[:max_blocks],
            sections=parsed.sections,
            pages=parsed.pages,
            quality=parsed.quality,
            truncated=truncated,
        )

    def get_parsed_document(self, paper_id: str, version_id: str | None = None) -> ParsedDocument:
        _, version = self._resolve_version(paper_id, version_id)
        return self._load_parsed(version)

    def get_ocr_publication(
        self, paper_id: str, manifest_id: str, *, version_id: str | None = None,
    ) -> OCRPublicationResponse:
        return self._ocr_reader.get_publication(paper_id, manifest_id, version_id=version_id)

    def get_evidence_span(
        self,
        paper_id: str,
        *,
        block_id: str,
        start_char: int | None = None,
        end_char: int | None = None,
        version_id: str | None = None,
        evidence_id: str | None = None,
        publication_id: str | None = None,
        page_index: int | None = None,
    ) -> EvidenceRef:
        if publication_id is not None:
            return self._ocr_reader.get_evidence_span(
                paper_id, publication_id=publication_id, page_index=page_index, block_id=block_id,
                start_char=start_char, end_char=end_char, version_id=version_id,
            )
        paper, version = self._resolve_version(paper_id, version_id)
        parsed = self._load_parsed(version)
        block = parsed.block(block_id)
        if block is None:
            raise NotFoundError(
                "block not found in this document version",
                details={"block_id": block_id, "document_version_id": version.id},
            )
        if not block.text:
            raise ValidationFailedError(
                "block has no text to quote",
                details={"block_id": block_id, "kind": block.kind},
            )

        start = 0 if start_char is None else start_char
        end = len(block.text) if end_char is None else end_char
        if start < 0 or end > len(block.text) or end <= start:
            raise ValidationFailedError(
                "character span is outside the block text",
                details={
                    "block_id": block_id,
                    "start_char": start,
                    "end_char": end,
                    "text_length": len(block.text),
                },
            )

        locator_id = evidence_id or f"{version.id}:{block_id}:{start}-{end}"
        if any(re.match(r"^\s*(?:Table|表)\s*(?:\d+|[IVXLCDM]+)",b.text,re.I)
               for b in parsed.blocks_for_page(block.page_index)):
            from paper_assistant.research.table_sources import original_table_sources
            for ref in original_table_sources(self,parsed,paper_id):
                if ref.evidence_id==locator_id and ref.table_locator:
                    return ref
        return EvidenceRef(
            evidence_id=locator_id,
            source_id=paper.id,
            source_level="full_text",
            document_version_id=version.id,
            page_index=block.page_index,
            block_id=block.block_id,
            start_char=start,
            end_char=end,
            quote=block.text[start:end],
            support_status="supports",
        )

    def open_original(self, paper_id: str, version_id: str | None = None) -> tuple[Path, str]:
        paper, version = self._resolve_version(paper_id, version_id)
        path = self._store.resolve(paper.project_id, version.file_key)
        return path, f"{_slug(paper.title)}-{version.id[:8]}.pdf"

    # --- helpers ----------------------------------------------------------
    def _require_project(self, project_id: str):  # type: ignore[no-untyped-def]
        from paper_assistant.infra.models import Project

        with self._database.session() as session:
            project = session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found", details={"project_id": project_id})
            return project

    def _resolve_version(
        self, paper_id: str, version_id: str | None
    ) -> tuple[Paper, DocumentVersion]:
        with self._database.session() as session:
            paper = PaperRepository(session).get(paper_id)
            if paper is None or paper.deleted_at is not None:
                raise NotFoundError("paper not found", details={"paper_id": paper_id})
            repo = DocumentVersionRepository(session)
            version = repo.get(version_id) if version_id else repo.latest_for_paper(paper_id)
            if version is None or version.paper_id != paper.id:
                raise NotFoundError(
                    "document version not found",
                    details={"paper_id": paper_id, "document_version_id": version_id},
                )
            return paper, version

    def _load_parsed(self, version: DocumentVersion) -> ParsedDocument:
        if not version.parsed_artifact_id:
            raise DocumentNotReadyError(
                "document has not been parsed yet",
                details={
                    "document_version_id": version.id,
                    "status": version.status,
                    "ingestion_run_id": version.last_ingestion_run_id,
                },
            )
        with self._database.session() as session:
            paper = PaperRepository(session).get(version.paper_id)
            if paper is None:  # pragma: no cover
                raise NotFoundError("paper not found")
            project_id = paper.project_id
        raw = self._store.read_bytes(project_id, version.parsed_artifact_id)
        return ParsedDocument.model_validate_json(raw)


def _paper_summary(paper: Paper, versions: list[DocumentVersion]) -> PaperSummary:
    from paper_assistant.core.time import as_utc

    try:
        authors = json.loads(paper.authors_json or "[]")
    except json.JSONDecodeError:
        authors = []
    return PaperSummary(
        paper_id=paper.id,
        project_id=paper.project_id,
        title=paper.title,
        authors=[str(author) for author in authors] if isinstance(authors, list) else [],
        year=paper.year,
        doi=paper.doi,
        arxiv_id=paper.arxiv_id,
        source_kind=paper.source_kind,
        versions=[
            DocumentVersionSummary(
                document_version_id=version.id,
                paper_id=version.paper_id,
                status=version.status,  # type: ignore[arg-type]
                sha256=version.sha256,
                parser_version=version.parser_version,
                page_count=version.page_count,
                created_at=as_utc(version.created_at),
            )
            for version in versions
        ],
        created_at=as_utc(paper.created_at),
    )


def _title_for(metadata: dict[str, str], filename: str) -> str:
    for key in ("Title", "title", "/Title"):
        value = metadata.get(key)
        if value and value.strip():
            return value.strip()[:500]
    return Path(filename).stem[:500] or "Untitled"


def _authors_for(metadata: dict[str, str]) -> list[str]:
    raw = metadata.get("Author") or metadata.get("author") or ""
    if not raw.strip():
        return []
    return [part.strip() for part in raw.replace(";", ",").split(",") if part.strip()][:50]


def _year_for(metadata: dict[str, str]) -> int | None:
    """Read only explicit publication-year fields, never PDF lifecycle dates.

    Supported keys are exactly PublicationYear, publication_year and
    /PublicationYear. Values must be a single ASCII four-digit year in
    1900..2099 (surrounding whitespace is allowed). Every supplied supported
    field must be valid and agree; missing, ambiguous or conflicting data
    stays unknown. Generic dates, body text and references are not evidence.
    """
    import re

    years: set[int] = set()
    for key in ("PublicationYear", "publication_year", "/PublicationYear"):
        if key not in metadata:
            continue
        value = metadata[key].strip()
        if re.fullmatch(r"(?:19|20)[0-9]{2}", value) is None:
            return None
        years.add(int(value))
    return next(iter(years)) if len(years) == 1 else None


def _slug(title: str) -> str:
    cleaned = "".join(
        character if character.isalnum() or character in "-_" else "-" for character in title
    )
    return (cleaned.strip("-") or "paper")[:60]




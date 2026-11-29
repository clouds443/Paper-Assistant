"""Paper and document-version persistence."""

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.infra.models import DocumentVersion, Paper


def _encode_paper_cursor(
    paper: Paper, project_id: str, query: str | None, status: str | None
) -> str:
    payload = [1, project_id, paper.created_at.isoformat(), paper.id, query, status]
    return base64.urlsafe_b64encode(
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ).decode().rstrip("=")


def _decode_paper_cursor(
    cursor: str, project_id: str, query: str | None, status: str | None
) -> tuple[datetime, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.b64decode(padded, altchars=b"-_", validate=True).decode("utf-8")
        payload = json.loads(raw)
        if not isinstance(payload, list) or len(payload) != 6:
            raise ValueError("invalid cursor shape")
        version, owner, timestamp, paper_id, saved_query, saved_status = payload
        if version != 1 or owner != project_id or saved_query != query or saved_status != status:
            raise ValueError("cursor scope changed")
        if not isinstance(timestamp, str) or not isinstance(paper_id, str) or not paper_id:
            raise ValueError("invalid cursor boundary")
        return datetime.fromisoformat(timestamp), paper_id
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise ValidationFailedError("invalid paper pagination cursor") from exc


class PaperRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(
        self,
        *,
        project_id: str,
        title: str,
        authors: list[str] | None = None,
        year: int | None = None,
        doi: str | None = None,
        arxiv_id: str | None = None,
        source_kind: str = "upload",
    ) -> Paper:
        paper = Paper(
            project_id=project_id,
            title=title[:500],
            authors_json=json.dumps(authors or [], ensure_ascii=False),
            year=year,
            doi=doi,
            arxiv_id=arxiv_id,
            source_kind=source_kind,
        )
        self._session.add(paper)
        self._session.flush()
        return paper

    def get(self, paper_id: str) -> Paper | None:
        return self._session.get(Paper, paper_id)

    def list_by_project(self, project_id: str, limit: int = 100) -> list[Paper]:
        return list(
            self._session.execute(
                select(Paper)
                .where(Paper.project_id == project_id, Paper.deleted_at.is_(None))
                .order_by(Paper.created_at.desc(), Paper.id.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )

    def list_page_by_project(
        self,
        project_id: str,
        *,
        limit: int,
        cursor: str | None = None,
        query: str | None = None,
        status: str | None = None,
    ) -> tuple[list[Paper], str | None]:
        """Stable keyset page; filter before selecting the page boundary."""
        query = query or None
        status = status or None
        statement = (
            select(Paper)
            .where(Paper.project_id == project_id, Paper.deleted_at.is_(None))
            .order_by(Paper.created_at.desc(), Paper.id.desc())
        )
        if cursor is not None:
            created_at, paper_id = _decode_paper_cursor(cursor, project_id, query, status)
            statement = statement.where(
                or_(
                    Paper.created_at < created_at,
                    and_(Paper.created_at == created_at, Paper.id < paper_id),
                )
            )
        if status:
            statement = statement.where(
                select(DocumentVersion.id)
                .where(DocumentVersion.paper_id == Paper.id, DocumentVersion.status == status)
                .exists()
            )
        # Keep the existing Unicode case-insensitive literal substring semantics.
        # SQL LOWER/LIKE would change non-ASCII case folding and wildcard handling.
        # Stream candidates so title filtering never materializes the whole project.
        if not query:
            statement = statement.limit(limit + 1)
        candidates = self._session.execute(
            statement.execution_options(yield_per=max(limit + 1, 100))
        ).scalars()
        papers: list[Paper] = []
        try:
            for paper in candidates:
                if query and query.lower() not in paper.title.lower():
                    continue
                papers.append(paper)
                if len(papers) > limit:
                    break
        finally:
            candidates.close()
        if len(papers) <= limit:
            return papers, None
        papers = papers[:limit]
        return papers, _encode_paper_cursor(papers[-1], project_id, query, status)

    def find_version_by_sha(self, project_id: str, sha256: str) -> DocumentVersion | None:
        return self._session.execute(
            select(DocumentVersion)
            .join(Paper, Paper.id == DocumentVersion.paper_id)
            .where(Paper.project_id == project_id, DocumentVersion.sha256 == sha256)
            .order_by(DocumentVersion.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()


class DocumentVersionRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(
        self,
        *,
        paper_id: str,
        sha256: str,
        file_key: str,
        parser_version: str,
        page_count: int | None = None,
        status: str = "uploaded",
    ) -> DocumentVersion:
        version = DocumentVersion(
            paper_id=paper_id,
            sha256=sha256,
            file_key=file_key,
            parser_version=parser_version,
            page_count=page_count,
            status=status,
        )
        self._session.add(version)
        self._session.flush()
        return version

    def get(self, document_version_id: str) -> DocumentVersion | None:
        return self._session.get(DocumentVersion, document_version_id)

    def latest_for_paper(self, paper_id: str) -> DocumentVersion | None:
        return self._session.execute(
            select(DocumentVersion)
            .where(DocumentVersion.paper_id == paper_id)
            .order_by(DocumentVersion.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()

    def list_for_paper(self, paper_id: str) -> list[DocumentVersion]:
        return list(
            self._session.execute(
                select(DocumentVersion)
                .where(DocumentVersion.paper_id == paper_id)
                .order_by(DocumentVersion.created_at.desc())
            )
            .scalars()
            .all()
        )

    def update_ingestion(
        self,
        version: DocumentVersion,
        *,
        status: str,
        page_count: int | None,
        parsed_artifact_id: str | None,
        quality: dict[str, Any] | None,
    ) -> None:
        version.status = status
        version.page_count = page_count
        version.parsed_artifact_id = parsed_artifact_id
        version.quality_json = json.dumps(quality, ensure_ascii=False) if quality else None

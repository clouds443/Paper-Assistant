"""Project persistence: cursor pagination over the fact store."""

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime

from sqlalchemy import and_, case, func, or_, select, union_all
from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import Subquery

from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.core.time import as_utc
from paper_assistant.infra.models import Artifact, DocumentVersion, Paper, Project, Run
from paper_assistant.schemas.projects import ProjectOrder


def encode_cursor(timestamp: datetime, project_id: str, order: ProjectOrder = "created") -> str:
    raw = (
        f"{timestamp.isoformat()}|{project_id}"
        if order == "created"
        else json.dumps(["v1", order, timestamp.isoformat(), project_id], separators=(",", ":"))
    )
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(cursor: str, order: ProjectOrder = "created") -> tuple[datetime, str]:
    padding = "=" * (-len(cursor) % 4)
    try:
        raw = base64.b64decode(cursor + padding, altchars=b"-_", validate=True).decode("utf-8")
        if order == "recent_activity":
            payload = json.loads(raw)
            if not isinstance(payload, list) or len(payload) != 4 or payload[:2] != ["v1", order]:
                raise ValueError("cursor order or version mismatch")
            timestamp_raw, project_id = payload[2:]
        else:
            timestamp_raw, separator, project_id = raw.partition("|")
            if not separator:
                raise ValueError("invalid legacy boundary")
        if (
            not isinstance(timestamp_raw, str)
            or "T" not in timestamp_raw
            or not isinstance(project_id, str)
            or not project_id
            or len(project_id) > 36
            or "|" in project_id
        ):
            raise ValueError("invalid cursor boundary")
        timestamp = as_utc(datetime.fromisoformat(timestamp_raw)).replace(tzinfo=None)
        return timestamp, project_id
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError, OverflowError) as exc:
        raise ValidationFailedError(
            "invalid pagination cursor",
            details={"cursor": cursor[:80]},
        ) from exc


def _activity_by_project(project_id: str | None = None) -> Subquery:
    """Aggregate each durable source once; no write hooks or per-project reads.

    Version ownership follows papers. Read-only views, run events/steps and
    filesystem access times are deliberately not independent activity sources.
    """
    sources = []
    for model, owner in (
        (Project, Project.id),
        (Paper, Paper.project_id),
        (Run, Run.project_id),
        (Artifact, Artifact.project_id),
    ):
        latest = case(
            (model.created_at > model.updated_at, model.created_at), else_=model.updated_at
        )
        source = select(owner.label("project_id"), latest.label("activity_at"))
        if project_id is not None:
            source = source.where(owner == project_id)
        sources.append(source)
    version_latest = case(
        (DocumentVersion.created_at > DocumentVersion.updated_at, DocumentVersion.created_at),
        else_=DocumentVersion.updated_at,
    )
    versions = select(Paper.project_id, version_latest).join(
        DocumentVersion, DocumentVersion.paper_id == Paper.id
    )
    if project_id is not None:
        versions = versions.where(Paper.project_id == project_id)
    sources.append(versions)
    activity = union_all(*sources).subquery()
    return (
        select(activity.c.project_id, func.max(activity.c.activity_at).label("last_activity_at"))
        .group_by(activity.c.project_id)
        .subquery()
    )


class ProjectRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, *, name: str, research_topic: str | None) -> Project:
        project = Project(name=name, research_topic=research_topic)
        self._session.add(project)
        self._session.flush()
        return project

    def get(self, project_id: str) -> Project | None:
        return self._session.get(Project, project_id)

    def last_activity_at(self, project_id: str) -> datetime:
        activity = _activity_by_project(project_id)
        value: datetime = self._session.execute(
            select(activity.c.last_activity_at).where(activity.c.project_id == project_id)
        ).scalar_one()
        return value

    def list(
        self, *, limit: int, cursor: str | None, order: ProjectOrder = "created"
    ) -> tuple[list[tuple[Project, datetime]], str | None]:
        activity = _activity_by_project()
        sort_key = Project.created_at if order == "created" else activity.c.last_activity_at
        statement = (
            select(Project, activity.c.last_activity_at)
            .join(activity, activity.c.project_id == Project.id)
            .order_by(sort_key.desc(), Project.id.desc())
        )
        if cursor is not None:
            timestamp, project_id = decode_cursor(cursor, order)
            statement = statement.where(
                or_(
                    sort_key < timestamp,
                    and_(sort_key == timestamp, Project.id < project_id),
                )
            )
        projects = [
            (project, timestamp)
            for project, timestamp in self._session.execute(statement.limit(limit + 1)).all()
        ]
        next_cursor = None
        if len(projects) > limit:
            projects = projects[:limit]
            last, activity_at = projects[-1]
            next_cursor = encode_cursor(
                last.created_at if order == "created" else activity_at, last.id, order
            )
        return projects, next_cursor

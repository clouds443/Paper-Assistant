"""Dataset ingestion: CSV/JSON → typed rows with a recorded schema and hash.

Ingestion never borrows a file path from the caller and never executes anything in
the data; column names and cell text stay data all the way to the rendered figure.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re

from sqlalchemy import select

from paper_assistant.core.errors import NotFoundError, ValidationFailedError
from paper_assistant.core.ids import new_id
from paper_assistant.core.time import as_utc
from paper_assistant.documents.repository import PaperRepository
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Project
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.plots import (
    DatasetColumn,
    DatasetSchema,
    DatasetSummary,
    SourceKind,
)

MAX_ROWS = 20_000
MAX_COLUMNS = 64
MAX_BYTES = 8 * 1024 * 1024
_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?$")

Row = dict[str, str]


class DatasetStore:
    """Datasets are stored as an immutable JSON artifact plus a schema row."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def save(
        self,
        *,
        project_id: str,
        name: str,
        source_kind: str,
        sha256: str,
        schema: DatasetSchema,
        artifact_id: str,
    ) -> str:
        from paper_assistant.infra.graph_models import DatasetRow

        with self._database.session() as session:
            row = DatasetRow(
                id=new_id(),
                project_id=project_id,
                name=name[:200],
                source_kind=source_kind,
                sha256=sha256,
                artifact_id=artifact_id,
                schema_json=schema.model_dump_json(),
            )
            session.add(row)
            return row.id

    def get(self, dataset_id: str) -> DatasetSummary:
        from paper_assistant.infra.graph_models import DatasetRow

        with self._database.session() as session:
            row = session.get(DatasetRow, dataset_id)
            if row is None:
                raise NotFoundError("dataset not found", details={"dataset_id": dataset_id})
            return DatasetSummary(
                dataset_id=row.id,
                project_id=row.project_id,
                name=row.name,
                source_kind=row.source_kind,  # type: ignore[arg-type]
                sha256=row.sha256,
                schema=DatasetSchema.model_validate_json(row.schema_json),
                created_at=as_utc(row.created_at),
            )

    def artifact_of(self, dataset_id: str) -> str:
        from paper_assistant.infra.graph_models import DatasetRow

        with self._database.session() as session:
            row = session.get(DatasetRow, dataset_id)
            if row is None:
                raise NotFoundError("dataset not found", details={"dataset_id": dataset_id})
            return row.artifact_id

    def list_for_project(self, project_id: str, limit: int = 50) -> list[DatasetSummary]:
        from paper_assistant.infra.graph_models import DatasetRow

        with self._database.session() as session:
            rows = (
                session.execute(select(DatasetRow).where(DatasetRow.project_id == project_id))
                .scalars()
                .all()
            )
            return [
                DatasetSummary(
                    dataset_id=row.id,
                    project_id=row.project_id,
                    name=row.name,
                    source_kind=row.source_kind,  # type: ignore[arg-type]
                    sha256=row.sha256,
                    schema=DatasetSchema.model_validate_json(row.schema_json),
                    created_at=as_utc(row.created_at),
                )
                for row in rows[:limit]
            ]


class DatasetService:
    def __init__(self, database: Database, store: ArtifactStore) -> None:
        self._database = database
        self._store = store
        self._datasets = DatasetStore(database)

    def ingest(
        self,
        project_id: str,
        content: bytes,
        *,
        name: str,
        source_kind: SourceKind = "uploaded",
    ) -> DatasetSummary:
        self._require_project(project_id)
        if len(content) > MAX_BYTES:
            raise ValidationFailedError("dataset file is too large", details={"max_bytes": MAX_BYTES})
        rows, columns = _parse(content, name)
        if not rows:
            raise ValidationFailedError("dataset has no data rows")
        schema = DatasetSchema(columns=columns, row_count=len(rows))

        payload = json.dumps(
            {"rows": rows, "schema": schema.model_dump(mode="json")}, ensure_ascii=False
        ).encode("utf-8")
        artifact = self._store.put_bytes(
            project_id,
            ArtifactKind.DATASET_SNAPSHOT,
            payload,
            metadata={"name": name, "source_kind": source_kind},
        )
        dataset_id = self._datasets.save(
            project_id=project_id,
            name=name,
            source_kind=source_kind,
            sha256=hashlib.sha256(content).hexdigest(),
            schema=schema,
            artifact_id=artifact.artifact_id,
        )
        return self.get(dataset_id)

    def get(self, dataset_id: str) -> DatasetSummary:
        return self._datasets.get(dataset_id)

    def rows(self, dataset_id: str) -> list[Row]:
        summary = self._datasets.get(dataset_id)
        artifact_id = self._datasets.artifact_of(dataset_id)
        raw = self._store.read_bytes(summary.project_id, artifact_id)
        payload = json.loads(raw.decode("utf-8"))
        rows = payload.get("rows")
        return rows if isinstance(rows, list) else []

    def list_for_project(self, project_id: str) -> list[DatasetSummary]:
        return self._datasets.list_for_project(project_id)

    def _require_project(self, project_id: str) -> None:
        with self._database.session() as session:
            if session.get(Project, project_id) is None:
                raise NotFoundError("project not found", details={"project_id": project_id})
        _ = PaperRepository  # keep the import path stable for future cross-checks


def _parse(content: bytes, name: str) -> tuple[list[Row], list[DatasetColumn]]:
    text = content.decode("utf-8-sig", errors="strict")
    if name.lower().endswith(".json") or text.lstrip().startswith(("{", "[")):
        return _parse_json(text)
    return _parse_csv(text)


def _parse_csv(text: str) -> tuple[list[Row], list[DatasetColumn]]:
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration as exc:
        raise ValidationFailedError("CSV is empty") from exc
    names = [cell.strip() for cell in header]
    if not names or any(not item for item in names):
        raise ValidationFailedError("CSV must have a non-empty header row")
    if len(set(names)) != len(names):
        raise ValidationFailedError("CSV header contains duplicate column names")
    if len(names) > MAX_COLUMNS:
        raise ValidationFailedError("dataset has too many columns", details={"max": MAX_COLUMNS})

    rows: list[Row] = []
    for raw in reader:
        if not raw or all(not cell.strip() for cell in raw):
            continue
        if len(raw) > len(names):
            raise ValidationFailedError(
                "CSV row has more cells than the header",
                details={"row_index": len(rows) + 2},
            )
        rows.append({names[index]: (raw[index] if index < len(raw) else "") for index in range(len(names))})
        if len(rows) > MAX_ROWS:
            raise ValidationFailedError("dataset has too many rows", details={"max": MAX_ROWS})
    return rows, _infer(rows, names)


def _parse_json(text: str) -> tuple[list[Row], list[DatasetColumn]]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationFailedError("dataset JSON is invalid", details={"reason": str(exc)[:200]}) from exc
    records = payload.get("rows") if isinstance(payload, dict) else payload
    if not isinstance(records, list) or not records:
        raise ValidationFailedError("JSON dataset must be a non-empty list of objects")
    if not all(isinstance(item, dict) for item in records):
        raise ValidationFailedError("every JSON record must be an object")
    names: list[str] = []
    for record in records:
        for key in record:
            key_text = str(key).strip()
            if key_text not in names:
                names.append(key_text)
    if len(names) > MAX_COLUMNS:
        raise ValidationFailedError("dataset has too many columns", details={"max": MAX_COLUMNS})
    rows: list[Row] = []
    for record in records[:MAX_ROWS]:
        rows.append(
            {
                key: ("" if record.get(key) is None else str(record.get(key)))
                for key in names
            }
        )
    return rows, _infer(rows, names)


def _infer(rows: list[Row], names: list[str]) -> list[DatasetColumn]:
    columns: list[DatasetColumn] = []
    for name in names:
        values = [row.get(name, "").strip() for row in rows]
        non_empty = [value for value in values if value]
        missing = len(values) - len(non_empty)
        if not non_empty:
            column_type = "empty"
        elif all(_NUMBER.match(value) for value in non_empty):
            column_type = "number"
        else:
            column_type = "string"
        columns.append(
            DatasetColumn(name=name, type=column_type, non_empty=len(non_empty), missing=missing)  # type: ignore[arg-type]
        )
    return columns

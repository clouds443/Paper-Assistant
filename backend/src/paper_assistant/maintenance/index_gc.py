"""Offline snapshot collection with conservative references and recoverable quarantine.

The caller MUST stop every API/worker/index writer and reader for the whole
plan/apply/recovery window. The acknowledgment is an operational contract, not a
lock and not an online concurrency guarantee. No settings are loaded here.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from paper_assistant.core.config import AppPaths
from paper_assistant.core.ids import is_safe_identifier
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Chunk, DocumentVersion, Paper
from paper_assistant.retrieval.faiss_index import FaissIndex, IndexMismatchError
from paper_assistant.retrieval.lexical import LexicalIndex
from paper_assistant.schemas.retrieval import IndexManifest

_RESERVED = {
    "active.json",
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_TERMINAL = {"succeeded", "completed", "failed", "cancelled", "canceled", "partial"}


def _identifier(value: str) -> None:
    if (
        not is_safe_identifier(value)
        or value.endswith(".")
        or value.split(".")[0].lower() in _RESERVED
        or value.lower() == "active.json"
    ):
        raise ValueError("unsafe index/project identifier")


def _checked_path(path: Path) -> Path:
    """Reject links/reparse points in every existing ancestor, before resolve."""
    absolute = path.absolute()
    for part in [*reversed(absolute.parents), absolute]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("unsafe path: link or reparse point")
    if absolute.resolve() != absolute:
        raise ValueError("unsafe path resolution")
    return absolute


def _tree_bytes(directory: Path) -> int:
    _checked_path(directory)
    if not directory.exists():
        return 0
    if not directory.is_dir():
        raise ValueError("index path is not a directory")
    total = 0
    for entry in directory.iterdir():
        _checked_path(entry)
        if entry.is_dir():
            total += _tree_bytes(entry)
        elif entry.is_file():
            total += entry.stat().st_size
        else:
            raise ValueError("unsupported file type in index")
    return total


def safe_index_directory(paths: AppPaths, project_id: str, index_id: str) -> Path:
    _identifier(project_id)
    _identifier(index_id)
    root = _checked_path(paths.project_dir(project_id) / "indices")
    target = _checked_path(root / index_id)
    if target.parent != root or target.name != index_id:
        raise ValueError("index must be a direct child of project indices")
    _tree_bytes(target)
    return target


def active_index_id(paths: AppPaths, project_id: str) -> str | None:
    _identifier(project_id)
    pointer = _checked_path(paths.project_dir(project_id) / "indices" / "active.json")
    if not pointer.exists():
        return None
    try:
        value = json.loads(pointer.read_text(encoding="utf-8"))["index_id"]
        if not isinstance(value, str):
            raise ValueError("invalid active pointer")
        _identifier(value)
        return value
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("uncertain active pointer") from exc


def delete_index_rows(
    session: Session,
    project_id: str,
    index_id: str,
    checkpoint: Callable[[str, str], None] | None = None,
) -> None:
    """Validate ownership and delete Chunk/FTS in the caller's ONE transaction."""
    _identifier(project_id)
    _identifier(index_id)
    owners = (
        session.execute(
            select(Paper.project_id)
            .select_from(Chunk)
            .join(DocumentVersion, DocumentVersion.id == Chunk.document_version_id)
            .join(Paper, Paper.id == DocumentVersion.paper_id)
            .where(Chunk.index_id == index_id)
        )
        .scalars()
        .all()
    )
    fts_owners = (
        session.execute(
            text("SELECT DISTINCT project_id FROM chunk_fts WHERE index_id=:i"), {"i": index_id}
        )
        .scalars()
        .all()
    )
    if any(owner != project_id for owner in [*owners, *fts_owners]):
        raise ValueError("index belongs to another project")
    session.execute(delete(Chunk).where(Chunk.index_id == index_id))
    if checkpoint:
        checkpoint("chunks_deleted", index_id)
    LexicalIndex.delete_index_in_session(session, index_id, project_id=project_id)
    if checkpoint:
        checkpoint("fts_deleted", index_id)


@dataclass(frozen=True)
class IndexGCItem:
    index_id: str
    directory: str
    chunk_rows: int
    fts_rows: int
    estimated_bytes: int
    protection_reasons: tuple[str, ...]
    journal_phase: str | None = None


@dataclass(frozen=True)
class IndexGCPlan:
    project_id: str
    retention_days: int
    keep_last: int
    data_dir: str
    database_file: str
    items: tuple[IndexGCItem, ...]


@dataclass
class IndexGCResult:
    deleted: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)


class IndexGCService:
    def __init__(
        self, database: Database, paths: AppPaths, *, offline_maintenance: bool = False
    ) -> None:
        self.database = database
        self.paths = paths
        self.offline_maintenance = offline_maintenance

    @contextmanager
    def _reader(self) -> Iterator[sqlite3.Connection]:
        path = self.database.database_file
        if path is None or not path.is_file():
            raise ValueError("GC requires an existing explicit SQLite database")
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA query_only=ON")
            yield connection
        finally:
            connection.close()

    def _journal_root(self, project_id: str) -> Path:
        return _checked_path(self.paths.project_dir(project_id) / "indices" / ".gc")

    def _journal(self, project_id: str, index_id: str) -> tuple[Path, Path]:
        _identifier(project_id)
        _identifier(index_id)
        root = self._journal_root(project_id)
        record = _checked_path(root / f"{index_id}.json")
        staged = _checked_path(root / index_id)
        _tree_bytes(staged)
        return record, staged

    def _load_journal(self, project_id: str, index_id: str) -> dict[str, Any] | None:
        record, _ = self._journal(project_id, index_id)
        if not record.exists():
            return None
        value = json.loads(record.read_text(encoding="utf-8"))
        database_file = self.database.database_file
        if (
            database_file is None
            or not isinstance(value, dict)
            or value.get("project_id") != project_id
            or value.get("index_id") != index_id
            or value.get("database_file") != str(database_file.resolve())
        ):
            raise ValueError("journal scope mismatch")
        if value.get("phase") not in {"prepared", "staged", "rows_deleted", "done"}:
            raise ValueError("unknown journal phase")
        return value

    def plan_index_gc(self, project_id: str, retention_days: int, keep_last: int) -> IndexGCPlan:
        _identifier(project_id)
        if retention_days < 1 or keep_last < 0:
            raise ValueError("retention must be >= 1 and keep_last >= 0")
        keep_last = max(2, keep_last)
        root = _checked_path(self.paths.project_dir(project_id) / "indices")
        with self._reader() as connection:
            if not connection.execute(
                "SELECT 1 FROM projects WHERE id=?", (project_id,)
            ).fetchone():
                raise ValueError("project does not exist")
            chunk_rows = connection.execute(
                "SELECT c.id, c.index_id, p.project_id FROM chunks c JOIN document_versions v ON v.id=c.document_version_id JOIN papers p ON p.id=v.paper_id"
            ).fetchall()
            fts_rows = connection.execute(
                "SELECT chunk_id, index_id, project_id FROM chunk_fts"
            ).fetchall()
            ids = {
                str(r["index_id"])
                for r in [*chunk_rows, *fts_rows]
                if r["project_id"] == project_id and r["index_id"]
            }
            if root.exists():
                ids.update(p.name for p in root.iterdir() if p.name not in {"active.json", ".gc"})
            journal_root = self._journal_root(project_id)
            if journal_root.exists():
                ids.update(p.stem for p in journal_root.glob("*.json"))
            reasons: dict[str, set[str]] = {i: set() for i in ids}
            try:
                active = active_index_id(self.paths, project_id)
            except (OSError, ValueError):
                active = None
                for value in reasons.values():
                    value.add("uncertain_active_pointer")
            if active in reasons:
                reasons[active].add("active")
            chunks = {
                str(r["id"]): str(r["index_id"])
                for r in chunk_rows
                if r["project_id"] == project_id and r["index_id"]
            }
            self._references(connection, project_id, reasons, chunks)
            successful: list[tuple[datetime, str]] = []
            details: dict[str, tuple[str, int, str | None]] = {}
            cutoff = datetime.now(UTC) - timedelta(days=retention_days)
            for index_id in sorted(ids):
                directory = root / index_id
                size = 0
                phase = None
                try:
                    directory = safe_index_directory(self.paths, project_id, index_id)
                    journal = self._load_journal(project_id, index_id)
                    phase = journal["phase"] if journal else None
                    _, staged = self._journal(project_id, index_id)
                    if directory.exists() and staged.exists():
                        raise ValueError("both source and quarantine exist")
                    location = staged if staged.exists() else directory
                    size = _tree_bytes(location)
                    manifest_path = location / "manifest.json"
                    created = (
                        datetime.fromtimestamp(location.stat().st_mtime, UTC)
                        if location.exists()
                        else None
                    )
                    manifest = None
                    if manifest_path.exists():
                        manifest = IndexManifest.model_validate_json(
                            manifest_path.read_text(encoding="utf-8")
                        )
                        if manifest.project_id != project_id or manifest.index_id != index_id:
                            raise ValueError("manifest ownership mismatch")
                        created = (
                            manifest.created_at.replace(tzinfo=UTC)
                            if manifest.created_at.tzinfo is None
                            else manifest.created_at
                        )
                        own_chunks = {
                            r["id"]
                            for r in chunk_rows
                            if r["index_id"] == index_id and r["project_id"] == project_id
                        }
                        own_fts = [
                            r["chunk_id"]
                            for r in fts_rows
                            if r["index_id"] == index_id and r["project_id"] == project_id
                        ]
                        if (
                            (location / "index.faiss").is_file()
                            and set(manifest.chunk_ids) == own_chunks
                            and manifest.chunk_count == len(own_chunks)
                            and set(own_fts) == own_chunks
                            and len(own_fts) == len(own_chunks)
                            and FaissIndex.load(
                                location / "index.faiss", expected_dimension=manifest.dimension
                            ).size
                            == manifest.chunk_count
                        ):
                            successful.append((created, index_id))
                    elif journal:
                        created = datetime.fromisoformat(journal["created_at"])
                    if created is None:
                        reasons[index_id].add("unknown_age")
                    elif created >= cutoff:
                        reasons[index_id].add("retention")
                    if any(
                        r["project_id"] != project_id
                        for r in [*chunk_rows, *fts_rows]
                        if r["index_id"] == index_id
                    ):
                        reasons[index_id].add("cross_project_ownership")
                except (OSError, ValueError, TypeError, KeyError, IndexMismatchError) as exc:
                    reasons[index_id].add(f"unsafe_or_uncertain_snapshot: {exc}")
                details[index_id] = (str(directory.absolute()), size, phase)
            for _, index_id in sorted(successful, reverse=True)[:keep_last]:
                reasons[index_id].add("latest_successful")
            items = tuple(
                IndexGCItem(
                    i,
                    details[i][0],
                    sum(r["index_id"] == i and r["project_id"] == project_id for r in chunk_rows),
                    sum(r["index_id"] == i and r["project_id"] == project_id for r in fts_rows),
                    details[i][1],
                    tuple(sorted(reasons[i])),
                    details[i][2],
                )
                for i in sorted(ids)
            )
        database_file = self.database.database_file
        assert database_file is not None
        return IndexGCPlan(
            project_id,
            retention_days,
            keep_last,
            str(self.paths.data_dir.resolve()),
            str(database_file.resolve()),
            items,
        )

    def _references(
        self,
        connection: sqlite3.Connection,
        project: str,
        reasons: dict[str, set[str]],
        chunks: dict[str, str],
    ) -> None:
        versions = {
            r[0]
            for r in connection.execute(
                "SELECT v.id FROM document_versions v JOIN papers p ON p.id=v.paper_id WHERE p.project_id=?",
                (project,),
            )
        }

        def protect_all(reason: str) -> None:
            for protection in reasons.values():
                protection.add(reason)

        artifact_projects = {
            row["id"]: row["project_id"]
            for row in connection.execute("SELECT id, project_id FROM artifacts")
        }

        def walk(value: Any, origin: str, key: str = "") -> None:
            if key == "artifact_ids":
                if isinstance(value, list):
                    artifact_ids = value
                elif isinstance(value, dict):
                    artifact_ids = list(value.values())
                else:
                    protect_all("uncertain_artifact:" + origin)
                    return
                for artifact_id in artifact_ids:
                    walk(artifact_id, origin, "artifact_id")
                return
            if key in {"artifact_id", "result_artifact_id", "result_ref"}:
                if value is None and key != "artifact_id":
                    return
                if not isinstance(value, str) or not value.strip():
                    protect_all("uncertain_artifact:" + origin)
                elif artifact_projects.get(value) != project:
                    protect_all("unresolved_artifact:" + origin + ":" + value)
                return
            reference_key = key in {
                "index_id",
                "index_ids",
                "corpus_snapshot_id",
                "chunk_id",
                "chunk_ids",
                "evidence_id",
                "evidence_ids",
            }
            if reference_key and value is not None and not isinstance(value, (str, list)):
                protect_all("uncertain_reference:" + origin)
            if isinstance(value, dict):
                for k, v in value.items():
                    walk(v, origin, "evidence_ids" if key == "field_evidence_ids" else str(k))
            elif isinstance(value, list):
                for child in value:
                    walk(child, origin, key)
            elif isinstance(value, str) and value:
                if value in reasons:
                    reasons[value].add("index_reference:" + origin)
                elif value in chunks:
                    reasons[chunks[value]].add("chunk_reference:" + origin)
                elif key in {"evidence_id", "evidence_ids"} or key == "field_evidence_ids":
                    parts = value.split(":")
                    if not (
                        len(parts) == 3
                        and parts[0] in versions
                        and parts[1]
                        and re.fullmatch(r"\d+-\d+", parts[2])
                    ):
                        protect_all("uncertain_evidence:" + origin)
                elif key in {
                    "index_id",
                    "index_ids",
                    "corpus_snapshot_id",
                    "chunk_id",
                    "chunk_ids",
                }:
                    protect_all("unresolved_reference:" + origin)
                elif any(token in key.lower() for token in ("index", "chunk", "snapshot_ref")):
                    protect_all("uncertain_reference:" + origin)

        def parse(
            raw: str | None, origin: str, key: str = "", *, required: bool = False
        ) -> None:
            if raw is None or (raw == "" and not required):
                return
            try:
                walk(json.loads(raw), origin, key)
            except (ValueError, TypeError):
                protect_all("unreadable_reference:" + origin)

        rows = connection.execute("SELECT * FROM runs WHERE project_id=?", (project,)).fetchall()
        for row in rows:
            if row["status"] not in _TERMINAL:
                protect_all("unfinished_run:" + row["id"])
            for column in ("plan_json", "input_snapshot_json", "output_refs_json"):
                parse(row[column], "run:" + row["id"])
        for row in connection.execute(
            "SELECT j.id, j.status FROM jobs j JOIN runs r ON r.id=j.run_id WHERE r.project_id=?",
            (project,),
        ):
            if row["status"] not in _TERMINAL:
                protect_all("unfinished_job:" + row["id"])
        for row in connection.execute("SELECT * FROM run_steps WHERE project_id=?", (project,)):
            if row["status"] not in _TERMINAL:
                protect_all("unfinished_step:" + row["id"])
            walk(row["result_artifact_id"], "step:" + row["id"], "result_artifact_id")
            for column in (
                "input_json", "input_refs_json", "result_json", "artifact_ids_json",
                "evidence_ids_json",
            ):
                parse(
                    row[column],
                    "step:" + row["id"],
                    "artifact_ids" if column == "artifact_ids_json" else
                    "evidence_ids" if column == "evidence_ids_json" else "",
                    required=column == "artifact_ids_json",
                )
        for table, columns in [
            ("reviews", ("document_json",)),
            ("graph_nodes", ("evidence_ids_json",)),
            ("graph_edges", ("evidence_ids_json",)),
        ]:
            for row in connection.execute(f"SELECT * FROM {table} WHERE project_id=?", (project,)):
                if table == "reviews" and row["corpus_snapshot_id"]:
                    walk(row["corpus_snapshot_id"], "review:" + row["id"], "corpus_snapshot_id")
                for column in columns:
                    parse(
                        row[column],
                        table + ":" + row["id"],
                        "evidence_ids" if column == "evidence_ids_json" else "",
                    )
        for row in connection.execute("SELECT * FROM artifacts WHERE project_id=?", (project,)):
            origin = "artifact:" + row["id"]
            parse(row["provenance_json"], origin)
            if row["kind"] in {"parsed_document", "pdf_original", "dataset_snapshot"}:
                continue
            if "json" not in row["mime"]:
                continue
            try:
                root = _checked_path(self.paths.project_dir(project) / "artifacts")
                location = _checked_path(root / row["relative_key"])
                if not location.is_relative_to(root):
                    raise ValueError("artifact outside project")
                parse(location.read_text(encoding="utf-8"), origin, required=True)
            except (OSError, ValueError):
                protect_all("unreadable_reference:" + origin)

    def _checkpoint(self, phase: str, index_id: str) -> None:
        """Fault-injection seam; the durable state is written before each boundary."""

    def _write_journal(self, path: Path, value: dict[str, Any]) -> None:
        _checked_path(path)
        path.parent.mkdir(exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix="journal-", suffix=".tmp")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(value, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def apply_index_gc(self, plan: IndexGCPlan) -> IndexGCResult:
        if not self.offline_maintenance:
            raise ValueError(
                "offline maintenance acknowledgment required; stop all API/worker readers and writers"
            )
        if (
            plan.data_dir != str(self.paths.data_dir.resolve())
            or self.database.database_file is None
            or plan.database_file != str(self.database.database_file.resolve())
        ):
            raise ValueError("plan storage scope mismatch")
        for item in plan.items:
            expected = self.paths.project_dir(plan.project_id) / "indices" / item.index_id
            if Path(item.directory) != expected.absolute():
                raise ValueError("plan project/directory mismatch")
        result = IndexGCResult()
        for item in plan.items:
            if item.protection_reasons:
                result.skipped[item.index_id] = ", ".join(item.protection_reasons)
                continue
            try:
                current = self.plan_index_gc(plan.project_id, plan.retention_days, plan.keep_last)
                fresh = next((i for i in current.items if i.index_id == item.index_id), None)
                if fresh is None or fresh.journal_phase == "done":
                    result.skipped[item.index_id] = "already_deleted"
                elif fresh.protection_reasons:
                    result.skipped[item.index_id] = ", ".join(fresh.protection_reasons)
                else:
                    self._delete(plan.project_id, item.index_id)
                    result.deleted.append(item.index_id)
            except (OSError, ValueError, sqlite3.Error, SQLAlchemyError) as exc:
                result.failed[item.index_id] = str(exc)
        return result

    def _delete(self, project_id: str, index_id: str) -> None:
        directory = safe_index_directory(self.paths, project_id, index_id)
        if active_index_id(self.paths, project_id) == index_id:
            raise ValueError("active index cannot be deleted")
        record, staged = self._journal(project_id, index_id)
        journal = self._load_journal(project_id, index_id)
        if journal is None:
            database_file = self.database.database_file
            if database_file is None:
                raise ValueError("GC requires an explicit SQLite database")
            created_at = (
                datetime.fromtimestamp(directory.stat().st_mtime, UTC)
                if directory.exists()
                else datetime.now(UTC)
            )
            manifest_file = directory / "manifest.json"
            if manifest_file.exists():
                manifest = IndexManifest.model_validate_json(
                    manifest_file.read_text(encoding="utf-8")
                )
                created_at = (
                    manifest.created_at.replace(tzinfo=UTC)
                    if manifest.created_at.tzinfo is None
                    else manifest.created_at
                )
            journal = {
                "project_id": project_id,
                "index_id": index_id,
                "database_file": str(database_file.resolve()),
                "phase": "prepared",
                "created_at": created_at.isoformat(),
            }
            self._write_journal(record, journal)
            self._checkpoint("prepared", index_id)
        if journal["phase"] in {"prepared", "staged"}:
            if directory.exists():
                if staged.exists():
                    raise ValueError("source and quarantine both exist")
                safe_index_directory(self.paths, project_id, index_id)
                os.rename(directory, staged)
                self._checkpoint("renamed", index_id)
            journal["phase"] = "staged"
            self._write_journal(record, journal)
            self._checkpoint("staged", index_id)
            with self.database.session() as session:
                delete_index_rows(session, project_id, index_id, self._checkpoint)
            self._checkpoint("committed", index_id)
            journal["phase"] = "rows_deleted"
            self._write_journal(record, journal)
            self._checkpoint("rows_deleted", index_id)
        if journal["phase"] == "rows_deleted":
            _, staged = self._journal(project_id, index_id)
            if staged.exists():
                # Explicit containment + recursive reparse checks immediately before delete.
                if staged.parent != self._journal_root(project_id) or staged.name != index_id:
                    raise ValueError("quarantine scope mismatch")
                _tree_bytes(staged)
                shutil.rmtree(staged)
            self._checkpoint("files_deleted", index_id)
            journal["phase"] = "done"
            self._write_journal(record, journal)
            self._checkpoint("done", index_id)

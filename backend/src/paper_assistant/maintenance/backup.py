"""Verified backups and restoration into the application's DATA_DIR layout.

Callers must quiesce API writes and workers before backing up. SQLite snapshots are
consistent individually; copying files is not an online cross-store transaction.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TypedDict

from sqlalchemy import delete, select
from sqlalchemy.engine import make_url

from paper_assistant.infra.database import Database
from paper_assistant.infra.models import RunEvent

MANIFEST_NAME = "manifest.json"
DB_NAME = "app.db"
CHECKPOINT_DB_NAME = "checkpoints.db"
RUNTIME_FILES = {
    f"{name}{suffix}"
    for name in (DB_NAME, CHECKPOINT_DB_NAME)
    for suffix in ("", "-wal", "-shm", "-journal")
}


class SnapshotInfo(TypedDict):
    file: str
    sha256: str
    bytes: int


class ArchiveFile(TypedDict):
    path: str
    sha256: str
    bytes: int


@dataclass
class BackupReport:
    path: Path
    files: int
    bytes: int
    db_bytes: int


@dataclass
class VerifyReport:
    db_integrity: str
    files_checked: int
    mismatches: list[str]
    checkpoint_integrity: str | None = None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _archive_path(root: Path, relative: str) -> Path:
    """Only portable, relative archive paths contained in their designated root."""
    parts = PurePosixPath(relative)
    if (
        not relative or parts.is_absolute() or "\\" in relative or ":" in relative
        or any(part in {".", ".."} for part in relative.split("/"))
    ):
        raise ValueError(f"invalid backup path: {relative}")
    path = root.joinpath(*parts.parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"backup path escapes its root: {relative}")
    return path


def _snapshot_sqlite(source: Path, destination: Path) -> SnapshotInfo:
    with (
        closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original,
        closing(sqlite3.connect(destination)) as snapshot,
    ):
        original.backup(snapshot)
    return {"file": destination.name, "sha256": _sha256(destination), "bytes": destination.stat().st_size}


def create_backup(database_url: str, artifacts_dir: Path, target: Path) -> BackupReport:
    """Snapshot both SQLite databases and files during an offline maintenance window.

    ``artifacts_dir`` is the legacy parameter name for the entire DATA_DIR.
    Database/WAL files are never copied as ordinary artifacts.
    """
    source = artifacts_dir.resolve()
    target = target.resolve()
    database_path = make_url(database_url).database
    if not database_url.startswith("sqlite") or not database_path or database_path == ":memory:":
        raise ValueError("backup requires a file-backed SQLite database")
    if target == source or source.is_relative_to(target):
        raise ValueError("backup target cannot contain the source DATA_DIR")
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"refusing to overwrite backup: {target}")
    target.mkdir(parents=True, exist_ok=True)
    app_snapshot = _snapshot_sqlite(Path(database_path), target / DB_NAME)
    manifest: dict[str, object] = {
        "layout_version": 2,
        "consistency": "offline-quiesced-required",
        "created_at": datetime.now(UTC).isoformat(),
        "database": app_snapshot,
    }
    if (source / CHECKPOINT_DB_NAME).is_file():
        manifest["checkpoint_database"] = _snapshot_sqlite(
            source / CHECKPOINT_DB_NAME, target / CHECKPOINT_DB_NAME
        )
    files: list[ArchiveFile] = []
    copied = target / "artifacts"
    copied.mkdir()
    for directory, children, names in os.walk(source, followlinks=False):
        current = Path(directory)
        retained = []
        for child in children:
            candidate = current / child
            resolved = candidate.resolve()
            if (current == source and child == "backups") or resolved == target or resolved in target.parents:
                continue
            if candidate.is_symlink() or not resolved.is_relative_to(source):
                raise ValueError(f"backup source directory escapes DATA_DIR: {candidate.name}")
            retained.append(child)
        children[:] = retained
        for name in sorted(names):
            path = current / name
            relative = path.relative_to(source).as_posix()
            if current == source and name in RUNTIME_FILES:
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(source):
                raise ValueError(f"backup source file escapes DATA_DIR: {relative}")
            destination = _archive_path(copied, relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
            files.append({"path": relative, "sha256": _sha256(destination), "bytes": destination.stat().st_size})
    manifest["artifacts"] = files
    (target / MANIFEST_NAME).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return BackupReport(
        path=target, files=len(files), bytes=sum(row["bytes"] for row in files),
        db_bytes=app_snapshot["bytes"],
    )


def verify_backup(target: Path) -> VerifyReport:
    """Re-hash the snapshot and check SQLite integrity of the copied database."""
    manifest = json.loads((target / MANIFEST_NAME).read_text(encoding="utf-8"))
    mismatches: list[str] = []

    def check_database(entry: dict[str, object]) -> str:
        db_copy = _archive_path(target, str(entry["file"]))
        if not db_copy.is_file():
            mismatches.append(f"missing database {db_copy.name}")
            return "missing"
        if _sha256(db_copy) != entry["sha256"]:
            mismatches.append(f"database hash mismatch: {db_copy.name}")
        try:
            with closing(sqlite3.connect(db_copy.resolve().as_uri() + "?immutable=1", uri=True)) as connection:
                integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        except sqlite3.DatabaseError:
            integrity = "invalid"
        if integrity != "ok":
            mismatches.append(f"database integrity failed: {db_copy.name}")
        return integrity

    integrity = check_database(manifest["database"])
    checkpoint_integrity = (
        check_database(manifest["checkpoint_database"]) if manifest.get("checkpoint_database") else None
    )

    checked = 0
    for entry in manifest.get("artifacts", []):
        path = _archive_path(target / "artifacts", entry["path"])
        if not path.is_file():
            mismatches.append(f"missing artifact {entry['path']}")
            continue
        checked += 1
        if _sha256(path) != entry["sha256"]:
            mismatches.append(f"artifact hash mismatch: {entry['path']}")
    return VerifyReport(
        db_integrity=integrity, files_checked=checked, mismatches=mismatches,
        checkpoint_integrity=checkpoint_integrity,
    )


def restore_backup(target: Path, dest_dir: Path) -> Path:
    """Verify first, then publish a fresh DATA_DIR; existing user data is never replaced."""
    target = target.resolve()
    dest_dir = dest_dir.absolute()
    if dest_dir.is_symlink() or (dest_dir.exists() and any(dest_dir.iterdir())):
        raise FileExistsError(f"refusing to overwrite existing data directory: {dest_dir}")
    if dest_dir.resolve().is_relative_to(target):
        raise ValueError("restore destination cannot be inside its backup")
    verified = verify_backup(target)
    if verified.mismatches or verified.db_integrity != "ok":
        raise ValueError("backup verification failed: " + "; ".join(verified.mismatches))
    manifest = json.loads((target / MANIFEST_NAME).read_text(encoding="utf-8"))
    if manifest.get("layout_version", 1) not in {1, 2}:
        raise ValueError("unsupported backup layout version")
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".pa-restore-", dir=dest_dir.parent))
    try:
        shutil.copy2(_archive_path(target, manifest["database"]["file"]), stage / DB_NAME)
        if manifest.get("checkpoint_database"):
            shutil.copy2(_archive_path(target, manifest["checkpoint_database"]["file"]), stage / CHECKPOINT_DB_NAME)
        for entry in manifest.get("artifacts", []):
            relative = entry["path"]
            if relative in RUNTIME_FILES:
                # Legacy archives also copied live app.db/WAL; never overwrite the
                # verified primary snapshot with those ordinary file copies.
                if relative == CHECKPOINT_DB_NAME and not manifest.get("checkpoint_database"):
                    shutil.copy2(_archive_path(target / "artifacts", relative), stage / relative)
                continue
            destination = _archive_path(stage, relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(_archive_path(target / "artifacts", relative), destination)
        if dest_dir.exists():
            dest_dir.rmdir()  # Only an empty directory is accepted, including on a race.
        _publish_restore(stage, dest_dir)
    finally:
        if stage.exists() and stage.resolve().parent == dest_dir.parent.resolve():
            shutil.rmtree(stage)
    return dest_dir


def _publish_restore(stage: Path, destination: Path) -> None:
    """Bounded recovery from Windows scanners holding a staging file open.

    Publication never replaces a destination. Other errors, or a destination
    created by another actor, are propagated without a fallback copy/overwrite.
    """
    for attempt in range(5):
        try:
            os.rename(stage, destination)
            return
        except PermissionError as exc:
            if (
                os.name != "nt" or exc.winerror not in {5, 32}
                or destination.exists() or attempt == 4
            ):
                raise
            time.sleep(0.05 * 2**attempt)


def prune_run_events(database: Database, retention_days: int = 30) -> int:
    """Delete run events older than the retention window; returns the row count."""
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    with database.session() as session:
        stale = session.execute(
            select(RunEvent.id).where(RunEvent.created_at < cutoff)
        ).scalars().all()
        if stale:
            session.execute(delete(RunEvent).where(RunEvent.id.in_(stale)))
        return len(stale)

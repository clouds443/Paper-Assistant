"""SQLite persistence layer.

Design constraints (design document sections 6, 12):
* one SQLite file per application, WAL enabled, foreign keys enforced;
* sessions are short lived and never held across model calls;
* the engine is created lazily so importing the app never touches the disk.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from paper_assistant.core.config import Settings

SQLITE_BUSY_TIMEOUT_MS = 5_000


class Base(DeclarativeBase):
    """Declarative base shared by all ORM models."""


def _configure_sqlite_connection(
    dbapi_connection: sqlite3.Connection,
    _connection_record: object = None,
) -> None:
    """Apply per-connection pragmas required for correctness on SQLite."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.execute("PRAGMA synchronous = NORMAL")
    finally:
        cursor.close()


class Database:
    """Owns the SQLAlchemy engine and produces unit-of-work sessions."""

    def __init__(self, url: str, *, echo: bool = False) -> None:
        self._url = url
        self._is_sqlite = url.startswith("sqlite")
        connect_args: dict[str, Any] = {}
        if self._is_sqlite:
            connect_args["check_same_thread"] = False
            if ":memory:" in url:
                connect_args["uri"] = True
        self._engine: Engine = create_engine(
            url,
            echo=echo,
            future=True,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
        if self._is_sqlite:
            event.listen(self._engine, "connect", _configure_sqlite_connection)
        self._session_factory = sessionmaker(
            bind=self._engine,
            expire_on_commit=False,
            autoflush=False,
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> Database:
        return cls(settings.resolved_database_url)

    @property
    def engine(self) -> Engine:
        return self._engine

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Yield a session inside an explicit transaction boundary."""
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def ping(self) -> None:
        """Cheap readiness probe: open a connection and run ``SELECT 1``."""
        with self._engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    def dispose(self) -> None:
        self._engine.dispose()

    @property
    def url(self) -> str:
        return self._url

    @property
    def database_file(self) -> Path | None:
        if not self._is_sqlite or ":memory:" in self._url:
            return None
        _, _, raw_path = self._url.partition("///")
        return Path(raw_path)

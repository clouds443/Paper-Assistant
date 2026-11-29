"""Shared pytest fixtures.

The default suite never talks to a real model provider and never touches the
developer's ``./data`` directory: every fixture builds an isolated temporary
application with its own SQLite file.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient

from paper_assistant.core.config import Settings
from paper_assistant.core.time import FrozenClock
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Project
from paper_assistant.main import create_app

BACKEND_DIR = Path(__file__).resolve().parents[1]


def make_settings(tmp_path: Path, **overrides: object) -> Settings:
    """Build test settings, ignoring any developer ``.env`` file."""
    base: dict[str, object] = {
        "app_env": "test",
        "data_dir": tmp_path / "data",
        # The skill packages live at the repository root, not under backend/.
        "skills_dir": BACKEND_DIR.parent / "skills",
        "log_level": "WARNING",
        "llm_provider": "deepseek",
        "deepseek_api_key": None,
        "embedding_provider": "fake",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]


def apply_migrations(database_url: str) -> None:
    """Run Alembic migrations against an explicit database URL."""
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def migrated_settings(settings: Settings) -> Settings:
    settings.ensure_directories()
    apply_migrations(settings.resolved_database_url)
    return settings


@pytest.fixture
def app(migrated_settings: Settings) -> Iterator[FastAPI]:
    application = create_app(migrated_settings)
    try:
        yield application
    finally:
        application.state.database.dispose()


@pytest.fixture
def database(migrated_settings: Settings) -> Iterator[Database]:
    db = Database.from_settings(migrated_settings)
    try:
        yield db
    finally:
        db.dispose()


@pytest.fixture
def project_id(database: Database) -> str:
    with database.session() as session:
        project = Project(name="test project", research_topic="evidence tracing")
        session.add(project)
        session.flush()
        return project.id


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock(datetime(2026, 10, 21, 0, 0, 0, tzinfo=UTC))


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client

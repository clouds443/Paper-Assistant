"""Application-state backed dependencies for route handlers."""

from __future__ import annotations

from fastapi import Request

from paper_assistant.application import ApplicationRuntime, build_application_runtime
from paper_assistant.core.config import Settings
from paper_assistant.documents.service import DocumentService
from paper_assistant.infra.artifact_registry import SqlArtifactRegistry
from paper_assistant.infra.database import Database
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.jobs.service import JobService
from paper_assistant.projects.service import ProjectService
from paper_assistant.providers.factory import build_llm_provider
from paper_assistant.research.reading import ReadingService
from paper_assistant.retrieval.embedding import EmbeddingProvider, build_embedding_provider
from paper_assistant.retrieval.index_service import IndexService
from paper_assistant.retrieval.service import RetrievalService


def get_settings(request: Request) -> Settings:
    """Return the settings bound to the running application instance."""
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is None:  # pragma: no cover - create_app always sets it
        raise RuntimeError("application settings are not initialised")
    return settings


def get_request_id(request: Request) -> str:
    request_id = getattr(request.state, "request_id", None)
    return request_id if isinstance(request_id, str) else "-"


def get_database(request: Request) -> Database:
    database: Database | None = getattr(request.app.state, "database", None)
    if database is None:  # pragma: no cover - create_app always sets it
        raise RuntimeError("database is not initialised")
    return database


def get_artifact_store(request: Request) -> ArtifactStore:
    store: ArtifactStore | None = getattr(request.app.state, "artifact_store", None)
    if store is None:  # pragma: no cover - create_app always sets it
        raise RuntimeError("artifact store is not initialised")
    return store


def get_artifact_registry(request: Request) -> SqlArtifactRegistry:
    registry: SqlArtifactRegistry | None = getattr(request.app.state, "artifact_registry", None)
    if registry is None:  # pragma: no cover - create_app always sets it
        raise RuntimeError("artifact registry is not initialised")
    return registry


def get_project_service(request: Request) -> ProjectService:
    return ProjectService(get_database(request))


def get_job_service(request: Request) -> JobService:
    return JobService(get_database(request), get_settings(request))


def get_document_service(request: Request) -> DocumentService:
    database = get_database(request)
    settings = get_settings(request)
    return DocumentService(
        database,
        settings,
        get_artifact_store(request),
        jobs=JobService(database, settings),
    )


def get_embedding_provider(request: Request) -> EmbeddingProvider:
    """Build the embedding provider once per process (model stays lazily loaded)."""
    provider: EmbeddingProvider | None = getattr(request.app.state, "embedding_provider", None)
    if provider is None:
        provider = build_embedding_provider(get_settings(request))
        request.app.state.embedding_provider = provider
    return provider


def get_index_service(request: Request) -> IndexService:
    database = get_database(request)
    return IndexService(
        database,
        get_settings(request),
        get_artifact_store(request),
        get_embedding_provider(request),
    )


def get_llm_provider(request: Request):  # type: ignore[no-untyped-def]
    """Return the configured text provider, or 503 when it is unavailable."""
    provider = getattr(request.app.state, "llm_provider", None)
    if provider is None:
        provider = build_llm_provider(get_settings(request))
        request.app.state.llm_provider = provider
    return provider


def get_reading_service(request: Request) -> ReadingService:
    return ReadingService(
        get_retrieval_service(request), get_llm_provider(request),
        documents=get_document_service(request),
    )


def get_application_runtime(request: Request) -> ApplicationRuntime:
    """Use the worker's assembly rules when describing executable skills."""
    runtime = getattr(request.app.state, "application_runtime", None)
    if runtime is None:
        runtime = build_application_runtime(
            get_settings(request),
            database=get_database(request),
            store=get_artifact_store(request),
            embedding_provider=get_embedding_provider(request),
            llm_provider=getattr(request.app.state, "llm_provider", None),
        )
        request.app.state.application_runtime = runtime
        if runtime.llm is not None:
            request.app.state.llm_provider = runtime.llm
    return runtime


def get_retrieval_service(request: Request) -> RetrievalService:
    database = get_database(request)
    settings = get_settings(request)
    store = get_artifact_store(request)
    provider = get_embedding_provider(request)
    return RetrievalService(
        database,
        settings,
        store,
        provider,
        index_service=IndexService(database, settings, store, provider),
    )


def get_citation_service(request: Request):  # type: ignore[no-untyped-def]
    from paper_assistant.core.errors import CapabilityUnavailableError

    if not get_settings(request).citation_nav_enabled:
        raise CapabilityUnavailableError("citation navigation is disabled")
    service = get_application_runtime(request).citations
    if service is None:
        raise CapabilityUnavailableError("citation navigation is disabled")
    return service

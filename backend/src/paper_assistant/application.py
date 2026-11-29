"""Shared service and skill assembly for the API and durable worker."""

from __future__ import annotations

from dataclasses import dataclass

from paper_assistant.agent.policy import default_capabilities
from paper_assistant.citations.service import CitationService
from paper_assistant.core.config import Settings
from paper_assistant.documents.service import DocumentService
from paper_assistant.infra.artifact_registry import SqlArtifactRegistry
from paper_assistant.infra.database import Database
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.jobs.service import JobService
from paper_assistant.plots.dataset import DatasetService
from paper_assistant.plots.skill import make_figure_renderer
from paper_assistant.providers.factory import build_llm_provider, llm_available
from paper_assistant.providers.protocols import LLMProvider
from paper_assistant.retrieval.embedding import EmbeddingProvider, build_embedding_provider
from paper_assistant.retrieval.index_service import IndexService
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.skills.builtin import build_builtin_registry
from paper_assistant.skills.registry import SkillRegistry


@dataclass(frozen=True)
class ApplicationRuntime:
    database: Database
    store: ArtifactStore
    documents: DocumentService
    index: IndexService
    retrieval: RetrievalService
    llm: LLMProvider | None
    registry: SkillRegistry
    capabilities: frozenset[str]
    citations: CitationService | None = None


def build_application_runtime(
    settings: Settings,
    *,
    database: Database | None = None,
    store: ArtifactStore | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    llm_provider: LLMProvider | None = None,
) -> ApplicationRuntime:
    """Assemble real services; capability grants follow the services we inject.

    Providers can be supplied by the API's process cache or by an offline caller.
    A project still needs a published index before retrieval can return evidence;
    this is a per-request prerequisite, not a process-wide missing capability.
    """
    database = database if database is not None else Database.from_settings(settings)
    store = store if store is not None else ArtifactStore(settings.paths, SqlArtifactRegistry(database))
    embedding = embedding_provider or build_embedding_provider(settings)
    llm = llm_provider
    if llm is None and llm_available(settings):
        llm = build_llm_provider(settings)
    documents = DocumentService(database, settings, store, jobs=JobService(database, settings))
    index = IndexService(database, settings, store, embedding)
    retrieval = RetrievalService(database, settings, store, embedding, index_service=index)
    citations = (CitationService(database, settings, store, documents, retrieval=retrieval)
                 if settings.citation_nav_enabled else None)
    figure = make_figure_renderer(DatasetService(database, store), store)
    registry = build_builtin_registry(
        skills_dir=settings.resolved_skills_dir,
        retrieval=retrieval,
        provider=llm,
        documents=documents,
        figure=figure,
        database=database,
        store=store,
    )
    capabilities = default_capabilities(llm=llm is not None, retrieval=retrieval is not None)
    from paper_assistant.skills.external_resources import register_resource_lookup
    register_resource_lookup(registry, settings.resolved_skills_dir, database, store)
    capabilities.add("resources.lookup")
    if citations is not None:
        from paper_assistant.skills.citations import register_citation_skills
        register_citation_skills(registry, settings.resolved_skills_dir, citations)
        capabilities.add("citation.read")
    if figure is not None:
        capabilities.add("plot.render")
    return ApplicationRuntime(
        database=database, store=store, documents=documents, index=index,
        retrieval=retrieval, llm=llm, registry=registry,
        capabilities=frozenset(capabilities),
        citations=citations,
    )

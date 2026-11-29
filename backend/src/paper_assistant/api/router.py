"""Versioned API router assembly."""

from __future__ import annotations

from fastapi import APIRouter

from paper_assistant.api.routes import (
    citations,
    exports,
    external_resources,
    graph,
    health,
    papers,
    plots,
    projects,
    reader_turns,
    research,
    retrieval,
    runs,
    translations,
)

api_router = APIRouter()
api_router.include_router(external_resources.router)
api_router.include_router(citations.router)
api_router.include_router(health.router)
api_router.include_router(projects.router)
api_router.include_router(papers.router)
api_router.include_router(retrieval.router)
api_router.include_router(research.router)
api_router.include_router(graph.router)
api_router.include_router(plots.router)
api_router.include_router(exports.router)
api_router.include_router(runs.router)
api_router.include_router(reader_turns.router)
api_router.include_router(translations.router)

__all__ = ["api_router"]

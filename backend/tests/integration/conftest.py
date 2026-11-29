"""Shared helpers for integration tests that need documents and an index."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from paper_assistant.documents.ingest import INGEST_OPERATION, make_ingest_handler
from paper_assistant.documents.service import DocumentService
from paper_assistant.jobs.service import JobService
from paper_assistant.retrieval.embedding import FakeEmbeddingProvider
from paper_assistant.retrieval.index_job import INDEX_BUILD_OPERATION, make_index_handler
from paper_assistant.retrieval.index_service import IndexService
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.worker import Worker


@dataclass
class DocumentStack:
    document_service: DocumentService
    worker: Worker
    provider: FakeEmbeddingProvider
    index_service: IndexService
    retrieval: RetrievalService

    def ingest(self, project_id: str, content: bytes, filename: str = "paper.pdf") -> dict:  # type: ignore[type-arg]
        receipt = self.document_service.upload(project_id, content, filename)
        assert self.worker.run_once() is True
        return {
            "paper_id": receipt.paper_id,
            "document_version_id": receipt.document_version_id,
            "ingestion_run_id": receipt.ingestion_run_id,
        }

    def build_index(self, project_id: str, version_ids: list[str], *, publish: bool = True):  # type: ignore[no-untyped-def]
        return self.index_service.build(project_id, version_ids, publish=publish)


@pytest.fixture
def document_stack(client: TestClient) -> Iterator[DocumentStack]:
    app = client.app
    database = app.state.database
    settings = app.state.settings
    store = app.state.artifact_store

    document_service = DocumentService(
        database,
        settings,
        store,
        jobs=JobService(database, settings),
    )
    worker = Worker(database, settings, worker_id="worker-retrieval-test")
    worker.register(INGEST_OPERATION, make_ingest_handler(document_service))
    provider = FakeEmbeddingProvider(dimension=64)
    index_service = IndexService(database, settings, store, provider)
    worker.register(INDEX_BUILD_OPERATION, make_index_handler(index_service, database))
    retrieval = RetrievalService(
        database,
        settings,
        store,
        provider,
        index_service=index_service,
    )
    yield DocumentStack(
        document_service=document_service,
        worker=worker,
        provider=provider,
        index_service=index_service,
        retrieval=retrieval,
    )


@pytest.fixture
def project(client: TestClient) -> str:
    response = client.post("/api/v1/projects", json={"name": "retrieval"})
    assert response.status_code == 201
    return str(response.json()["project_id"])

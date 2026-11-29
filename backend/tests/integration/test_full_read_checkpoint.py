"""Durable full read admissions, checkpoints and continuation receipts."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from paper_assistant.agent.reading_requests import requested_scope
from paper_assistant.agent.request_budget import agent_request_scope
from paper_assistant.infra.models import Run
from paper_assistant.infra.request_ledger import BudgetLedger, RequestScope
from paper_assistant.jobs.service import JobService
from paper_assistant.research.reading import ReadingOptions, ReadingService
from paper_assistant.schemas.runs import CreateRunRequest
from tests.unit.test_full_document_read import Reader, document


def test_document_mode_admission_and_quick_scope_compatibility():
    def req(scope, **other):
        return requested_scope(
            CreateRunRequest(
                task_type="deep_read", message="精读", options={"scope": scope, **other}
            )
        )

    assert req({"kind": "document"}).reading_mode == "full_document"
    assert (
        req({"kind": "pages", "start_page_index": 0, "end_page_index": 0}).reading_mode == "quick"
    )
    assert req({"kind": "document"}, reading_mode="quick").reading_mode == "quick"
    from paper_assistant.core.errors import ValidationFailedError

    with pytest.raises(ValidationFailedError):
        req({"kind": "document"}, max_llm_calls=81)


def test_restart_skips_paid_batches_and_continuation_is_consumed_once(
    database, project_id, settings
):
    from paper_assistant.research.full_read import plan_document
    from paper_assistant.research.full_read_store import (
        FullReadStore,
        continue_reading,
        full_read_progress,
        install_checkpoint,
    )

    doc = document(*[(f"{i + 1}. Section", True) for i in range(5)])
    jobs = JobService(database, settings)
    run = jobs.submit(
        project_id=project_id,
        operation="agent.run",
        task_type="deep_read",
        payload={
            "_reading_request": {"reading_mode": "full_document", "scope": {"kind": "document"}},
            "paper_ids": ["p"],
        },
    )
    with database.session() as s:
        install_checkpoint(s, run.run_id, "p", plan_document(doc), 3)
    ledger = BudgetLedger(database)
    planner = RequestScope(run.run_id, project_id, "planner")
    step = RequestScope(run.run_id, project_id, "step", "deep_read", 1)
    ledger.declare(planner, run_limit=3)
    cp = FullReadStore(database, run.run_id, project_id)
    options = ReadingOptions(reading_mode="full_document")
    p = Reader(crash_after=1)
    with pytest.raises(KeyboardInterrupt), agent_request_scope(ledger, step, step_limit=3):
        ReadingService(None, p).deep_read("p", doc, options=options, checkpoint=cp)
    p = Reader()
    with agent_request_scope(ledger, step, step_limit=3):
        result = ReadingService(None, p).deep_read("p", doc, options=options, checkpoint=cp)
    assert len(p.calls) == 1 and result.coverage_details.calls_used == 2
    assert "2. Section" in p.prompts[0] and result.coverage_details.completed_batches == 2
    assert not result.synthesis_completed
    with database.session() as s:
        row = s.get(Run, run.run_id)
        row.status = "partial"
        token = full_read_progress(s, row).continuation_token

    def click():
        return continue_reading(database, run.run_id, token)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(x.run_id == run.run_id for x in pool.map(lambda _: click(), range(2)))
    assert ledger.limits(planner).run_limit == 82  # one unused synthesis slot is not charged twice.
    p = Reader()
    with agent_request_scope(
        ledger, RequestScope(run.run_id, project_id, "step", "deep_read_1", 1), step_limit=80
    ):
        result = ReadingService(None, p).deep_read("p", doc, options=options, checkpoint=cp)
    assert result.coverage_details.completed_batches == 5 and result.synthesis_completed
    assert len(p.calls) == 4 and result.coverage_details.calls_used == 6
    assert (
        result.usage["requests_occupied"]
        == result.usage["llm_calls"]
        == result.usage["requests_returned"]
        == 6
    )
    assert all("1. Section" not in prompt and "2. Section" not in prompt for prompt in p.prompts)


def test_full_read_through_api_worker_partial_continue_and_version_lookup(
    client, document_stack, project
):
    from paper_assistant.agent.planner import DeterministicPlanner
    from paper_assistant.agent.runner import AgentRunner
    from paper_assistant.agent.worker_handler import AGENT_OPERATION, make_agent_handler
    from paper_assistant.providers.fake import FakeLLMProvider, Fixture
    from paper_assistant.worker import Worker
    from tests.fixtures import pdf_factory

    client.app.state.llm_provider = FakeLLMProvider([])
    paper = document_stack.ingest(project, pdf_factory.simple_two_page_pdf())
    endpoint = f"/api/v1/projects/{project}/agent-runs"
    body = {
        "task_type": "deep_read",
        "message": "精读全文",
        "paper_ids": [paper["paper_id"]],
        "options": {
            "scope": {"kind": "document"},
            "document_version_id": paper["document_version_id"],
            "max_llm_calls": 1,
        },
    }
    resp = client.post(endpoint, json=body, headers={"Idempotency-Key": "full-real"})
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    url = f"/api/v1/runs/{run_id}"

    def status():
        response = client.get(url + "/reading-progress")
        assert response.status_code == 200, response.text
        return response.json()

    before = status()
    latest = client.get(
        f"/api/v1/projects/{project}/papers/{paper['paper_id']}/reading-progress",
        params={"document_version_id": paper["document_version_id"]},
    ).json()
    assert latest["run_id"] == run_id and before["coverage_details"]["calls_used"] == 0
    runtime = client.app.state.application_runtime
    app = client.app
    runner = AgentRunner(
        app.state.database,
        app.state.settings,
        registry=runtime.registry,
        planner=DeterministicPlanner([]),
        provider=runtime.llm,
        documents=runtime.documents,
        retrieval=runtime.retrieval,
        store=app.state.artifact_store,
        capabilities=set(runtime.capabilities),
    )
    worker = Worker(app.state.database, app.state.settings, worker_id="full-api")
    worker.register(AGENT_OPERATION, make_agent_handler(runner))
    assert worker.run_once()
    paused = status()
    assert paused["can_continue"] and paused["status"] == "partial", client.get(url).json()
    receipt = {"continuation_token": paused["continuation_token"]}
    for _ in range(2):
        assert client.post(url + "/continue-reading", json=receipt).status_code == 202
    for _ in range(before["coverage_details"]["total_batches"]):
        runtime.llm.push(
            Fixture(payload={"findings": [{"text": "作者描述了方法。", "sources": ["E1"]}]})
        )
    runtime.llm.push(
        Fixture(
            payload={
                "findings": [
                    {"text": "作者描述了方法。", "sources": ["F1"], "category": "method_components"}
                ]
            }
        )
    )
    assert worker.run_once()
    after = status()
    assert after["status"] == "succeeded", client.get(url).json()
    assert after["coverage_details"]["synthesis_status"] == "completed"
    assert client.get(url + "/steps/deep_read_1").json()["result"]["synthesis_completed"]
    assert not worker.run_once()


def test_cancelled_after_synthesis_recovers_paid_result_without_grant(
    database, project_id, settings
):
    from paper_assistant.research.full_read import plan_document
    from paper_assistant.research.full_read_store import (
        FullReadStore,
        continue_reading,
        full_read_progress,
        install_checkpoint,
    )

    doc = document(("1. Method", True), ("A method.", False))
    run = JobService(database, settings).submit(
        project_id=project_id,
        operation="agent.run",
        task_type="deep_read",
        payload={
            "_reading_request": {"reading_mode": "full_document", "scope": {"kind": "document"}},
            "paper_ids": ["p"],
        },
    )
    with database.session() as s:
        install_checkpoint(s, run.run_id, "p", plan_document(doc), 2)
    ledger = BudgetLedger(database)
    planner = RequestScope(run.run_id, project_id, "planner")
    ledger.declare(planner, run_limit=2)
    cp = FullReadStore(database, run.run_id, project_id)
    with agent_request_scope(
        ledger, RequestScope(run.run_id, project_id, "step", "deep_read", 1), step_limit=2
    ):
        assert (
            ReadingService(None, Reader())
            .deep_read(
                "p", doc, options=ReadingOptions(reading_mode="full_document"), checkpoint=cp
            )
            .synthesis_completed
        )
    with database.session() as s:
        row = s.get(Run, run.run_id)
        row.status = "cancelled"
        token = full_read_progress(s, row).continuation_token
    assert token
    continue_reading(database, run.run_id, token)
    assert ledger.limits(planner).run_limit == 2
    p = Reader()
    with agent_request_scope(
        ledger, RequestScope(run.run_id, project_id, "step", "deep_read_1", 1), step_limit=0
    ):
        assert (
            ReadingService(None, p)
            .deep_read(
                "p", doc, options=ReadingOptions(reading_mode="full_document"), checkpoint=cp
            )
            .synthesis_completed
        )
    assert not p.calls


def test_reading_tables_is_version_bound_and_does_not_mutate_a_terminal_result(
    client, document_stack, project, monkeypatch
):
    from paper_assistant.providers.fake import FakeLLMProvider
    from paper_assistant.research.table_sources import _page_anchor
    from tests.fixtures import pdf_factory

    client.app.state.llm_provider = FakeLLMProvider([])
    paper = document_stack.ingest(project, pdf_factory.simple_two_page_pdf())
    response = client.post(
        f"/api/v1/projects/{project}/agent-runs",
        json={
            "task_type": "deep_read",
            "message": "精读全文",
            "paper_ids": [paper["paper_id"]],
            "options": {
                "scope": {"kind": "document"},
                "document_version_id": paper["document_version_id"],
            },
        },
    )
    rid = response.json()["run_id"]
    calls = []

    def original(docs, parsed, paper_id):
        calls.append((parsed.document_version_id, paper_id))
        return [_page_anchor(paper_id, parsed.document_version_id, 0, "Table A", "Table A")]

    monkeypatch.setattr("paper_assistant.research.table_sources.original_table_sources", original)
    details = client.get(f"/api/v1/runs/{rid}/reading-tables")
    assert details.status_code == 200, details.text
    assert (
        details.json()["run_id"] == rid
        and details.json()["evidence"][0]["support_status"] == "unverified"
    )
    assert calls == [(paper["document_version_id"], paper["paper_id"])]
    assert (
        client.get(f"/api/v1/runs/{rid}/reading-progress").json()["coverage_details"]["calls_used"]
        == 0
    )


def test_full_read_cancel_marks_interrupted_step_in_same_queue_transaction(
    database, settings, project_id, clock
):
    from paper_assistant.agent.step_repository import StepRepository
    from paper_assistant.jobs.queue import Queue
    from paper_assistant.research.full_read import plan_document
    from paper_assistant.research.full_read_store import install_checkpoint

    run = JobService(database, settings).submit(
        project_id=project_id,
        operation="agent.run",
        task_type="deep_read",
        payload={
            "_reading_request": {"reading_mode": "full_document", "scope": {"kind": "document"}},
            "paper_ids": ["p"],
        },
    )
    with database.session() as session:
        install_checkpoint(
            session, run.run_id, "p", plan_document(document(("A result.", False))), 80
        )
    queue = Queue(database)
    lease = queue.claim("w", clock.now())
    repo = StepRepository(database)
    repo.begin(
        run_id=run.run_id,
        project_id=project_id,
        step_id="deep_read",
        attempt=1,
        skill_id="paper.deep_read",
        skill_version="1",
        args_hash="abc",
        input_payload={},
    )
    assert queue.cancel(lease, clock.now())
    assert repo.latest_for_step(run.run_id, "deep_read").status == "cancelled"

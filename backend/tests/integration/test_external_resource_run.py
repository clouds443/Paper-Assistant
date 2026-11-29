"""Verify reader submissions through the actual queue, agent and durable step store."""

import pytest

from paper_assistant.__main__ import build_worker
from paper_assistant.application import build_application_runtime
from paper_assistant.infra.models import Paper
from paper_assistant.providers.fake import FakeLLMProvider
from tests.fixtures import pdf_factory


@pytest.fixture
def resource_paper(client, project, document_stack):
    pdf = pdf_factory.build_pdf(
        [
            pdf_factory.PdfPageSpec(
                lines=[
                    pdf_factory.PdfTextLine(
                        72, 720, "Our code is available at https://github.com/example/robot."
                    ),
                    pdf_factory.PdfTextLine(
                        72, 600, "We trained using https://github.com/example/dependency."
                    ),
                    pdf_factory.PdfTextLine(72, 480, "References"),
                    pdf_factory.PdfTextLine(
                        72, 360, "[1] Other software https://github.com/example/other."
                    ),
                ]
            )
        ]
    )
    ids = document_stack.ingest(project, pdf)
    with client.app.state.database.session() as session:
        session.get(Paper, ids["paper_id"]).title = "Robot Study"
    base = f"/api/v1/projects/{project}/papers/{ids['paper_id']}/external-resources"
    return base, {"document_version_id": ids["document_version_id"]}


def test_resource_confirmation_and_worker(client, project, resource_paper, monkeypatch):
    base, version = resource_paper
    assert client.get(base + "/latest", params=version).status_code == 404
    preview = client.get(base + "/preview", params=version)
    assert preview.status_code == 200, preview.text
    assert preview.json()["requires_confirmation"] is True
    assert "https://github.com/example/robot" in preview.json()["source_urls"]
    req = {**version, "preview_token": preview.json()["preview_token"]}
    assert client.post(base, json=req).status_code == 422
    assert client.post(base, json={**req, "public_url": "http://127.0.0.1"}).status_code == 422
    assert (
        client.post(
            base, json={**req, "confirm_public_metadata": True, "selected_text": "private"}
        ).status_code
        == 422
    )
    req["confirm_public_metadata"] = True
    key = {"Idempotency-Key": "resource-lookup"}
    submitted = client.post(base, json=req, headers=key)
    assert submitted.status_code == 202, submitted.text
    rid = submitted.json()["run_id"]
    assert client.post(base, json=req, headers=key).json()["run_id"] == rid
    assert (
        client.post(
            base, json={**req, "public_url": "https://arxiv.org/abs/2401.12345"}, headers=key
        ).status_code
        == 409
    )
    received = []

    def lookup(paper, links, *, cancelled, progress, started, checkpoint):
        assert not cancelled()
        received.append((paper, links))
        call = {
            "channel": "github",
            "action": "search",
            "status": "ok",
            "at": "2026-01-01T00:00:00Z",
            "elapsed_ms": 1,
        }
        progress(call)
        return {
            "status": "completed",
            "verdict": "not_found",
            "candidates": [],
            "calls": [call],
            "warnings": [],
            "checked_at": call["at"],
            "availability": {"code": "unknown", "weights": "unknown", "data": "unknown"},
        }

    monkeypatch.setattr("paper_assistant.external_resources.lookup_resources", lookup)
    runtime = client.app.state.application_runtime
    with runtime.database.session() as session:
        session.get(Paper, preview.json()["paper_id"]).title = "Changed after consent"
    assert build_worker(client.app.state.settings, runtime=runtime).run_once()
    exact = client.get(base + "/runs/" + rid, params=version).json()
    assert exact["status"] == "succeeded", client.get("/api/v1/runs/" + rid).json()
    assert exact["result"]["verdict"] == "not_found"
    artifact_id = client.get("/api/v1/runs/" + rid).json()["artifact_ids"][0]
    file = client.get(f"/api/v1/projects/{project}/artifacts/{artifact_id}")
    assert file.status_code == 200 and file.json()["result"] == exact["result"]
    assert exact["progress"][0]["channel"] == "github"
    assert client.get(base + "/latest", params=version).json() == exact
    assert (
        client.get(base + "/runs/" + rid, params={"document_version_id": "wrong"}).status_code
        == 404
    )
    assert len(received) == 1 and received[0][0].title == "Robot Study"
    links = {item.url: item.is_reference for item in received[0][1]}
    assert links == {
        "https://github.com/example/robot": False,
        "https://github.com/example/dependency": True,
        "https://github.com/example/other": True,
    }
    assert client.get("/api/v1/runs/" + rid).json()["usage"]["llm_calls"] == 0
    row = client.get(
        f"/api/v1/projects/{project}/task-center", params={"task_type": "paper.resources.lookup"}
    ).json()["history"][0]
    assert row["action"]["kind"] == "resources" and row["action"]["run_id"] == rid


def test_only_explicit_admission_can_run_and_cancel(client, project, resource_paper):
    base, version = resource_paper
    forged = {
        "task_type": "paper.resources.lookup",
        "message": "untrusted options",
        "options": {"_external_resources": {}},
    }
    for suffix in ("runs", "agent-runs"):
        assert client.post(f"/api/v1/projects/{project}/" + suffix, json=forged).status_code == 422
    preview = client.get(base + "/preview", params=version).json()
    rid = client.post(
        base,
        json={
            **version,
            "public_url": "https://arxiv.org/abs/2401.12345",
            "preview_token": preview["preview_token"],
        },
    ).json()["run_id"]
    assert client.post("/api/v1/runs/" + rid + "/cancel").status_code == 202
    worker = build_worker(client.app.state.settings, runtime=client.app.state.application_runtime)
    worker.run_once()
    exact = client.get(base + "/runs/" + rid, params=version).json()
    assert exact["status"] == "cancelled" and exact["result"] is None and exact["progress"] == []


def test_ordinary_reader_question_dispatches_no_external_call(
    client, project, resource_paper, monkeypatch
):
    app = client.app.state
    app.application_runtime = build_application_runtime(
        app.settings,
        database=app.database,
        store=app.artifact_store,
        llm_provider=FakeLLMProvider([]),
    )
    base, version = resource_paper
    paper = client.get(base + "/preview", params=version).json()["paper_id"]
    called = []
    monkeypatch.setattr(
        "paper_assistant.external_resources.lookup_resources",
        lambda *args, **kwargs: called.append(True),
    )
    submitted = client.post(
        f"/api/v1/projects/{project}/agent-runs",
        json={
            "task_type": "research.question",
            "message": "表三的 80% 来自什么实验？",
            "paper_ids": [paper],
            "options": {
                "reader_turn": {"mode": "quick"},
                "research_context": {"paper_id": paper, **version, "page_index": 0},
            },
        },
    )
    assert submitted.status_code == 202, submitted.text
    worker = build_worker(client.app.state.settings, runtime=client.app.state.application_runtime)
    assert worker.run_once()
    run = client.get("/api/v1/runs/" + submitted.json()["run_id"]).json()
    assert [s["skill_id"] for s in run["plan"]["steps"]] == ["paper.grounded_qa"]
    assert called == []


def test_public_project_url_alone_does_not_send_other_manuscript_links(client, resource_paper):
    from paper_assistant.agent.input_protocol import snapshot_of
    from paper_assistant.infra.models import Run

    base, version = resource_paper
    preview = client.get(base + "/preview", params=version).json()
    supplied = "https://github.com/example/independent"
    result = client.post(
        base, json={**version, "preview_token": preview["preview_token"], "public_url": supplied}
    )
    assert result.status_code == 202
    with client.app.state.database.session() as session:
        grant = snapshot_of(session.get(Run, result.json()["run_id"]))["_resource_request"]
    assert grant["metadata"]["title"] == "" and grant["metadata"]["authors"] == []
    assert grant["links"] == [{"url": supplied, "is_reference": False, "user_provided": True}]


def test_cancelled_running_lookup_keeps_verified_checkpoint(client, resource_paper, monkeypatch):
    base, version = resource_paper
    preview = client.get(base + "/preview", params=version).json()
    run = client.post(
        base,
        json={
            **version,
            "confirm_public_metadata": True,
            "preview_token": preview["preview_token"],
        },
    ).json()["run_id"]
    url = base + "/runs/" + run

    def lookup(paper, links, *, cancelled, progress, started, checkpoint):
        call = {
            "channel": "github",
            "action": "read",
            "target": "https://github.com/example/robot",
            "at": "2026-01-01T00:00:00Z",
            "status": "started",
        }
        started(call)
        assert client.get(url, params=version).json()["progress"] == [call]
        done = {**call, "status": "ok", "elapsed_ms": 1}
        progress(done)
        result = {
            "status": "partial",
            "verdict": "official",
            "availability": {"code": "confirmed"},
            "candidates": [{"url": call["target"]}],
            "calls": [done],
            "warnings": [],
            "checked_at": call["at"],
        }
        checkpoint(result)
        assert client.post("/api/v1/runs/" + run + "/cancel").status_code == 202
        assert cancelled()
        return {**result, "status": "cancelled"}

    monkeypatch.setattr("paper_assistant.external_resources.lookup_resources", lookup)
    worker = build_worker(client.app.state.settings, runtime=client.app.state.application_runtime)
    assert worker.run_once()
    exact = client.get(url, params=version).json()
    assert exact["status"] == exact["result"]["status"] == "cancelled"
    assert exact["result"]["candidates"][0]["url"] == "https://github.com/example/robot"
    assert len(exact["progress"]) == len(exact["result"]["calls"]) == 1
    assert client.get(base + "/latest", params=version).json() == exact


def test_cover_project_links_and_publisher_imprint(client, project, document_stack):
    """Exercise a byline link, an author code label, a dependency and a publisher footer."""
    lines = [
        "A Model for Control",
        "Coastal Fields",
        "Alice Shore, Ben Reed https://coastalfields.org/project/tide",
        "Abstract",
        "We study mobile robots. Code - https://github.com/example/tidal",
        "We use code from https://github.com/example/baseline",
        "2024 IEEE Example Conference | DOI: 10.1234/COAST.2024.12345",
    ]
    ids = document_stack.ingest(
        project,
        pdf_factory.build_pdf(
            [
                pdf_factory.PdfPageSpec(
                    lines=[
                        pdf_factory.PdfTextLine(40, 740 - i * 72, t) for i, t in enumerate(lines)
                    ]
                )
            ]
        ),
    )
    response = client.get(
        f"/api/v1/projects/{project}/papers/{ids['paper_id']}/external-resources/preview",
        params={"document_version_id": ids["document_version_id"]},
    )
    assert response.status_code == 200
    preview = response.json()
    assert set(preview["source_urls"]) == {
        "https://github.com/example/tidal",
        "https://coastalfields.org/project/tide",
    }
    assert preview["doi"] == "10.1234/COAST.2024.12345"
    assert preview["requires_confirmation"] is False

"""Citations must survive real ingestion and resolve to the right project/version."""
from __future__ import annotations

import json

import pytest

from paper_assistant.core.errors import ConflictError, NotFoundError
from paper_assistant.core.time import utcnow
from paper_assistant.infra.models import Paper
from tests.fixtures.pdf_factory import PdfPageSpec, PdfTextLine, build_pdf


def paper_pdf(title: str, *lines: str) -> bytes:
    return build_pdf([PdfPageSpec(lines=[
        PdfTextLine(60, 745, title, 17),
        *(PdfTextLine(60, 700-i*24, text, 13 if text == "References" else 11)
          for i, text in enumerate(lines)),
    ])])


@pytest.fixture
def citation_service(document_stack, client):
    from paper_assistant.citations.service import CitationService
    app = client.app
    return CitationService(app.state.database, app.state.settings,
                           app.state.artifact_store, document_stack.document_service)


@pytest.fixture
def source(document_stack, project):
    return document_stack.ingest(project, paper_pdf(
        "Source Navigation", "We build on robust navigation [1,99].",
        "A different comparison uses [1].", "References",
        '[1] J. Smith, "Reliable Robot Navigation," Robotics, 2020.',
        "doi:10.1234/robot.navigation",
    ), "Source Navigation.pdf")


def add_target(document_stack, project, client):
    target = document_stack.ingest(project, paper_pdf(
        "Reliable Robot Navigation", "1 Method",
        "Our robust navigation method uses failure aversion and careful planning.",
        "2 Experiments", "The navigation method avoids collisions.",
    ), "Reliable Robot Navigation.pdf")
    with client.app.state.database.session() as session:
        paper = session.get(Paper, target["paper_id"])
        paper.authors_json = json.dumps(["J. Smith"])
        paper.year = 2020
        paper.doi = "10.1234/robot.navigation"
    return target


def test_real_ingestion_to_snapshot_and_exact_context(citation_service, source, project):
    snapshot = citation_service.build(project, source["paper_id"], source["document_version_id"])
    page = citation_service.get_page(project, source["paper_id"],
                                    source["document_version_id"], page_index=0)
    assert page.snapshot_id == snapshot.id
    assert len(page.mentions) == 2
    detail = citation_service.get_detail(project, page.mentions[0].id)
    assert detail.source.document_version_id == source["document_version_id"]
    assert len(detail.links) == 2
    assert detail.links[0].reference.doi == "10.1234/robot.navigation"
    assert detail.links[1].link.mapping_status == "unresolved"
    assert detail.links[0].match.match_status == "not_found"
    assert detail.mention.context_spans[0].quote == "We build on robust navigation [1,99]."


def test_later_import_is_matched_and_deleted_target_is_revoked(
    citation_service, source, project, document_stack, client,
):
    citation_service.build(project, source["paper_id"], source["document_version_id"])
    page = citation_service.get_page(project, source["paper_id"],
                                    source["document_version_id"], page_index=0)
    mention_id = page.mentions[0].id
    assert citation_service.get_detail(project, mention_id).links[0].match.match_status == "not_found"
    target = add_target(document_stack, project, client)
    detail = citation_service.get_detail(project, mention_id)
    assert detail.links[0].match.target_paper_id == target["paper_id"]
    assert detail.links[0].match.match_method == "doi"
    with client.app.state.database.session() as session:
        session.get(Paper, target["paper_id"]).deleted_at = utcnow()
    refreshed = citation_service.get_detail(project, mention_id)
    assert refreshed.links[0].match.target_paper_id is None
    assert refreshed.links[0].match.match_status == "not_found"


def test_snapshot_build_is_idempotent_and_old_snapshot_is_readable(
    citation_service, source, project,
):
    first = citation_service.build(project, source["paper_id"], source["document_version_id"])
    same = citation_service.build(project, source["paper_id"], source["document_version_id"])
    assert same.id == first.id
    rebuilt = citation_service.build(
        project, source["paper_id"], source["document_version_id"], force=True)
    assert rebuilt.id != first.id
    old = citation_service.get_page(project, source["paper_id"], source["document_version_id"],
                                    page_index=0, snapshot_id=first.id)
    assert old.snapshot_id == first.id
    assert len(old.mentions) == 2


def test_cross_project_and_wrong_version_are_rejected(citation_service, source, project, client):
    citation_service.build(project, source["paper_id"], source["document_version_id"])
    page = citation_service.get_page(project, source["paper_id"],
                                    source["document_version_id"], page_index=0)
    other = client.post("/api/v1/projects", json={"name": "other"}).json()["project_id"]
    with pytest.raises(NotFoundError):
        citation_service.get_detail(other, page.mentions[0].id)
    with pytest.raises(NotFoundError):
        citation_service.get_page(project, source["paper_id"], "wrong", page_index=0)


def test_manual_match_revision_and_cross_project_candidate(
    citation_service, source, project, document_stack, client,
):
    citation_service.build(project, source["paper_id"], source["document_version_id"])
    page = citation_service.get_page(project, source["paper_id"],
                                    source["document_version_id"], page_index=0)
    detail = citation_service.get_detail(project, page.mentions[0].id)
    ref_id = detail.links[0].reference.id
    target = add_target(document_stack, project, client)
    original = citation_service.get_detail(project, page.mentions[0].id).links[0].match
    updated = citation_service.correct_match(project, ref_id, target["paper_id"],
                                             decision="confirm", revision=original.revision)
    assert updated.match_method == "manual"
    with pytest.raises(ConflictError):
        citation_service.correct_match(project, ref_id, None,
                                       decision="clear", revision=original.revision)


def test_api_missing_snapshot_is_explicit_not_an_empty_success(client, source, project):
    response = client.get(
        f"/api/v1/projects/{project}/papers/{source['paper_id']}/citations",
        params={"version_id": source["document_version_id"], "page_index": 0},
    )
    assert response.status_code == 200
    assert response.json()["snapshot_status"] == "not_ready"
    assert response.json()["snapshot_id"] is None


def test_api_marker_detail_and_bibliography(citation_service, source, project, client):
    snapshot = citation_service.build(project, source["paper_id"], source["document_version_id"])
    response = client.get(
        f"/api/v1/projects/{project}/papers/{source['paper_id']}/citations",
        params={"version_id": source["document_version_id"], "page_index": 0},
    )
    assert response.status_code == 200
    mention = response.json()["mentions"][0]
    detail = client.get(f"/api/v1/projects/{project}/citation-mentions/{mention['id']}",
                        params={"snapshot_id": snapshot.id})
    assert detail.status_code == 200
    assert detail.json()["source"]["id"] == snapshot.id
    refs = client.get(f"/api/v1/projects/{project}/papers/{source['paper_id']}/references",
                      params={"version_id": source["document_version_id"]})
    assert refs.status_code == 200
    assert refs.json()["items"][0]["label"] == "1"


def test_network_aggregates_occurrences_and_retains_external_references(
    citation_service, source, project, document_stack, client,
):
    citation_service.build(project, source["paper_id"], source["document_version_id"])
    network = citation_service.network(project, paper_id=source["paper_id"])
    external = next(node for node in network.nodes if node.reference_entry_id)
    assert external.title == "Reliable Robot Navigation"
    assert external.authors and external.year == 2020
    assert any(node.title == "引用 [99] · 书目待核对" for node in network.nodes)
    external_edge = next(edge for edge in network.edges if edge.target == external.id)
    entry = external_edge.bibliography[external.reference_entry_id]
    assert entry.label == "1" and "doi:10.1234/robot.navigation" in entry.raw_text
    assert entry.mention_ids == external_edge.mention_ids
    target = add_target(document_stack, project, client)
    network = citation_service.network(project, paper_id=source["paper_id"])
    assert any(node.paper_id == target["paper_id"] for node in network.nodes)
    edge = next(edge for edge in network.edges if edge.target == target["paper_id"])
    assert edge.count == 2
    assert len(edge.mention_ids) == 2
    assert edge.bibliography == external_edge.bibliography


def test_network_keeps_raw_bibliography_when_a_snapshot_has_no_title(citation_service, document_stack, project):
    raw = "[1] A. Lee. 2020."
    source = document_stack.ingest(project, paper_pdf(
        "Source paper", "The study [1] reports this effect.", "References", raw), "Source paper.pdf")
    snapshot = citation_service.build(project, source["paper_id"], source["document_version_id"])
    entry = citation_service.repository.references(snapshot.id)[0]
    assert entry.title is None
    graph = citation_service.network(project, paper_id=source["paper_id"])
    node = next(node for node in graph.nodes if node.reference_entry_id == entry.id)
    assert node.title == "题名待核对"
    edge = next(edge for edge in graph.edges if edge.target == node.id)
    assert edge.bibliography[entry.id].raw_text == raw


def test_explicit_index_job_runs_through_formal_worker(client, source, project):
    from paper_assistant.__main__ import build_worker
    response = client.post(
        f"/api/v1/projects/{project}/papers/{source['paper_id']}/citation-index",
        json={"version_id": source["document_version_id"]},
    )
    assert response.status_code == 202
    worker = build_worker(client.app.state.settings)
    assert worker.run_once()
    run = client.get(f"/api/v1/runs/{response.json()['run_id']}")
    assert run.json()["status"] in {"succeeded", "partial"}


def test_clearing_manual_match_can_rematch_without_invalid_revision(
    citation_service, source, project, document_stack, client,
):
    citation_service.build(project, source["paper_id"], source["document_version_id"])
    target = add_target(document_stack, project, client)
    page = citation_service.get_page(project, source["paper_id"],
                                    source["document_version_id"], page_index=0)
    link = citation_service.get_detail(project, page.mentions[0].id).links[0]
    confirmed = citation_service.correct_match(project, link.reference.id, target["paper_id"],
                                               decision="confirm", revision=link.match.revision)
    cleared = citation_service.correct_match(project, link.reference.id, None,
                                             decision="clear", revision=confirmed.revision)
    assert cleared.library_revision >= 0
    refreshed = citation_service.get_detail(project, page.mentions[0].id)
    assert refreshed.links[0].match.target_paper_id == target["paper_id"]


def test_formal_ingestion_publishes_citations_without_manual_index_step(client, project):
    from paper_assistant.__main__ import build_worker
    receipt = client.post(f"/api/v1/projects/{project}/papers", files={
        "file": ("Auto.pdf", paper_pdf(
            "Automatic Citation Index", "Prior work [1] is relevant.", "References",
            "[1] J. Smith. Reliable Robot Navigation. 2020.",
        ), "application/pdf"),
    }).json()
    assert build_worker(client.app.state.settings).run_once()
    page = client.get(
        f"/api/v1/projects/{project}/papers/{receipt['paper_id']}/citations",
        params={"version_id": receipt["document_version_id"], "page_index": 0},
    ).json()
    assert page["snapshot_id"] is not None
    assert page["snapshot_status"] in {"ready", "partial"}
    assert len(page["mentions"]) == 1


def test_pinned_network_does_not_use_new_active_extraction(citation_service, source, project):
    first = citation_service.build(project, source["paper_id"], source["document_version_id"])
    old_page = citation_service.get_page(
        project, source["paper_id"], source["document_version_id"],
        page_index=0, snapshot_id=first.id)
    citation_service.build(project, source["paper_id"], source["document_version_id"], force=True)
    network = citation_service.network(project, paper_id=source["paper_id"],
        pinned_snapshots={source["paper_id"]: first})
    actual = {mention_id for edge in network.edges for mention_id in edge.mention_ids}
    assert actual == {mention.id for mention in old_page.mentions}

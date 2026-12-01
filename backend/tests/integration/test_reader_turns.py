"""Reader conversations use the standard worker, a temporary database and a fixture provider."""

import json
import re

import pytest

from paper_assistant.__main__ import build_worker
from paper_assistant.agent.input_protocol import snapshot_of
from paper_assistant.application import build_application_runtime
from paper_assistant.documents.parser import PdfParser
from paper_assistant.infra.models import Run
from paper_assistant.jobs.events import EventRepository
from paper_assistant.providers.fake import FakeLLMProvider, Fixture
from paper_assistant.providers.protocols import AuthError
from paper_assistant.skills.runner import SkillContext
from tests.fixtures.pdf_factory import simple_two_page_pdf, two_column_pdf


class AccuracyFixtureProvider(FakeLLMProvider):
    """Look up this test sentence's per-request alias from the actual prompt."""

    def generate_structured(self, messages, output_schema, *, budget, schema_name=None):
        if schema_name == "ReaderCompactAnswer":
            evidence = messages[-1].content.split("\n\nEvidence:\n", 1)[1]
            items = re.findall(r"^\[(E\d+)\] page=\d+\n(.+?)(?=^\[E\d+\] page=|\Z)", evidence, re.M | re.S)
            alias = next(key for key, quote in items if "91.2" in quote)
            for claim in self._fixtures[0].payload.get("claims", []):
                claim["refs"] = [alias]
        return super().generate_structured(messages, output_schema, budget=budget, schema_name=schema_name)


@pytest.fixture
def location(project, document_stack):
    doc = document_stack.ingest(project, simple_two_page_pdf())
    return {k: doc[k] for k in ("paper_id", "document_version_id")} | {"page_index": 1}


def submit(client, project, location, message, *, previous=None, mode="quick", key=None):
    turn = {"mode": mode}
    if previous is not None:
        turn["previous_run_id"] = previous
    return client.post(
        f"/api/v1/projects/{project}/agent-runs",
        headers={"Idempotency-Key": key} if key else {},
        json={
            "task_type": "research.question",
            "message": message,
            "paper_ids": [location["paper_id"]],
            "options": {"research_context": location, "reader_turn": turn},
        },
    )


def snapshot(client, rid):
    with client.app.state.database.session() as session:
        return snapshot_of(session.get(Run, rid))["_research_context"]


def submitted_id(response):
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def test_reader_turn_link_requires_the_frozen_scope_and_never_creates_runs(client, project, location):
    from sqlalchemy import func, select

    from paper_assistant.infra.models import DocumentVersion

    rid = submitted_id(submit(client, project, location, "A saved question"))
    paper, version = location["paper_id"], location["document_version_id"]

    def read(p=project, doc=paper, v=version, run=rid):
        return client.get(f"/api/v1/projects/{p}/papers/{doc}/versions/{v}/reader-turns/{run}")

    db = client.app.state.database
    with db.session() as session:
        count = session.scalar(select(func.count()).select_from(Run))
    for _ in range(2):
        res = read()
        assert res.status_code == 200, res.text
        assert res.json() == {
            "run_id": rid, "project_id": project, "paper_id": paper, "document_version_id": version,
            "question": "A saved question", "mode": "quick", "page_index": 1,
            "status": "queued", "error_code": None,
        }
    for response in (read(p="unrelated"), read(doc="other"), read(v="old"), read(run="wrong")):
        assert response.status_code == 404
        assert "A saved question" not in response.text
    with db.session() as session:
        session.get(DocumentVersion, version).status = "deleted"
    assert read().status_code == 404
    with db.session() as session:
        assert count == session.scalar(select(func.count()).select_from(Run))


def test_reader_turn_link_rejects_missing_frozen_receipt(client, project, location):
    rid = submitted_id(submit(client, project, location, "original"))
    with client.app.state.database.session() as session:
        row = session.get(Run, rid)
        accepted = snapshot_of(row)
        accepted["_research_context"].pop("reader_turn")
        row.input_snapshot_json = json.dumps(accepted)
    base = f"/api/v1/projects/{project}/papers/{location['paper_id']}/versions/{location['document_version_id']}"
    assert client.get(f"{base}/reader-turns/{rid}").status_code == 404


@pytest.mark.parametrize("child_mode", ["quick", "research"])
def test_standard_worker_retrieves_the_antecedent_and_validates_actual_sources(
    client,
    project,
    location,
    document_stack,
    monkeypatch,
    child_mode,
):
    app = client.app.state
    provider = AccuracyFixtureProvider([])
    runtime = build_application_runtime(
        app.settings,
        database=app.database,
        store=app.artifact_store,
        llm_provider=provider,
        embedding_provider=document_stack.provider,
    )
    if child_mode == "research":
        distractor = document_stack.ingest(project, two_column_pdf())
        document_stack.build_index(
            project, [location["document_version_id"], distractor["document_version_id"]]
        )
    app.application_runtime = runtime
    worker = build_worker(app.settings, runtime=runtime)
    queries = []
    search = runtime.retrieval.search

    def observe_search(query, **kwargs):
        queries.append((query, kwargs))
        return search(query, **kwargs)

    monkeypatch.setattr(runtime.retrieval, "search", observe_search)
    original = "What does the ZX experiment report?"
    question = "What about its limitations?"
    gap = "Missing hardware replication"
    parent = submitted_id(submit(client, project, location, original))
    reference = next(r for r in snapshot(client, parent)["evidence"] if "91.2" in r["quote"])
    claim = {
        "text": "Reported accuracy is 91.2 percent.",
    }
    provider.push(
        Fixture(payload={"claims": [claim], "missing_information": [gap]})
    )
    assert worker.run_once()
    detail = client.get(f"/api/v1/runs/{parent}").json()
    assert detail["status"] == "partial", detail
    assert detail["usage"]["planner_requests"] == 0 and detail["usage"]["llm_calls"] == 1
    assert [(s["step_id"], s["skill_id"]) for s in detail["plan"]["steps"]] == [
        ("answer", "paper.grounded_qa")
    ]
    decisions = client.get(f"/api/v1/runs/{parent}/research-decisions").json()["items"]
    assert [d["kind"] for d in decisions] == ["finding", "limitation"]
    assert gap in decisions[-1]["summary"]
    assert reference["evidence_id"] in decisions[-1]["evidence_ids"]
    assert "原文" in decisions[-1]["summary"]

    location = {**location, "page_index": 0}
    child = submitted_id(
        submit(client, project, location, question, previous=parent, mode=child_mode)
    )
    if child_mode == "research":
        provider.push(
            Fixture(
                payload={
                    "goal": "Resolve its limitations",
                    "steps": [
                        {
                            "id": "read",
                            "skill_id": "paper.grounded_qa",
                            "input": {"question": "Check the wording."},
                        }
                    ],
                }
            )
        )
    provider.push(
        Fixture(
            payload={
                "claims": [claim, {"text": "Unsupported accuracy 99.99 percent."}],
            }
        )
    )
    assert worker.run_once()
    detail = client.get(f"/api/v1/runs/{child}").json()
    assert detail["parent_run_id"] == parent and detail["status"] == "succeeded", detail
    assert detail["usage"]["planner_requests"] == int(child_mode == "research")
    assert detail["usage"]["llm_calls"] == 1 + int(child_mode == "research")
    if child_mode == "research":
        planner_request = json.loads(provider.calls[-2][1].content)
        history = planner_request["research_context"]["reader_turn"]["history"]
        assert history[0]["question"] == original and gap in history[0]["limitation"]
    query, scope = queries[-1]
    assert all(word in query for word in (question, original, gap, claim["text"]))
    assert scope["project_id"] == project and scope["paper_ids"] == [location["paper_id"]]
    assert scope["document_version_ids"] == [location["document_version_id"]]
    prompt, evidence = provider.calls[-1][1].content.split("\n\nEvidence:\n")
    assert all(text in prompt for text in (original, question, gap, claim["text"]))
    assert all(text not in evidence for text in (original, gap, claim["text"]))
    recalled_sentence = "Accuracy is 91.2 percent."
    assert recalled_sentence in reference["quote"] and recalled_sentence in evidence
    (step,) = detail["plan"]["steps"]
    answer = client.get(f"/api/v1/runs/{child}/steps/{step['step_id']}").json()["result"]
    assert [c["text"] for c in answer["claims"]] == [claim["text"]]
    assert {e["source_id"] for e in answer["evidence"]} == {location["paper_id"]}
    assert {e["document_version_id"] for e in answer["evidence"]} == {
        location["document_version_id"]
    }
    assert bool(answer["corpus_snapshot_id"]) == (child_mode == "research")


def test_history_is_bounded_independent_and_idempotent(client, project, location):
    db = client.app.state.database
    ids = []
    for index in range(5):
        rid = submitted_id(
            submit(client, project, location, f"topic {index}", previous=ids[-1] if ids else None)
        )
        with db.session() as session:
            session.get(Run, rid).status = "succeeded"
        ids.append(rid)
    args = {"previous": ids[-1], "mode": "research", "key": "receipt"}
    child = submitted_id(submit(client, project, location, "resume", **args))
    frozen = snapshot(client, child)
    turn = frozen["reader_turn"]
    assert [item["run_id"] for item in turn["history"]] == ids[-3:]
    assert [item["question"] for item in turn["history"]] == ["topic 2", "topic 3", "topic 4"]
    with db.session() as session:
        parent, row = session.get(Run, ids[-1]), session.get(Run, child)
        assert row.conversation_id == parent.conversation_id == turn["conversation_id"]
        parent.status = "failed"
    assert submitted_id(submit(client, project, location, "resume", **args)) == child
    assert snapshot(client, child) == frozen
    assert submit(client, project, location, "change", **args).status_code == 409
    assert submit(client, project, location, "invalid parent", previous=ids[-1]).status_code == 422
    fresh = submitted_id(submit(client, project, location, "new chat"))
    fresh_turn = snapshot(client, fresh)["reader_turn"]
    assert fresh_turn["history"] == [] and fresh_turn["conversation_id"] != turn["conversation_id"]


def test_parent_matches_project_paper_version_and_completed_chat(
    client, project, location, document_stack, monkeypatch
):
    other_project = client.post("/api/v1/projects", json={"name": "other"}).json()["project_id"]
    other_doc = document_stack.ingest(other_project, two_column_pdf())
    same_project_doc = document_stack.ingest(project, two_column_pdf())
    monkeypatch.setattr(PdfParser, "parser_version", "reader-turn-test-version")
    url = f"/api/v1/projects/{project}/papers/{location['paper_id']}/versions/{location['document_version_id']}/reparse"
    new_version = client.post(url)
    assert new_version.status_code == 202
    assert document_stack.worker.run_once()
    parent = submitted_id(submit(client, project, location, "first"))
    for state in ["queued", "running", "waiting_input", "cancelled", "failed"]:
        with client.app.state.database.session() as session:
            session.get(Run, parent).status = state
        assert submit(client, project, location, "next", previous=parent).status_code == 422
    with client.app.state.database.session() as session:
        session.get(Run, parent).status = "partial"
    for pid, doc in [
        (other_project, other_doc),
        (project, same_project_doc),
        (project, new_version.json()),
    ]:
        ctx = {
            "paper_id": doc["paper_id"],
            "document_version_id": doc["document_version_id"],
            "page_index": 0,
        }
        assert submit(client, pid, ctx, "cross scope", previous=parent).status_code in {404, 422}
    options = {"reader_turn": {"mode": "research", "previous_run_id": parent}}
    path = f"/api/v1/projects/{project}/agent-runs"
    for context in [{}, {"research_context": {"parent_run_id": parent, "decision_id": "final"}}]:
        assert (
            client.post(
                path,
                json={
                    "task_type": "research.question",
                    "message": "bad",
                    "options": {**options, **context},
                },
            ).status_code
            == 422
        )
    assert (
        client.post(
            path, json={"task_type": "general", "message": "bad", "options": options}
        ).status_code
        == 422
    )
    legacy = submitted_id(
        client.post(
            path,
            json={
                "task_type": "research.question",
                "message": "old",
                "options": {"research_context": location},
            },
        )
    )
    with client.app.state.database.session() as session:
        session.get(Run, legacy).status = "succeeded"
    assert submit(client, project, location, "cross task", previous=legacy).status_code == 422
    with client.app.state.database.session() as session:
        session.get(Run, parent).parent_run_id = parent
    assert submit(client, project, location, "cycle", previous=parent).status_code == 422


def test_out_of_scope_and_unresolvable_decision_evidence_is_never_recalled(
    client, project, location, document_stack
):
    other = document_stack.ingest(project, two_column_pdf())
    docs = document_stack.document_service
    block = docs.get_parsed_document(other["paper_id"]).blocks[0]
    foreign = docs.get_evidence_span(
        other["paper_id"], version_id=other["document_version_id"], block_id=block.block_id
    )
    db = client.app.state.database
    parent = submitted_id(submit(client, project, location, "original question"))
    for kind, eid in [("finding", "invented"), ("conclusion", foreign.evidence_id)]:
        EventRepository(db).append_research_decision(
            parent,
            {
                "kind": kind,
                "summary": "FOREIGN_ASSERTION",
                "decision_id": kind,
                "step_id": "answer",
                "evidence_ids": [eid],
            },
        )
    with db.session() as session:
        session.get(Run, parent).status = "succeeded"
    child = submitted_id(submit(client, project, location, "follow up", previous=parent))
    data = snapshot(client, child)
    assert data["reader_turn"]["history"][0]["question"] == "original question"
    assert data["history_evidence"] == []
    assert "FOREIGN_ASSERTION" not in str(data) and foreign.evidence_id not in str(data)


def test_quick_length_limit_does_not_create_a_job_or_truncate(client, project, location):
    text = "x" * 2000
    url = f"/api/v1/projects/{project}/runs?operation=agent.run"
    before = client.get(url).json()
    rejected = submit(client, project, location, text + "末", key="length")
    assert rejected.status_code == 422 and "2000" in rejected.json()["error"]["message"]
    assert client.get(url).json() == before
    accepted = submitted_id(submit(client, project, location, text, key="length"))
    assert snapshot(client, accepted)["reader_turn"]["question"] == text
    long = submitted_id(submit(client, project, location, text + "末", mode="research"))
    assert snapshot(client, long)["reader_turn"]["question"].endswith("末")


def test_multisource_conclusion_keeps_a_bounded_sample_of_original_spans(
    client, project, location, document_stack
):
    docs = document_stack.document_service
    parsed = docs.get_parsed_document(location["paper_id"], location["document_version_id"])
    refs = [
        docs.get_evidence_span(
            location["paper_id"], version_id=location["document_version_id"], block_id=b.block_id
        )
        for b in parsed.blocks
        if b.text.strip()
    ]
    assert len(refs) > 3
    parent = submitted_id(submit(client, project, location, "Which sections compare the baseline?"))
    db = client.app.state.database
    EventRepository(db).append_research_decision(
        parent,
        {
            "kind": "conclusion",
            "summary": "Several sections record the comparison.",
            "decision_id": "final",
            "step_id": "answer",
            "evidence_ids": [r.evidence_id for r in refs],
        },
    )
    with db.session() as session:
        session.get(Run, parent).status = "succeeded"
    child = submitted_id(submit(client, project, location, "Which ones?", previous=parent))
    frozen = snapshot(client, child)
    assert "Several sections" in frozen["reader_turn"]["history"][0]["conclusion"]
    assert [r["evidence_id"] for r in frozen["history_evidence"]] == [
        r.evidence_id for r in refs[:3]
    ]


def test_quick_provider_failure_is_durable_and_does_not_plan_or_run_another_step(
    client, project, location
):
    app = client.app.state
    provider = FakeLLMProvider([Fixture(raises=AuthError("invalid credential"))])
    runtime = build_application_runtime(
        app.settings, database=app.database, store=app.artifact_store, llm_provider=provider
    )
    app.application_runtime = runtime
    rid = submitted_id(submit(client, project, location, "Explain the baseline"))
    assert build_worker(app.settings, runtime=runtime).run_once()
    detail = client.get(f"/api/v1/runs/{rid}").json()
    assert detail["status"] == "failed" and detail["error"]
    assert detail["usage"]["planner_requests"] == 0 and detail["usage"]["llm_calls"] == 1
    (step,) = client.get(f"/api/v1/runs/{rid}/steps").json()
    assert step["skill_id"] == "paper.grounded_qa" and step["status"] == "failed"


@pytest.mark.parametrize(("max_steps", "requests", "give_answer", "keep_survey", "expected_status"), [
    (3, 40, True, True, "succeeded"), (3, 40, False, True, "partial"),
    (1, 40, True, False, "succeeded"), (3, 5, True, False, "succeeded"),
])
def test_survey_only_reader_plan_needs_a_direct_answer(
    client, project, location, max_steps, requests, give_answer, keep_survey, expected_status
):
    app = client.app.state
    provider = AccuracyFixtureProvider([])
    settings = app.settings.model_copy(update={"max_plan_steps": max_steps, "max_replans": 0, "llm_max_calls": requests})
    runtime = build_application_runtime(
        settings, database=app.database, store=app.artifact_store, llm_provider=provider
    )
    app.application_runtime = runtime
    original = "请用原文回答实验的准确率，再给出独立建议。"
    rid = submitted_id(submit(client, project, location, original, mode="research"))
    survey = {"id": "reader_answer", "skill_id": "paper.deep_read",
              "input": {"paper_id": location["paper_id"], "max_sections": 1}}
    provider.push(Fixture(payload={"goal": "Survey the introduction", "steps": [survey]}))
    if keep_survey:
        provider.push(Fixture(payload={"section_path": "Introduction", "summary": "Title only."}))
        provider.push(Fixture(payload={"summary": "The paper introduces the study."}))
    answer = {"claims": [], "missing_information": ["准确率"]} if not give_answer else {
        "claims": [{"text": "准确率为 91.2%。"}],
    }
    provider.push(Fixture(payload=answer))
    assert build_worker(settings, runtime=runtime).run_once()
    run = client.get(f"/api/v1/runs/{rid}").json()
    assert run["status"] == expected_status, run.get("error")
    steps = client.get(f"/api/v1/runs/{rid}/steps").json()
    expected_skills = (["paper.deep_read"] if keep_survey else []) + ["paper.grounded_qa"]
    assert [s["skill_id"] for s in steps] == expected_skills
    step = client.get(f"/api/v1/runs/{rid}/steps/{steps[-1]['step_id']}").json()
    assert step["input"]["question"] == original
    assert step["input"]["paper_ids"] == [location["paper_id"]]
    assert step["result"]["reviewed_source_ids"]
    assert run["usage"]["planner_requests"] == 1 and provider.remaining == 0
    assert "reader's language" in provider.calls[-1][0].content


@pytest.mark.parametrize("skill_id", ["paper.deep_read", "paper.screen"])
def test_research_reading_tools_receive_the_original_question_and_prior_context(
    client, project, location, skill_id
):
    app = client.app.state
    provider = FakeLLMProvider([])
    runtime = build_application_runtime(
        app.settings, database=app.database, store=app.artifact_store, llm_provider=provider
    )
    app.application_runtime = runtime
    parent = submitted_id(submit(client, project, location, "Explain the antecedent ZX protocol."))
    with app.database.session() as session:
        session.get(Run, parent).status = "succeeded"
    rid = submitted_id(
        submit(client, project, location, "Is it reproducible?", previous=parent, mode="research")
    )
    ctx = SkillContext(
        project, rid, "read", documents=runtime.documents, research_context=snapshot(client, rid)
    )
    skill = runtime.registry.get(skill_id)
    body = {"paper_id": location["paper_id"]}
    if skill_id == "paper.deep_read":
        body["max_sections"] = 1
        provider.push(
            Fixture(payload={"section_path": "Method", "summary": "Source", "findings": []})
        )
        provider.push(Fixture(payload={"summary": "Not enough source."}))
    else:
        body["research_topic"] = "Check reproducibility"
        provider.push(
            Fixture(
                payload={"summary": "Missing details.", "verdict": "background", "dimensions": []}
            )
        )
    skill.runner(ctx, skill.input_model.model_validate(body))
    assert len(provider.calls) == (2 if skill_id == "paper.deep_read" else 1)
    for messages in provider.calls:
        prompt, evidence = messages[1].content.split("Evidence:\n", 1)
        assert "antecedent ZX" in prompt and "Is it reproducible?" in prompt
        assert "antecedent ZX" not in evidence

def test_long_chain_can_restore_branch_and_recall_first_turn(
    client, project, location, document_stack
):
    from sqlalchemy import func, select

    db = client.app.state.database
    papers = location["paper_id"]
    version = location["document_version_id"]
    url = f"/api/v1/projects/{project}/papers/{papers}/versions/{version}/reader-conversations"
    ids = []
    for question in [
        "表三中 Model-A 的成功率是多少？",
        "实验的地形有哪些？",
        "采集频率是多少？",
        "相机如何标定？",
        "解释作者的限制",
    ]:
        rid = submitted_id(
            submit(client, project, location, question, previous=ids[-1] if ids else None)
        )
        with db.session() as session:
            session.get(Run, rid).status = "succeeded"
        ids.append(rid)
    # Only the earlier finding has original evidence. The sibling has no standing on this branch.
    src = snapshot(client, ids[0])["evidence"][0]["evidence_id"]
    EventRepository(db).append_research_decision(
        ids[0],
        {
            "decision_id": "d1",
            "step_id": "answer",
            "kind": "finding",
            "summary": "Model-A reports 80%.",
            "evidence_ids": [src],
        },
    )
    sibling = submitted_id(submit(client, project, location, "Other branch", previous=ids[0]))
    last = submitted_id(
        submit(client, project, location, "最开始那个 80% 是实机上测得的吗？", previous=ids[-1])
    )
    frozen = snapshot(client, last)
    assert [t["run_id"] for t in frozen["reader_turn"]["history"]] == [ids[0], *ids[-3:]]
    assert frozen["reader_turn"]["recall"] == [
        {"run_id": ids[0], "question": "表三中 Model-A 的成功率是多少？", "evidence_ids": [src]}
    ]
    assert any(r["evidence_id"] == src for r in frozen["history_evidence"])
    conversation = frozen["reader_turn"]["conversation_id"]
    fresh = submitted_id(submit(client, project, location, "最开始的问题是什么？"))
    assert snapshot(client, fresh)["reader_turn"]["history"] == []
    with db.session() as session:
        before = session.scalar(select(func.count()).select_from(Run))
    groups = client.get(url).json()["items"]
    group = next(g for g in groups if g["conversation_id"] == conversation)
    assert group["first_question"] == "表三中 Model-A 的成功率是多少？"
    assert {b["run_id"] for b in group["branches"]} == {last, sibling}
    assert [
        t["run_id"] for t in client.get(f"{url}/{conversation}?run_id={sibling}").json()["turns"]
    ] == [ids[0], sibling]
    restored = client.get(f"{url}/{conversation}?run_id={last}").json()["turns"]
    assert [t["run_id"] for t in restored] == [*ids, last]
    assert restored[-1]["recall"] == frozen["reader_turn"]["recall"]
    assert client.get(f"{url}/{conversation}?run_id={fresh}").status_code == 404
    assert client.get(url.replace(version, "other") + "/" + conversation).status_code == 404
    with db.session() as session:
        assert session.scalar(select(func.count()).select_from(Run)) == before


def test_ambiguous_older_method_requires_a_choice(client, project, location):
    db = client.app.state.database
    prev = None
    for question in [
        "表 3 中 DFPS 的表现？",
        "表 4 中 DFPS 的表现？",
        "谁写的？",
        "有多少页？",
        "局限呢？",
    ]:
        prev = submitted_id(submit(client, project, location, question, previous=prev))
        with db.session() as session:
            session.get(Run, prev).status = "succeeded"
    rid = submitted_id(
        submit(client, project, location, "之前提到的 DFPS 表格结果是什么？", previous=prev)
    )
    frozen = snapshot(client, rid)["reader_turn"]
    assert frozen.get("recall", []) == []
    assert "表 3" in frozen["clarification"] and "表 4" in frozen["clarification"]


def test_earlier_named_formula_is_recalled_without_unavailable_source(client, project, location):
    db = client.app.state.database
    previous = None
    ids = []
    for question in [
        "推导公式（二）。",
        "Table VI results?",
        "What is the appendix?",
        "研究背景是什么？",
        "实验限制呢？",
    ]:
        previous = submitted_id(submit(client, project, location, question, previous=previous))
        with db.session() as session:
            session.get(Run, previous).status = "succeeded"
        ids.append(previous)
    EventRepository(db).append_research_decision(
        ids[0],
        {
            "decision_id": "d1",
            "step_id": "answer",
            "kind": "finding",
            "summary": "Unverifiable cached assertion",
            "evidence_ids": ["missing:block:1-2"],
        },
    )
    earlier = submitted_id(
        submit(client, project, location, "再说说 Equation (2)", previous=previous)
    )
    frozen = snapshot(client, earlier)
    selected = next(t for t in frozen["reader_turn"]["history"] if t.get("recalled"))
    assert selected["run_id"] == ids[0]
    assert selected["evidence_ids"] == [] and selected["conclusion"] == ""
    assert "重新查阅" in selected["limitation"]
    assert not frozen["history_evidence"]

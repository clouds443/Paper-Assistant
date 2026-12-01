"""The frozen reader position and the verified original determine the answer inputs."""

from types import SimpleNamespace

import pytest

from paper_assistant.providers.fake import FakeLLMProvider, Fixture
from paper_assistant.research.reading import ReadingService
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.retrieval import EvidenceBundle


def equation(page, label="1", precision="expression", block="anchor"):
    return EvidenceRef.model_validate(
        {
            "evidence_id": f"eq:v:{page}:{block}",
            "source_id": "p",
            "document_version_id": "v",
            "source_level": "full_text",
            "page_index": page,
            "block_id": block,
            "start_char": 0,
            "end_char": 3,
            "quote": f"({label})",
            "support_status": "supports" if precision == "expression" else "unverified",
            "bbox": {"x0": 10, "y0": 20, "x1": 100, "y1": 40},
            "equation_locator": {
                "label": label,
                "precision": precision,
                "latex": "L = x^{2}" if precision == "expression" else "",
                "context_block_ids": ["definition"],
            },
        }
    )


def test_research_starts_numbered_reader_question_at_the_equation_without_deep_read():
    from paper_assistant.agent.planner import ModelPlanner

    provider = FakeLLMProvider([])
    accepted = {"paper_id": "p", "document_version_id": "v", "page_index": 3,
                "reader_turn": {"mode": "research", "question": "讲解一下公式（1）"}}
    state = {"task_type": "research.question", "message": "讲解一下公式（1）",
             "selected_paper_ids": ["p"], "options": {"research_context": accepted}}
    plan = ModelPlanner(provider).create_plan(state, SimpleNamespace(ids=lambda: {"paper.grounded_qa"}))
    assert [(s.skill_id, s.input) for s in plan.steps] == [
        ("paper.grounded_qa", {"question": state["message"], "paper_ids": ["p"]})]
    assert not provider.calls


def setup_reader(monkeypatch, refs, mode, page=None, question="解释公式（１）", response_claims=None, **accepted):
    from paper_assistant.research import equation_qa

    def original_sources(documents, parsed, paper):
        assert paper == "p" and parsed.document_version_id == "v"
        return refs

    monkeypatch.setattr(equation_qa, "original_equation_sources", original_sources)
    monkeypatch.setattr(
        "paper_assistant.research.citations.original_equation_sources", original_sources
    )
    blocks = {r.block_id: SimpleNamespace(page_index=r.page_index, text=r.quote) for r in refs}
    blocks["definition"] = SimpleNamespace(
        block_id="definition",
        kind="text",
        bbox=SimpleNamespace(y1=70),
        page_index=1,
        text="The authors define x as the residual.",
    )
    parsed = SimpleNamespace(document_version_id="v", block=blocks.get)
    documents = SimpleNamespace(
        get_parsed_document=lambda *_: parsed,
        get_evidence_by_id=lambda eid: next(r for r in refs if r.evidence_id == eid),
    )
    retrieval = SimpleNamespace(
        allowed_versions=lambda *_: {"v": "p"},
        search=lambda query, **_: EvidenceBundle(
            query=query, chunks=[], total_tokens=0, insufficient=True
        ),
    )
    provider = FakeLLMProvider(
        [
            Fixture(
                payload={
                    "claims": response_claims if response_claims is not None else [
                        {
                            "text": "平方会消除残差的正负号。",
                            "kind": "interpretation",
                            "refs": ["E1"],
                        },
                        {"text": "作者将 x 定义为残差。", "kind": "reported_fact", "refs": ["E2"]},
                    ]
                }
            )
        ]
    )
    context = {
        "papers": [{"paper_id": "p", "document_version_id": "v"}],
        "evidence": [],
        "reader_turn": {"question": question, "mode": mode, "history": []},
    }
    if page is not None:
        context.update(page_index=page, paper_id="p", document_version_id="v")
    context.update(accepted)
    answer = ReadingService(retrieval, provider, documents=documents).answer(
        question, project_id="project", paper_ids=["p"], research_context=context
    )
    return answer, provider.calls


@pytest.mark.parametrize("mode", ["quick", "research"])
def test_page_selects_original_and_prompt_contains_expression_and_definition(monkeypatch, mode):
    first = equation(1, block="first")
    other = equation(7, block="other")
    budgets = []
    generate = FakeLLMProvider.generate_structured

    def record_budget(provider, *args, **kwargs):
        budgets.append(kwargs["budget"])
        return generate(provider, *args, **kwargs)

    monkeypatch.setattr(FakeLLMProvider, "generate_structured", record_budget)
    answer, calls = setup_reader(monkeypatch, [other, first], mode, page=1)
    assert [(b.max_output_tokens, b.max_repairs) for b in budgets] == [
        (3000, 0) if mode == "quick" else (1500, 1)
    ]
    assert not answer.insufficient and len(calls) == 1
    prompt = calls[0][1].content
    assert "L = x^{2}" in prompt and "The authors define x as the residual." in prompt
    assert "page=8" not in prompt
    assert first.evidence_id in answer.claims[0].evidence_ids
    assert answer.claims[0].kind == "interpretation"
    assert answer.claims[1].kind == "reported_fact"
    assert first.evidence_id in answer.claims[1].evidence_ids
    assert other.evidence_id not in answer.reviewed_source_ids


def test_duplicate_label_without_matching_page_asks_for_page(monkeypatch):
    refs = [equation(1, block="first"), equation(7, block="other")]
    answer, calls = setup_reader(monkeypatch, refs, "research", page=0)
    assert answer.insufficient and not calls and not answer.claims
    assert "2" in answer.answer and "8" in answer.answer and "页" in answer.answer


def test_region_is_clickable_but_cannot_supply_symbols_or_close_a_gap(monkeypatch):
    ref = equation(1, precision="region")
    ref.equation_locator.context_block_ids = []
    answer, calls = setup_reader(monkeypatch, [ref], "research", page=1)
    assert answer.insufficient and not calls and not answer.checks
    assert answer.evidence == [ref] and answer.missing_information
    assert "原式" in answer.answer


def test_raster_equation_can_explain_only_its_verified_nearby_definition(monkeypatch):
    ref = equation(1, precision="region")
    answer, calls = setup_reader(monkeypatch, [ref], "quick", page=1, response_claims=[
        {"text": "作者将 x 定义为残差。", "kind": "reported_fact", "refs": ["E1"]},
    ])
    assert len(calls) == 1 and answer.missing_information
    assert "not transcribed" in calls[0][1].content
    assert "The authors define x as the residual." in calls[0][1].content
    assert ref in answer.evidence and ref.evidence_id not in answer.claims[0].evidence_ids


def test_deduced_symbol_role_is_not_displayed_as_an_author_definition(monkeypatch):
    answer, _ = setup_reader(monkeypatch, [equation(1)], "quick", page=1, response_claims=[
        {"text": "x 为残差，因此可推断模型比较观测值与预测值。", "kind": "reported_fact", "refs": ["E2"]},
    ])
    assert answer.claims[0].kind == "interpretation"


def test_followup_keeps_verified_parent_equation_on_another_page(monkeypatch):
    first, other = equation(1, block="first"), equation(7, block="other")
    history = [
        {
            "question": "解释公式（1）",
            "conclusion": "已解释",
            "limitation": "",
            "evidence_ids": [first.evidence_id],
        }
    ]
    answer, _ = setup_reader(
        monkeypatch,
        [other, first],
        "quick",
        page=7,
        question="其中的 x 呢？",
        reader_turn={"question": "其中的 x 呢？", "mode": "quick", "history": history},
        history_evidence=[first.model_dump(mode="json")],
    )
    assert first.evidence_id in answer.reviewed_source_ids
    assert other.evidence_id not in answer.reviewed_source_ids


def test_new_selection_overrides_previous_formula_when_deictic(monkeypatch):
    first, other = equation(1, block="first"), equation(7, block="other")
    history = [
        {
            "question": "解释公式（1）",
            "conclusion": "",
            "limitation": "",
            "evidence_ids": [first.evidence_id],
        }
    ]
    answer, _ = setup_reader(
        monkeypatch,
        [first, other],
        "quick",
        page=7,
        question="解释选中的公式",
        reader_turn={"question": "解释选中的公式", "mode": "quick", "history": history},
        block_id="other",
        source_bbox=other.bbox.model_dump(),
    )
    assert other.evidence_id in answer.reviewed_source_ids
    assert first.evidence_id not in answer.reviewed_source_ids


def test_followup_can_name_another_formula_or_choose_original_page():
    from paper_assistant.research.equation_qa import equation_request

    first = {"question": "解释公式（1）", "evidence_ids": ["eq:v:1:first"]}

    def request(q):
        return equation_request("tool query", {"reader_turn": {"question": q, "history": [first]}})

    assert request("那（3）呢？").labels == ["3"]
    assert not request("那（3）呢？").pinned_ids
    assert request("第 2 页").page == 1
    assert request("这个表格有什么结论？") is None
    for q in ["解释公式（2）、（3）、（4）", "Eqs. (2), (3), and (4)", "公式（2）–（4）"]:
        assert request(q).labels == ["2", "3", "4"]


def test_decision_recheck_resolves_the_same_formula_and_validates_numbers_inside_it(monkeypatch):
    from paper_assistant.research.gap_checks import supported_gap_checks
    from paper_assistant.research.reader_output import CompactSources

    eq = equation(1)
    sources = CompactSources([eq])
    gap = "原式的幂次是多少？"
    draft = sources.schema([gap]).model_validate(
        {
            "claims": [{"text": "原式中 x 的幂次为 2。", "refs": ["E1"]}],
            "checks": [{"gap": "G1", "claim": "C1"}],
        }
    )
    claims, checks = sources.resolve(draft, [gap])
    assert sources.pinned_children({eq.evidence_id}) == {eq.evidence_id}
    assert supported_gap_checks([gap], checks, claims, [eq], {gap: {eq.evidence_id}}) == checks
    assert not supported_gap_checks([gap], checks, claims, [eq], {gap: {"eq:v:7:other"}})


def test_changed_formula_with_unchanged_label_cannot_replay_or_validate(monkeypatch):
    from paper_assistant.research.citations import CitationService
    from paper_assistant.research.context import replay_digest
    from paper_assistant.schemas.evidence import Claim

    eq = equation(1)
    counterfeit = eq.model_copy(
        update={"equation_locator": eq.equation_locator.model_copy(update={"latex": "L = x^{3}"})}
    )
    assert replay_digest(counterfeit) != replay_digest(eq)
    monkeypatch.setattr(
        "paper_assistant.research.citations.original_equation_sources", lambda *_: [eq]
    )
    parsed = SimpleNamespace(
        document_version_id="v", block=lambda _: SimpleNamespace(page_index=1, text="(1)")
    )
    claim = Claim(
        id="c",
        text="幂次为 3",
        kind="reported_fact",
        evidence_ids=[eq.evidence_id],
        support_status="supported",
    )
    result = CitationService().validate(
        [claim],
        [counterfeit],
        parsed_documents={"v": parsed},
        source_by_version={"v": "p"},
        corpus_version_ids={"v"},
    )
    assert (
        result.invalid_claim_ids == ["c"] and eq.evidence_id in result.report.invalid_evidence_ids
    )


def test_single_call_endpoint_opens_numbered_formula_without_vector_index(monkeypatch):
    from paper_assistant.retrieval.index_service import IndexNotReadyError

    ref = equation(1, precision="region")
    ref.equation_locator.context_block_ids = []
    monkeypatch.setattr(
        "paper_assistant.research.equation_qa.original_equation_sources", lambda *_: [ref]
    )

    def unavailable(*args, **kwargs):
        raise IndexNotReadyError("no index")

    docs = SimpleNamespace(get_parsed_document=lambda *_: SimpleNamespace(document_version_id="v"))
    retrieval = SimpleNamespace(search=unavailable, allowed_versions=lambda *_: {"v": "p"})
    answer = ReadingService(retrieval, None, documents=docs).answer(
        "Explain Eq. (1)", project_id="project", paper_ids=["p"]
    )
    assert answer.insufficient and answer.evidence == [ref] and answer.missing_information


def test_selection_bbox_disambiguates_two_displays_with_one_native_number_block():
    from paper_assistant.research.equation_qa import EquationRequest, _choose
    from paper_assistant.schemas.documents import BBox

    upper = equation(4, "2", block="merged")
    lower = equation(4, "3", block="merged").model_copy(
        update={
            "evidence_id": "eq:v:4:lower",
            "bbox": BBox(x0=10, y0=50, x1=100, y1=72),
        }
    )
    source = {
        "page_index": 4,
        "document_version_id": "v",
        "block_id": "merged",
        "source_bbox": {"x0": 12, "y0": 56, "x1": 35, "y1": 64},
    }
    assert _choose([upper, lower], EquationRequest([]), source) == [lower]


def test_text_selection_without_an_equation_does_not_borrow_the_only_display_on_its_page(
    monkeypatch,
):
    answer, calls = setup_reader(
        monkeypatch,
        [equation(1)],
        "quick",
        page=1,
        question="请解释选中的公式",
        source_bbox={"x0": 200, "y0": 56, "x1": 235, "y1": 64},
    )
    assert answer.insufficient and not answer.evidence and not calls


def test_authors_symbol_definition_cannot_be_attributed_to_a_formula_number_or_expression_alone():
    from unittest.mock import patch

    from paper_assistant.research.citations import CitationService
    from paper_assistant.schemas.evidence import Claim

    ref = equation(1)
    claim = Claim(
        id="c",
        text="作者定义 x 表示学习率。",
        kind="reported_fact",
        evidence_ids=[ref.evidence_id],
        support_status="supported",
    )
    parsed = SimpleNamespace(
        document_version_id="v", block=lambda _: SimpleNamespace(page_index=1, text="(1)")
    )
    with patch("paper_assistant.research.citations.original_equation_sources", return_value=[ref]):
        result = CitationService().validate(
            [claim],
            [ref],
            parsed_documents={"v": parsed},
            source_by_version={"v": "p"},
            corpus_version_ids={"v"},
        )
    assert result.invalid_claim_ids == ["c"]

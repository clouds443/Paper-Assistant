"""Check the actual text presented to the answer model and the clickable span it returns."""

from types import SimpleNamespace

import pytest

from paper_assistant.agent.nodes.research import _observe, observe_research
from paper_assistant.agent.step_repository import StepRecord
from paper_assistant.providers.fake import FakeLLMProvider, Fixture
from paper_assistant.research.context import (
    _requested_section_ids,
    build_context,
    research_evidence,
)
from paper_assistant.research.gap_checks import supported_gap_checks
from paper_assistant.research.reading import ReadingService
from paper_assistant.schemas.evidence import Claim, EvidenceRef
from paper_assistant.schemas.research import GapCheck
from paper_assistant.schemas.retrieval import EvidenceBundle, EvidenceChunk


def span(text, block="b", start=0):
    return EvidenceRef(
        evidence_id=f"v:{block}:{start}-{start + len(text)}",
        source_id="p",
        source_level="full_text",
        document_version_id="v",
        page_index=2,
        block_id=block,
        start_char=start,
        end_char=start + len(text),
        quote=text,
        support_status="supports",
    )


def bundle(question, *refs):
    return EvidenceBundle(
        query=question,
        total_tokens=20,
        chunks=[
            EvidenceChunk(
                chunk_id="r",
                document_version_id="v",
                paper_id="p",
                token_estimate=20,
                text="\n".join(r.quote for r in refs),
                score=1,
                evidence=list(refs),
            )
        ],
    )


@pytest.mark.parametrize(
    ("question", "tail"),
    [
        (
            "What limitation is acknowledged?",
            "A limitation is that calibration requires manually labeled regions and baseline measurements.",
        ),
        (
            "What is the inference interval?",
            "One sensor repeats inference every 0.8 seconds after 16 samples. Other sensors collect 12 samples at 40Hz before repeating inference after 0.3 seconds.",
        ),
    ],
)
@pytest.mark.parametrize("repeats", [10, 30])
def test_relevant_tail_keeps_whole_sentences_and_original_offsets(question, tail, repeats):
    background = "The following paragraph introduces the methodology. " * repeats
    ref = span(background + tail, start=12)
    context = build_context(bundle(question, ref))
    assert tail in context.prompt_block()
    shown = next(r for r in context.evidence if tail in r.quote)
    assert shown.quote == ref.quote[shown.start_char - 12 : shown.end_char - 12]
    assert f"[{shown.evidence_id}]" in context.prompt_block()
    assert shown.evidence_id == f"v:b:{shown.start_char}-{shown.end_char}"
    if repeats == 30:
        assert shown.start_char > 12
    else:
        assert shown == ref


def test_prior_retrieved_source_is_reopened_even_when_new_search_misses_it():
    quote = "Calibration relies on a manually chosen reference."
    original = span("Details of the acquisition protocol. " * 13 + quote)
    unrelated = span("A distributional summary.", "now")
    retrieval = SimpleNamespace(
        allowed_versions=lambda *_: {"v": "p"},
        search=lambda query, **_: bundle(query, unrelated),
    )

    def block(ref):
        return SimpleNamespace(page_index=2, text=ref.quote, section_path=["Discussion"])

    parsed = SimpleNamespace(
        document_version_id="v",
        block=lambda key: {"b": block(original), "now": block(unrelated)}.get(key),
    )
    opened = []

    def get_parsed(paper, version):
        opened.append((paper, version))
        assert (paper, version) == ("p", "v")
        return parsed

    gap = "What is the calibration limitation?"
    provider = FakeLLMProvider(
        [
            Fixture(
                payload={
                    "answer": quote,
                    "claims": [{"text": quote, "evidence_ids": [original.evidence_id]}],
                    "checks": [
                        {
                            "gap": gap,
                            "resolved": True,
                            "finding": quote,
                            "excerpts": [
                                {"evidence_id": original.evidence_id, "quote": quote},
                            ],
                        }
                    ],
                }
            )
        ]
    )
    service = ReadingService(
        retrieval, provider, documents=SimpleNamespace(get_parsed_document=get_parsed)
    )
    answer = service.answer(
        gap,
        project_id="project",
        paper_ids=["p"],
        research_gaps=[gap],
        research_context={
            "papers": [{"document_version_id": "v", "paper_id": "p"}],
            "evidence": [],
            "review_source_ids": [original.evidence_id, "foreign:z:0-50"],
        },
    )
    assert quote in provider.calls[0][1].content and opened
    assert original.evidence_id in answer.reviewed_source_ids
    assert "foreign:z:0-50" not in answer.reviewed_source_ids
    assert answer.checks and not answer.missing_information
    (exact_id,) = answer.claims[0].evidence_ids
    direct = next(e for e in answer.evidence if e.evidence_id == exact_id)
    assert direct.quote == quote and direct.start_char == original.quote.index(quote)
    assert answer.checks[0].excerpts[0].evidence_id == direct.evidence_id


def test_second_read_prefers_the_unseen_part_when_sentences_are_equally_relevant():
    first = "Calibration involved just one camera. " * 24
    middle = "Acquisition proceeded automatically. " * 12
    tail = "Calibration was repeated with two cameras. " * 10
    source = span(first + middle + tail)
    data = bundle("calibration", source)
    initial = build_context(data).evidence[0]
    assert initial.start_char > 0
    second = build_context(data, reopened=(source,), previously_shown=[initial.evidence_id])
    assert second.evidence[0].start_char < initial.start_char
    assert "Calibration involved just one camera." in second.evidence[0].quote


def test_question_about_uncertainty_keeps_reported_denominator_in_original_language():
    denominator = "Measurements were averaged over twelve independent trials."
    ref = span(denominator + " The recording device remained stationary." * 40)
    evidence = build_context(bundle("误差的置信区间和样本量是多少？", ref))
    assert denominator in evidence.evidence[0].quote


def test_comparing_experimental_settings_includes_actual_results_and_field_figure():
    def block(key, section, text, kind="text"):
        return SimpleNamespace(block_id=key, section_path=[section], kind=kind, text=text)
    document = SimpleNamespace(document_version_id="v", blocks=[
        block("abstract", "Abstract", "Simulation and real-world trials yielded encouraging results."),
        block("simulation", "Evaluation", "Simulation results: the virtual environment included fault injection."),
        block("field", "Experimental results", "Field trials tested the controller at an outdoor deployment site."),
        block("figure", "Results", "Fig. 4. The physical test with changing loads on the vehicle.", "caption"),
        block("table", "Results", "Real-world field trials and simulation results, mixed settings.", "table"),
        block("reference", "References", "Simulation and real-world trials: a comparative review."),
    ])
    locators = _requested_section_ids(document, "该结果是在仿真中得到的吗？另外做过实地试验吗？")
    assert {s.split(":")[1] for s in locators} == {"simulation", "field", "figure", "table"}


@pytest.mark.parametrize(
    ("heading", "question"),
    [
        ("VIII. C ONCLUSIONS", "作者在结尾承认了什么局限？"),
        ("A PPENDIX", "请核对附录的推理间隔。"),
    ],
)
def test_explicit_section_survives_a_semantic_search_that_only_returns_the_abstract(
    heading, question
):
    abstract = span("The system is introduced.", "abstract")
    answer = "Inference relies on a fixed interval of eight seconds."
    blocks = [
        SimpleNamespace(
            block_id="abstract",
            page_index=0,
            kind="text",
            section_path=["Abstract"],
            text=abstract.quote,
        ),
        SimpleNamespace(
            block_id="heading", page_index=3, kind="text", section_path=[], text=heading
        ),
        SimpleNamespace(
            block_id="result", page_index=3, kind="text", section_path=[heading], text=answer
        ),
    ]
    parsed = SimpleNamespace(
        document_version_id="v",
        blocks=blocks,
        block=lambda key: next((b for b in blocks if b.block_id == key), None),
    )
    retrieval = SimpleNamespace(
        allowed_versions=lambda *_: {"v": "p"}, search=lambda *_, **kw: bundle(question, abstract)
    )
    context, _ = research_evidence(
        retrieval,
        "summarize",
        "project",
        ["p"],
        top_k=1,
        token_budget=500,
        accepted={
            "papers": [{"paper_id": "p", "document_version_id": "v"}],
            "evidence": [],
            "reader_turn": {"question": question, "history": []},
        },
        review=True,
        documents=SimpleNamespace(get_parsed_document=lambda *_: parsed),
    )
    assert any(e.quote == answer and e.page_index == 3 for e in context.evidence)


@pytest.mark.parametrize(
    ("kind", "text", "excerpt"),
    [
        (
            "interpretation",
            "Testing a second camera would demonstrate generality.",
            "A single camera is used.",
        ),
        ("reported_fact", "The interval is 0.8 seconds.", "A single camera is used."),
    ],
)
def test_a_suggestion_or_an_unrelated_quote_does_not_establish_a_reported_fact(kind, text, excerpt):
    ref = span("A single camera is used. Inference takes 0.8 seconds.")
    claim = Claim(
        id="c", text=text, kind=kind, evidence_ids=[ref.evidence_id], support_status="supported"
    )
    check = GapCheck(
        gap="What interval did the authors validate?",
        resolved=True,
        finding=text,
        excerpts=[{"evidence_id": ref.evidence_id, "quote": excerpt}],
    )
    assert not supported_gap_checks([check.gap], [check], [claim], [ref])


def test_rechecking_a_pinned_finding_accepts_its_validated_child_only():
    parent = span("The authors report gold and silver.")
    child = span("gold", start=19)
    gap = "Which material?"
    claim = Claim(
        id="c",
        text="gold",
        kind="reported_fact",
        evidence_ids=[child.evidence_id],
        support_status="supported",
    )
    check = GapCheck(
        gap=gap,
        resolved=True,
        finding="gold",
        excerpts=[{"evidence_id": child.evidence_id, "quote": "gold"}],
    )
    assert supported_gap_checks(
        [gap], [check], [claim], [parent, child], {gap: {parent.evidence_id}}
    )
    other = span(parent.quote, block="other")
    assert not supported_gap_checks(
        [gap], [check], [claim], [other, child], {gap: {other.evidence_id}}
    )


def test_decision_trail_identifies_the_analyst_separately():
    ref = span("We used a single camera.")
    record = StepRecord(
        id="r",
        run_id="run",
        project_id="project",
        step_id="qa",
        attempt=1,
        seq=1,
        skill_id="paper.grounded_qa",
        status="succeeded",
        evidence_ids=[ref.evidence_id],
        result={
            "evidence": [ref.model_dump()],
            "claims": [
                {
                    "text": "建议独立重复实验。",
                    "kind": "interpretation",
                    "evidence_ids": [ref.evidence_id],
                    "support_status": "supported",
                }
            ],
        },
    )
    assert _observe(record).findings == [("独立评议：建议独立重复实验。", [ref.evidence_id])]


def test_legacy_survey_checkpoint_does_not_promote_an_unrelated_finding_to_an_answer():
    question = "What limitation did the authors acknowledge?"
    ref = span("Manuscript received in June.")
    row = StepRecord(
        id="step-row",
        run_id="r",
        project_id="p",
        step_id="read",
        attempt=1,
        seq=1,
        skill_id="paper.deep_read",
        status="succeeded",
        evidence_ids=[ref.evidence_id],
        result={
            "evidence": [ref.model_dump()],
            "contributions": [
                {
                    "text": ref.quote,
                    "support_status": "supported",
                    "evidence_ids": [ref.evidence_id],
                }
            ],
        },
    )
    events = []
    deps = SimpleNamespace(
        steps=SimpleNamespace(latest_for_step=lambda *_: row),
        events=SimpleNamespace(append_research_decision=lambda _, data: events.append(data)),
        research_context={"reader_turn": {"mode": "research", "question": question}},
        request_ledger=None,
        budget=SimpleNamespace(max_steps=1, max_llm_calls=4, max_replans=0),
        registry=SimpleNamespace(
            try_get=lambda _: SimpleNamespace(manifest=SimpleNamespace(max_model_calls=4))
        ),
    )
    state = {
        "run_id": "r",
        "project_id": "p",
        "plan": {
            "goal": "Survey",
            "steps": [{"id": "read", "skill_id": row.skill_id, "input": {"paper_id": "p"}}],
        },
    }
    assert observe_research(state, deps=deps)["research_status"] == "partial"
    assert events[-1]["kind"] == "limitation" and question in events[-1]["summary"]

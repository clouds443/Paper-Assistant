"""Full-document coverage is measured against a frozen, reviewable manifest."""

import itertools
import re

from paper_assistant.providers.fake import FakeLLMProvider, Fixture
from paper_assistant.research.reading import ReadingOptions, ReadingService
from paper_assistant.schemas.documents import BBox, DocumentQuality, ParsedBlock, ParsedDocument


def document(*texts):
    return ParsedDocument(
        document_version_id="ver",
        pages=[],
        sections=[],
        quality=DocumentQuality(status="parsed", page_count=2, text_pages=2),
        blocks=[
            ParsedBlock(
                block_id=f"b{i}",
                page_index=0 if i < 6 else 1,
                kind="heading" if heading else "text",
                heading_level=1 if heading else None,
                section_path=[],
                reading_order=i,
                text=t,
                bbox=BBox(x0=50, y0=100, x1=450, y1=180),
            )
            for i, (t, heading) in enumerate(texts)
        ],
    )


def test_manifest_keeps_technical_appendix_after_bibliography_and_raw_offsets():
    from paper_assistant.research.full_read import plan_document

    doc = document(
        ("Paper Title", True),
        ("Author Name", False),
        ("Abstract — short summary.", False),
        ("1. Method", True),
        ("Source. " * 1500, False),
        ("References", True),
        ("[1] Citation", False),
        ("A. More Experiments", False),
        ("Figure 4. Technical caption.", False),
        ("1 Technical footnote.", False),
    )
    m = plan_document(doc)
    selected = [span for batch in m.batches for span in batch.ranges]
    assert {s.block_id for s in selected} == {"b2", "b3", "b4", "b7", "b8", "b9"}
    assert {s.reason for s in m.excluded_ranges} == {"front_matter", "references"}
    assert len({b.batch_id for b in m.batches}) == len(m.batches)
    assert m.batches[2].section_path == "A. More Experiments"
    for block in doc.blocks:
        spans = sorted(
            [s for s in selected + m.excluded_ranges if s.block_id == block.block_id],
            key=lambda s: s.start_char,
        )
        assert spans[0].start_char == 0 and spans[-1].end_char == len(block.text)
        assert all(a.end_char == b.start_char for a, b in itertools.pairwise(spans))


class Reader(FakeLLMProvider):
    def __init__(self, *, invalid=(), crash_after=None):
        super().__init__([])
        self.invalid = set(invalid)
        self.crash_after = crash_after
        self.prompts = []

    def generate_structured(self, messages, output_schema, **kwargs):
        if self.crash_after == len(self.calls):
            raise KeyboardInterrupt()
        self.prompts.append(messages[-1].content)
        if kwargs["schema_name"] == "FullReadSynthesis":
            self.push(
                Fixture(
                    payload={
                        "findings": [
                            {
                                "text": "作者描述了方法。",
                                "sources": ["F1"],
                                "category": "method_components",
                            }
                        ]
                    }
                )
            )
        else:
            assert re.search(r"\[E1\]", messages[-1].content)
            refs = ["E99999"] if len(self.calls) in self.invalid else ["E1"]
            self.push(
                Fixture(payload={"findings": [{"text": "作者描述了方法。", "sources": refs}]})
            )
        return super().generate_structured(messages, output_schema, **kwargs)


def test_failed_batch_is_unread_and_empty_synthesis_cannot_complete():
    doc = document(("1. Method", True), ("The paper describes a method.", False))
    p = Reader(invalid={0, 1})
    options = ReadingOptions(reading_mode="full_document", max_llm_calls=3)
    result = ReadingService(None, p).deep_read("p", doc, options=options)
    assert result.coverage_details.processed_source_chars == 0
    assert result.coverage_details.failed_batches == 1
    assert not result.synthesis_completed


def test_more_than_sixteen_dispatches_reach_late_sections():
    doc = document(*[(f"{i + 1}. Experiments", True) for i in range(23)])
    p = Reader()
    result = ReadingService(None, p).deep_read(
        "p", doc, options=ReadingOptions(reading_mode="full_document")
    )
    details = result.coverage_details
    assert details.processed_source_chars == details.total_source_chars > 0
    assert result.synthesis_completed and details.completed_batches == 23 and len(p.calls) == 24
    assert details.current_round >= 2


def test_merged_acknowledgement_and_false_heading_keep_body_coordinates():
    from paper_assistant.research.full_read import plan_document

    text = "Our method transfers. Acknowledgements. The work was funded by a grant."
    doc = document(
        ("1. Method", True),
        ("0.01 to warm up the training until the training error is below", True),
        (text, False),
    )
    doc.blocks[2].raw_text = text.replace(" Acknowledgements", "\nAcknowledgements")
    m = plan_document(doc)
    end = text.index("Acknowledgements")
    assert [(b.section_path) for b in m.batches] == ["1. Method"]
    assert [(s.block_id, s.start_char, s.end_char, s.reason) for s in m.excluded_ranges] == [
        ("b2", end, len(text), "acknowledgments")
    ]
    assert m.batches[0].ranges[-1].end_char == end


def test_citation_service_enriched_evidence_survives_checkpoints(monkeypatch):
    from types import SimpleNamespace

    from paper_assistant.research.full_read_execution import Finding, _validated
    from paper_assistant.research.reading import _block_evidence_slices

    doc = document(
        ("A source describes the setting.", False), ("The measured value is here.", False)
    )
    a, b = [_block_evidence_slices("p", doc, block)[0] for block in doc.blocks]

    def validate(claims, refs, **kwargs):
        refs.append(b)
        claims[0].evidence_ids.append(b.evidence_id)
        return SimpleNamespace(valid_claim_ids=[claims[0].id])

    reader = SimpleNamespace(_citations=SimpleNamespace(validate=validate))
    records = _validated(
        reader, [Finding(text="A setting", sources=["E1"])], {"E1": [a]}, doc, "p", "B1"
    )
    assert {x["evidence_id"] for x in records[0]["evidence"]} == set(
        records[0]["claim"]["evidence_ids"]
    )


def test_supplied_quote_must_resolve_uniquely_across_cited_sources():
    from paper_assistant.research.full_read_execution import Finding, _validated
    from paper_assistant.research.reading import _block_evidence_slices

    doc = document(("Repeated. Repeated. Unique.", False), ("Elsewhere.", False))
    a, b = [_block_evidence_slices("p", doc, block)[0] for block in doc.blocks]
    reader = ReadingService(None, Reader())

    def records(quote):
        return _validated(
            reader,
            [Finding(text="A method", sources=["E1", "E2"], quote=quote)],
            {"E1": [a], "E2": [b]},
            doc,
            "p",
            "B1",
        )

    assert records("Fabricated.") == []
    assert records("Repeated.") == []
    out = records("Unique.")
    assert [(q["quote"], q["evidence_id"]) for q in out[0]["claim"]["key_quotes"]] == [
        ("Unique.", a.evidence_id)
    ]


def test_fewer_than_three_synthesis_findings_explicitly_disclosed():
    doc = document(("A brief result.", False))
    result = ReadingService(None, Reader()).deep_read(
        "p", doc, options=ReadingOptions(reading_mode="full_document")
    )
    assert result.synthesis_completed
    assert any("综合" in msg and "1" in msg for msg in result.missing_information)


def test_front_matter_boundary_keeps_caption_and_ambiguous_substantive_text():
    from paper_assistant.research.full_read import plan_document

    doc = document(
        ("Paper Title", True),
        ("Jane Doe", False),
        ("Figure 1. Training losses over time.", False),
        (
            "This preliminary experiment compares the trained methods and evaluates their behavior under new operating conditions.",
            False,
        ),
        ("Abstract", True),
        ("Summary.", False),
    )
    doc.blocks[2].kind = "caption"
    m = plan_document(doc)
    assert {s.block_id for s in m.excluded_ranges} == {"b0", "b1"}
    assert any("b3" in warning for warning in m.uncertain_classification)


def test_research_question_cannot_opt_itself_into_a_paid_full_read():
    from tests.unit.test_model_planner import CAPABILITIES, real_registry

    from paper_assistant.agent.context import AgentDependencies
    from paper_assistant.agent.nodes.validate import validate_planned_plan
    from paper_assistant.agent.planner import DeterministicPlanner
    from paper_assistant.agent.policy import AgentBudget, AgentScope
    from paper_assistant.agent.state import initial_state

    deps = AgentDependencies(
        registry=real_registry(),
        planner=DeterministicPlanner([]),
        scope=AgentScope(project_id="project", paper_ids=("p",)),
        budget=AgentBudget(),
        capabilities=CAPABILITIES,
    )
    state = initial_state(
        task_type="research.question", message="研究论文", run_id="r", project_id="project"
    )
    state["plan"] = {
        "goal": "Research",
        "steps": [
            {
                "id": "read_paper",
                "skill_id": "paper.deep_read",
                "input": {"paper_id": "p", "reading_mode": "full_document"},
            }
        ],
    }
    result = validate_planned_plan(state, deps=deps)
    assert result["status"] == "running"
    assert result["plan"]["steps"][0]["input"].get("reading_mode", "quick") == "quick"
    assert result["usage"]["planned_llm_calls"] == 16


def test_unverified_table_page_locator_is_published_without_any_coverage_credit(monkeypatch):
    from paper_assistant.research.table_sources import _page_anchor

    doc = document(("1. Method", True), ("The authors describe the method.", False))
    service = ReadingService(None, Reader())
    anchor = _page_anchor("p", "ver", 0, "Table 2", "Table 2. An image.")
    monkeypatch.setattr(service, "_table_sources", lambda _, __: [anchor])
    result = service.deep_read("p", doc, options=ReadingOptions(reading_mode="full_document"))
    assert anchor in result.evidence and all(
        anchor.evidence_id not in c.evidence_ids for c in result.method_components
    )
    assert any("Table 2" in x and "1" in x for x in result.missing_information)
    assert result.coverage_details.processed_source_chars == sum(len(b.text) for b in doc.blocks)


def test_validation_failure_retry_requests_one_narrative_finding_from_full_batch():
    doc = document(("1. Method", True), ("The algorithm retains the original state.", False))
    p = Reader(invalid={0})
    result = ReadingService(None, p).deep_read(
        "p", doc, options=ReadingOptions(reading_mode="full_document")
    )
    assert result.synthesis_completed
    assert "previous response failed source validation" in p.calls[1][0].content.lower()
    assert "The algorithm retains the original state." in p.calls[1][1].content


def test_full_read_does_not_turn_stacked_fraction_or_script_into_plain_arithmetic():
    from paper_assistant.research.full_read_execution import Finding, _validated
    from paper_assistant.research.reading import _block_evidence_slices

    doc = document(
        (
            "Each layer connects to every preceding layer. Our network has L ( L 2 +1) direct connections.",
            False,
        )
    )
    refs = _block_evidence_slices("p", doc, doc.blocks[0])

    def check(text):
        return _validated(
            ReadingService(None, Reader()),
            [Finding(text=text, sources=["E1"])],
            {"E1": refs},
            doc,
            "p",
            "B1",
        )

    assert not check("连接数为 L(L2+1)。")
    assert not check("连接数为 L(L+1)/2。")
    assert check("每层连接所有前序层。")
    clean = document(("The explicit expression is x^2 + 1.", False))
    clean_refs = _block_evidence_slices("p", clean, clean.blocks[0])
    assert _validated(
        ReadingService(None, Reader()),
        [Finding(text="表达式为 x^2 + 1。", sources=["E1"])],
        {"E1": clean_refs},
        clean,
        "p",
        "B1",
    )


def test_synthesis_numeric_excerpt_prefers_matching_ensemble_measurement():
    from paper_assistant.research.full_read_execution import FinalFinding, _validated
    from paper_assistant.research.reading import _block_evidence_slices
    from paper_assistant.schemas.evidence import KeyQuote

    text = "One single network obtains 4.12% on validation. The ensemble obtains 2.31% on the test set."
    doc = document((text, False))
    ref = _block_evidence_slices("p", doc, doc.blocks[0])[0]
    inherited = KeyQuote(evidence_id=ref.evidence_id, quote=text.split(" The")[0], start_in_quote=0)
    rec = _validated(
        ReadingService(None, Reader()),
        [
            FinalFinding(
                category="experimental_findings", text="集成在测试集取得 2.31%。", sources=["F1"]
            )
        ],
        {"F1": [ref]},
        doc,
        "p",
        "synthesis",
        inherited_quotes={"F1": [inherited]},
    )[0]
    assert [q["quote"] for q in rec["claim"]["key_quotes"]] == [
        "The ensemble obtains 2.31% on the test set."
    ]


def test_previous_architecture_weakness_is_not_an_author_limitation_of_this_paper():
    from paper_assistant.research.full_read_execution import FinalFinding, _validated
    from paper_assistant.research.reading import _block_evidence_slices

    doc = document(
        (
            "This sheds light on the inability of previous architectures to model channels. Our method improves performance.",
            False,
        )
    )
    refs = _block_evidence_slices("p", doc, doc.blocks[0])
    rec = _validated(
        ReadingService(None, Reader()),
        [
            FinalFinding(
                category="author_limitations",
                text="结果揭示先前架构在通道建模上的不足。",
                sources=["F1"],
            )
        ],
        {"F1": refs},
        doc,
        "p",
        "synthesis",
    )[0]
    assert rec["category"] == "analyst_observations"


def test_zero_user_budget_leaves_source_pending_and_eighty_caps_long_document():
    doc = document(*[(f"{i + 1}. Model design", True) for i in range(90)])
    p = Reader()
    limited = ReadingService(None, p).deep_read(
        "p", doc, options=ReadingOptions(reading_mode="full_document")
    )
    d = limited.coverage_details
    assert d.call_limit == 80 and d.calls_used == 79 and d.completed_batches == 79
    assert (
        not limited.synthesis_completed
        and d.stop_reason == "call_budget"
        and d.pending_batches == 11
    )
    p = Reader()
    empty = ReadingService(None, p).deep_read(
        "p", doc, options=ReadingOptions(reading_mode="full_document", max_llm_calls=0)
    )
    assert not p.calls and empty.coverage_details.processed_source_chars == 0


def test_ambiguous_equation_links_back_to_original_page_for_verification():
    from paper_assistant.schemas.documents import InlineFormula

    formula = "L ( L 2 +1)"
    text = "The network has " + formula + " direct connections."
    doc = document((text, False))
    b = doc.blocks[0]
    i = text.index(formula)
    b.formulas = [
        InlineFormula(
            formula_id="f",
            label=1,
            start_char=i,
            end_char=i + len(formula),
            source_text=formula,
            bbox=b.bbox,
        )
    ]
    result = ReadingService(None, Reader()).deep_read(
        "p", doc, options=ReadingOptions(reading_mode="full_document")
    )
    assert result.synthesis_completed
    assert any(
        "第 1 页" in note and "b0" in note and "公式" in note for note in result.missing_information
    )

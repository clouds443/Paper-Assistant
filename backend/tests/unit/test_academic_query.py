import pytest

from paper_assistant.research.equation_qa import equation_request
from paper_assistant.research.table_sources import select_table_refs
from paper_assistant.retrieval.service import _expanded_query, _numeric_intent
from paper_assistant.schemas.evidence import EvidenceRef, TableLocator


def cell(label, value="8"):
    return EvidenceRef(
        evidence_id=f"v:{label}",
        document_version_id="v",
        source_id="paper",
        page_index=2,
        block_id=f"b-{label}",
        source_level="full_text",
        bbox={"x0": 0, "y0": 0, "x1": 30, "y1": 10},
        start_char=0,
        end_char=len(value),
        quote=value,
        support_status="supports",
        table_locator=TableLocator(
            precision="cell",
            table_label=label,
            caption="Dynamic environment",
            row_label="Model P",
            column_path=["collision rate"],
            value=value,
        ),
    )


@pytest.mark.parametrize(
    "question",
    [
        "表三中哪种方法的碰撞率更低？",
        "Table III: which has a lower collision rate?",
        "表 3 中哪个模型碰撞率最低？",
    ],
)
def test_same_logical_table_for_chinese_roman_and_arabic(question):
    three, four = cell("Table III"), cell("Table 4")
    assert _numeric_intent(question)
    assert select_table_refs([four, three], question) == [three]


def test_short_chinese_query_can_retrieve_english_metric():
    assert _numeric_intent("它的碰撞率更低吗？")
    assert "collision rate" in _expanded_query("它的碰撞率更低吗？")
    assert not _numeric_intent("表述方式有什么局限？")


@pytest.mark.parametrize(
    ("question", "labels"),
    [
        ("解释公式（三）", ["3"]),
        ("式（十六）里的参数是什么？", ["16"]),
        ("公式（二）至（四）", ["2", "3", "4"]),
        ("Eq. (3.2b)", ["3.2b"]),
    ],
)
def test_numbered_formula_in_reader(question, labels):
    request = equation_request(question, {})
    assert request is not None and request.labels == labels


def test_earlier_equation_does_not_override_a_table_followup():
    ctx = {
        "reader_turn": {
            "history": [{"question": "公式（一）解释一下", "evidence_ids": ["eq:v:1:one"]}]
        }
    }
    assert equation_request("那它的碰撞率更低吗？", ctx) is None


def test_table_followup_uses_verified_method_and_label_and_clarifies_two_tables():
    from paper_assistant.research.table_sources import resolve_table_query

    one, two = cell("Table II"), cell("Table IV")
    question = "那它的碰撞率更低吗？"
    ctx = {
        "reader_turn": {
            "history": [{"question": "Model P 的结果如何？", "evidence_ids": [one.evidence_id]}]
        },
        "history_evidence": [one.model_dump(), two.model_dump()],
    }
    query, issue = resolve_table_query(question, ctx)
    assert not issue and select_table_refs([two, one], query) == [one]
    assert "Model P" in query
    ctx["reader_turn"]["history"][0]["evidence_ids"].append(two.evidence_id)
    _, issue = resolve_table_query(question, ctx)
    assert issue and "II" in issue and "IV" in issue
    query, issue = resolve_table_query("表四的碰撞率是多少？", ctx)
    assert not issue and select_table_refs([one, two], query) == [two]


def test_explicit_table_never_falls_back_to_unidentified_other_page():
    page = cell("Table 4").model_copy(update={"table_locator": TableLocator(precision="page")})
    assert not select_table_refs(
        [page, cell("Table 2").model_copy(update={"page_index": 0})], "表七中的最大值是多少？"
    )


def test_ambiguous_earlier_topic_returns_clarifying_question_before_search_or_generation():
    from paper_assistant.research.reading import ReadingService

    message = "前文涉及表 2 和表 4，你指哪张表？"
    result = ReadingService(None, None).answer(
        "那它的碰撞率呢？",
        project_id="p",
        paper_ids=["doc"],
        research_context={"reader_turn": {"history": [], "clarification": message}},
    )
    assert result.insufficient and result.answer == message and result.claims == []
    assert result.generated_by == "retrieval-only" and not result.usage


def test_followup_reopens_plain_saved_span_as_original_cell_and_ignores_changed_topic():
    from paper_assistant.research.table_sources import resolve_table_query

    one = cell("Table II")
    ctx = {
        "reader_turn": {
            "history": [{"question": "它的成功率是多少？", "evidence_ids": [one.evidence_id]}]
        },
        "history_evidence": [{**one.model_dump(), "table_locator": None}],
    }
    query, warning = resolve_table_query("那它的碰撞率呢？", ctx, [one])
    assert not warning and "Model P" in query and "Table II" in query
    new = "它的局限是什么？"
    assert resolve_table_query(new, ctx, [one]) == (new, "")


def test_parenthetical_method_names_are_checked_on_both_sides_of_a_comparison():
    from paper_assistant.research.table_claims import check_table_relations

    def measured(name, value):
        ref = cell("Table III", value)
        return ref.model_copy(
            update={
                "evidence_id": name,
                "table_locator": ref.table_locator.model_copy(
                    update={"row_label": name, "unit": "%", "column_path": ["CR↓"]}
                ),
            }
        )

    refs = [measured("Ours (Model P)", "14.5%"), measured("Baseline [8]", "12%")]
    query = "和 Baseline 相比，它的碰撞率更低吗？"
    assert check_table_relations(
        "Model P 的碰撞率为 14.5%，高于 Baseline 的 12%。", refs, refs, query
    )[0]
    assert check_table_relations(
        "Model P 的碰撞率为 14.5%，高于 Baseline 的 12.0%。", refs, refs, query
    )[0]
    assert not check_table_relations(
        "Model P 的碰撞率为 12%，低于 Baseline 的 14.5%。", refs, refs, query
    )[0]

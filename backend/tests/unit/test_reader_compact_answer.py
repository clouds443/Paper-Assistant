"""Freeze citation aliases to the native spans shown during one reader generation."""

import pytest
from pydantic import ValidationError
from tests.unit.test_qa_source_review import span

from paper_assistant.research.citations import _numbers
from paper_assistant.research.reader_output import CompactSources


def test_typeset_decimal_preserves_single_citable_sentence_and_numeric_identity():
    text = "The ensemble achieved a test error of 3 . 147% on the test set."
    ref = span(text + " The single model was evaluated separately.", start=22)
    compact = CompactSources([ref])
    first = compact.refs["E1"]
    assert first.quote == text
    assert first.end_char == 22 + len(text)
    assert _numbers(first.quote) == _numbers("测试错误率为 3.147%")
    assert _numbers(first.quote) != _numbers("测试错误率为 3.174%")
    assert len(CompactSources([span("We evaluated 3. 147 further cases remain.")]).refs) == 2


def test_short_refs_resolve_to_original_sentence_and_gap_without_repeating_quote():
    source = span("First sentence. Inference runs every 0.5 seconds.", start=20)
    sources = CompactSources([source])
    schema = sources.schema(["inference interval?"])
    draft = schema.model_validate({
        "claims": [{"text": "每隔 0.5 秒推理一次。", "refs": ["E2"]}],
        "checks": [{"gap": "G1", "claim": "C1"}],
    })
    claims, checks = sources.resolve(draft, ["inference interval?"])
    start = 20 + source.quote.index("Inference")
    expected_id = f"v:b:{start}-{source.end_char}"
    assert claims[0].evidence_ids == [expected_id]
    assert claims[0].key_quotes[0].quote == "Inference runs every 0.5 seconds."
    assert checks[0].finding == claims[0].text
    assert checks[0].excerpts[0].evidence_id == expected_id
    assert expected_id not in sources.prompt()
    assert schema.model_json_schema()["properties"]["checks"]["maxItems"] == 1
    assert sources.schema([]).model_json_schema()["properties"]["checks"]["maxItems"] == 0
    assert schema.model_json_schema()["$defs"]["CompactClaim"]["properties"]["refs"]["items"]["enum"] == ["E1", "E2"]


@pytest.mark.parametrize("wrong", [
    {"claims": [{"text": "A fact", "refs": ["E2"]}]},
    {"claims": [{"text": "A fact", "refs": []}]},
    {"claims": [{"text": "A fact", "refs": ["E1"]}], "checks": [{"gap": "G1", "claim": "C2"}]},
    {"claims": [], "missing_information": ["unknown"], "checks": [{"gap": "G2"}]},
    {"claims": []},
    {"claims": [{"text": "A fact", "refs": "E1"}]},
])
def test_unknown_fields_references_and_empty_drafts_fail_schema(wrong):
    sources = CompactSources([span("One sentence.")])
    with pytest.raises(ValidationError):
        sources.schema(["assigned gap"]).model_validate(wrong)


def test_overlapping_sources_get_one_alias_per_span_and_keep_exact_whitespace():
    source = span("First.  Last.")
    last = span("Last.", start=8)
    sources = CompactSources([source, last])
    assert [r.evidence_id for r in sources.refs.values()] == ["v:b:0-6", "v:b:8-13"]
    assert sources.priority_ids("Last") == ["v:b:8-13", "v:b:0-6"]
    replay = CompactSources([last, span(last.quote, block="other", start=8)])
    assert replay.pinned_children({source.evidence_id}) == {last.evidence_id}


def test_multi_cell_evidence_can_resolve_one_finding_with_more_than_five_sources():
    sources = CompactSources([span("value", block=f"cell_{i}") for i in range(6)])
    gaps = ["compare all reported values"]
    schema = sources.schema(gaps)
    payload = {"claims": [{"text": "A comparison", "refs": list(sources.refs)}],
               "checks": [{"gap": "G1", "claim": "C1"}]}
    claims, checks = sources.resolve(schema.model_validate(payload), gaps)
    assert len(set(claims[0].evidence_ids)) == len(checks[0].excerpts) == 6
    payload["claims"][0]["refs"].append("E7")
    with pytest.raises(ValidationError):
        schema.model_validate(payload)

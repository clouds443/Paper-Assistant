"""Evidence, claim and tool-result contracts.

These rules are what stop a fluent answer from becoming a fake citation.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from paper_assistant.schemas.evidence import Claim, EvidenceRef, ToolFailure, ToolResult


def full_text_evidence(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "evidence_id": "e1",
        "source_id": "s1",
        "source_level": "full_text",
        "document_version_id": "v1",
        "page_index": 0,
        "block_id": "b1",
        "quote": "Accuracy is 91.2 percent.",
        "support_status": "supports",
    }
    payload.update(overrides)
    return payload


def test_evidence_span_must_be_forward() -> None:
    with pytest.raises(ValidationError):
        EvidenceRef(
            evidence_id="e1",
            source_id="s1",
            source_level="full_text",
            document_version_id="v1",
            page_index=0,
            block_id="b1",
            start_char=12,
            end_char=4,
            quote="example",
            support_status="supports",
        )


def test_evidence_span_requires_both_bounds() -> None:
    with pytest.raises(ValidationError):
        EvidenceRef(**full_text_evidence(start_char=3))


def test_full_text_evidence_requires_page_and_block() -> None:
    with pytest.raises(ValidationError):
        EvidenceRef(**full_text_evidence(page_index=None))
    with pytest.raises(ValidationError):
        EvidenceRef(**full_text_evidence(block_id=None))
    with pytest.raises(ValidationError):
        EvidenceRef(**full_text_evidence(document_version_id=None))


def test_abstract_evidence_must_not_fake_pdf_locators() -> None:
    with pytest.raises(ValidationError):
        EvidenceRef(
            evidence_id="e2",
            source_id="s1",
            source_level="abstract",
            page_index=2,
            quote="abstract text",
            support_status="partial",
        )


def test_abstract_evidence_without_locators_is_valid() -> None:
    evidence = EvidenceRef(
        evidence_id="e2",
        source_id="s1",
        source_level="abstract",
        quote="abstract text",
        support_status="partial",
    )
    assert evidence.page_index is None
    assert evidence.document_version_id is None


def test_extra_fields_are_forbidden() -> None:
    with pytest.raises(ValidationError):
        EvidenceRef(**full_text_evidence(confidence=0.92))


def test_supported_claim_requires_evidence() -> None:
    with pytest.raises(ValidationError):
        Claim(
            id="c1",
            text="The method beats the baseline.",
            kind="reported_fact",
            evidence_ids=[],
            support_status="supported",
        )


def test_unsupported_fact_is_allowed_as_draft() -> None:
    claim = Claim(
        id="c1",
        text="Probably trained on ImageNet.",
        kind="reported_fact",
        evidence_ids=[],
        support_status="unsupported",
    )
    assert claim.support_status == "unsupported"


def test_reported_fact_cannot_claim_partial_support_without_evidence() -> None:
    with pytest.raises(ValidationError):
        Claim(
            id="c1",
            text="Accuracy improves.",
            kind="reported_fact",
            evidence_ids=[],
            support_status="partial",
        )


def test_interpretation_may_be_unsupported() -> None:
    claim = Claim(
        id="c2",
        text="The authors likely prioritised latency.",
        kind="interpretation",
        evidence_ids=[],
        support_status="unsupported",
    )
    assert claim.kind == "interpretation"


def test_tool_result_ok_requires_no_error() -> None:
    with pytest.raises(ValidationError):
        ToolResult[dict](
            status="ok",
            data={"summary": "x"},
            error=ToolFailure(code="BAD", message="nope"),
        )


def test_tool_result_error_requires_error_payload_and_no_data() -> None:
    with pytest.raises(ValidationError):
        ToolResult[dict](status="error")
    with pytest.raises(ValidationError):
        ToolResult[dict](
            status="error",
            data={"summary": "x"},
            error=ToolFailure(code="BAD", message="nope"),
        )


def test_tool_result_partial_requires_warnings() -> None:
    with pytest.raises(ValidationError):
        ToolResult[dict](status="partial", data={"summary": "x"})

    result = ToolResult[dict](
        status="partial",
        data={"summary": "x"},
        warnings=["sections 4-5 were not parsed"],
    )
    assert result.warnings


def test_tool_result_error_shape() -> None:
    result = ToolResult[dict](
        status="error",
        error=ToolFailure(code="PDF_NEEDS_OCR", message="no extractable text", retryable=False),
    )
    assert result.data is None
    assert result.error is not None
    assert result.error.code == "PDF_NEEDS_OCR"

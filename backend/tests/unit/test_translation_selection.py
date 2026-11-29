"""Translation defaults to coherent paragraphs when no block ids are supplied."""

from __future__ import annotations

from paper_assistant.providers.fake import FakeLLMProvider, Fixture
from paper_assistant.research.translation import TranslationService, translatable_blocks
from paper_assistant.schemas.documents import (
    BBox,
    DocumentQuality,
    PageDiagnostics,
    ParsedBlock,
    ParsedDocument,
    ParsedPage,
)

LONG = "The robot plans a safe path through the dynamic environment while keeping every 12.5% margin."
SHORT = "ICRA 2026"


def block(block_id: str, text: str, *, kind: str = "text", order: int = 0) -> ParsedBlock:
    return ParsedBlock(
        block_id=block_id,
        page_index=0,
        kind=kind,  # type: ignore[arg-type]
        text=text,
        raw_text=text,
        bbox=BBox(x0=0, y0=0, x1=100, y1=20),
        reading_order=order,
        heading_level=1 if kind == "heading" else None,
        section_path=["Introduction"],
    )


def document(*blocks: ParsedBlock) -> ParsedDocument:
    return ParsedDocument(
        document_version_id="v1",
        pages=[ParsedPage(
            page_index=0, width=600, height=800, block_ids=[item.block_id for item in blocks],
            diagnostics=PageDiagnostics(
                page_index=0, char_count=200, text_coverage=1.0,
                reading_order_risk="low", column_count=1,
            ),
        )],
        blocks=list(blocks),
        sections=[],
        quality=DocumentQuality(status="parsed", page_count=1, text_pages=1),
    )


def payload(*ids: str) -> dict:
    return {
        "target_language": "zh-CN",
        "segments": [{"block_id": block_id, "translated": f"译文 {block_id}"} for block_id in ids],
        "glossary": [],
    }


def test_translatable_blocks_skip_fragments_numbers_and_watermarks() -> None:
    parsed = document(
        block("b0", SHORT),
        block("b1", LONG),
        block("b2", "12345 67.8 90%"),
        block("b3", "Authorized licensed use limited to: Example University. Downloaded on October 21."),
        block("b4", LONG + " Second paragraph."),
        block("b5", "2026 IEEE International Conference on Robotics and Automation (ICRA)"),
        block("b6", "Zhifeng Yu 1 *, Xuyang Li 1 *, Jianwu Fang 1, Guangliang Li 2"),
        block("b7", "Department of Automation, Tsinghua University, Beijing, China"),
    )
    selected, total = translatable_blocks(parsed, 10)
    assert [item.block_id for item in selected] == ["b1", "b4"]
    assert total == 2


def test_translate_defaults_to_all_translatable_paragraphs() -> None:
    provider = FakeLLMProvider([Fixture(payload=payload("b1", "b4"))])
    service = TranslationService(provider)
    parsed = document(block("b0", SHORT), block("b1", LONG), block("b4", LONG + " Again."))

    result = service.translate("paper-1", parsed, [])

    assert [segment.block_id for segment in result.segments] == ["b1", "b4"]
    assert any("未指定 block_ids" in warning for warning in result.warnings)
    assert len(provider.calls) == 1


def test_translate_honours_explicit_block_ids() -> None:
    provider = FakeLLMProvider([Fixture(payload=payload("b1"))])
    service = TranslationService(provider)
    parsed = document(block("b1", LONG), block("b2", LONG + " Two."))

    result = service.translate("paper-1", parsed, ["b1"])

    assert [segment.block_id for segment in result.segments] == ["b1"]
    assert not any("未指定 block_ids" in warning for warning in result.warnings)


def test_translate_without_paragraphs_explains_and_does_not_call_the_model() -> None:
    provider = FakeLLMProvider([])
    service = TranslationService(provider)

    result = service.translate("paper-1", document(block("b0", SHORT)), [])

    assert result.segments == []
    assert any("没有可翻译的正文段落" in warning for warning in result.warnings)
    assert provider.calls == []


def test_translate_batches_large_selections_and_sums_usage() -> None:
    ids = [f"b{index}" for index in range(22)]
    selected = ids[:20]
    provider = FakeLLMProvider([
        Fixture(payload=payload(*selected[:10])),
        Fixture(payload=payload(*selected[10:])),
    ])
    service = TranslationService(provider)
    parsed = document(*[block(block_id, LONG + f" Paragraph {index}.") for index, block_id in enumerate(ids)])

    result = service.translate("paper-1", parsed, [])

    assert [segment.block_id for segment in result.segments] == selected
    assert len(provider.calls) == 2
    assert result.usage.get("llm_calls") == 2
    assert any("共 22 个可翻译段落" in warning for warning in result.warnings)


def test_translate_reports_numeric_drift_without_dropping_the_segment() -> None:
    provider = FakeLLMProvider([Fixture(payload={"target_language": "zh-CN", "segments": [
        {"block_id": "b1", "translated": "机器人保持安全距离。"},
    ], "glossary": []})])
    service = TranslationService(provider)

    result = service.translate("paper-1", document(block("b1", LONG)), [])

    assert [segment.block_id for segment in result.segments] == ["b1"]
    assert any("numbers changed" in warning for warning in result.warnings)


def test_guard_word_boundaries_dates_dimensions_and_chinese_negation():
    from paper_assistant.research.translation import _guard
    assert _guard("June 1-5, 2026", "2026年6月1日至5日") == []
    assert _guard("a 2D acceleration", "一个二维加速度") == []
    assert _guard("Notable metrics are denoted by icons.", "值得注意的指标用图标标注。") == []
    assert _guard("without any collisions", "无任何碰撞") == []
    assert any("negation" in w for w in _guard("not significantly better", "显著更好"))
    assert any("numbers" in w for w in _guard("91.2%", "92.1%"))


def test_bibliographic_number_abbreviation_is_not_a_negation():
    from paper_assistant.research.translation import _guard
    assert _guard("Grant No. 2024 and vol. 3, no. 1", "资助号2024，第3卷第1期") == []
    assert any("negation" in w for w in _guard("No collisions occurred.", "发生了碰撞。"))


def test_garbled_model_math_is_rejected_as_an_unfinished_unit():
    provider = FakeLLMProvider([Fixture(payload={"target_language": "zh-CN", "segments": [
        {"block_id": "b1", "translated": "奖励为 (cid:88) 。"},
    ], "glossary": []})])
    result = TranslationService(provider).translate("p", document(block("b1", LONG)), ["b1"])
    assert result.segments == []
    assert any("乱码" in warning for warning in result.warnings)

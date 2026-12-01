"""Check geometry against original PDF glyphs, not a flattened retrieval string."""

import os
from pathlib import Path

import pdfplumber
import pytest
from reportlab.pdfgen.canvas import Canvas

from paper_assistant.documents.parser import PdfParser
from paper_assistant.research import reading
from paper_assistant.schemas.documents import DocumentQuality, ParsedDocument, ParsedPage

def paper_file(pattern):
    """Optionally validate original public papers supplied by the tester."""
    root = os.getenv("PAPER_ASSISTANT_TEST_PAPERS")
    if not root:
        pytest.skip("Set PAPER_ASSISTANT_TEST_PAPERS to a local directory of original papers")
    matches = list(Path(root).glob(pattern))
    if not matches:
        pytest.skip(f"Optional original PDF unavailable: {pattern}")
    assert len(matches) == 1, "the real-source fixture must identify one original version"
    return matches[0]


def parsed_page(path, index):
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[index]
        blocks, diagnostics, _ = PdfParser()._parse_page(
            page,
            page_index=index,
            document_version_id="frozen",
            body_size=10,
            reading_order_offset=0,
        )
        return ParsedDocument(
            document_version_id="frozen",
            pages=[
                ParsedPage(
                    page_index=index, width=page.width, height=page.height, diagnostics=diagnostics
                )
            ],
            blocks=blocks,
            sections=[],
            quality=DocumentQuality(status="parsed", page_count=len(pdf.pages), text_pages=1),
        )


def sources(path, parsed):
    class Documents:
        def open_original(self, paper_id, version_id):
            assert (paper_id, version_id) == ("paper", "frozen")
            return path, "application/pdf"

        def get_parsed_document(self, *_):
            return parsed

    service = reading.ReadingService(None, None, documents=Documents())
    assert hasattr(service, "_table_sources"), "reading cannot reopen original table cells"
    return service, service._table_sources(parsed, "paper")


def cells(refs, label):
    return [
        r
        for r in refs
        if r.table_locator
        and r.table_locator.precision == "cell"
        and r.table_locator.table_label == label
    ]


def test_senet_columns_do_not_swap_rows_or_neighbour_tables():
    path = paper_file("SENet-arXiv*.pdf")
    parsed = parsed_page(path, 6)
    _, refs = sources(path, parsed)
    actual = {
        (r.table_locator.row_label.split()[0], r.table_locator.column_path[-1]): (
            r.table_locator.value,
            r,
        )
        for r in cells(refs, "Table 4")
    }
    with pdfplumber.open(path) as pdf:
        for row, original, enhanced in [
            ("ResNet-110", "6.37", "5.21"),
            ("ResNet-164", "5.46", "4.39"),
        ]:
            for col, expected in [("original", original), ("SENet", enhanced)]:
                value, ref = actual[(row, col)]
                assert value == expected and ref.table_locator.unit == "%"
                assert (
                    pdf.pages[6].crop(tuple(ref.bbox.model_dump().values())).extract_text().strip()
                    == value
                )
                assert ref.quote == parsed.block(ref.block_id).text[ref.start_char : ref.end_char]
                assert "CIFAR-10." in ref.table_locator.caption


def test_resnet_tables_bind_protocol_and_specific_footnote():
    path = paper_file("ResNet-arXiv*.pdf")
    _, refs = sources(path, parsed_page(path, 5))
    test = next(r.table_locator for r in cells(refs, "Table 5") if r.table_locator.value == "3.57")
    val = next(r.table_locator for r in cells(refs, "Table 4") if r.table_locator.value == "4.49")
    assert (
        "ensemble" in test.caption and "test" in test.column_path[-1] and "ResNet" in test.row_label
    )
    assert "single-model" in val.caption and "validation" in val.caption and "152" in val.row_label
    marked = next(
        r.table_locator for r in cells(refs, "Table 4") if "8.43" in r.table_locator.value
    )
    assert any("test set" in note for note in marked.footnotes)
    assert not val.footnotes


def test_densenet_caption_growth_rate_remains_verbatim_context():
    path = paper_file("DenseNet-arXiv*.pdf")
    parsed = parsed_page(path, 3)
    _, refs = sources(path, parsed)
    anchors = [r for r in refs if "Table 1" in r.quote and "growth rate" in r.quote]
    assert anchors and "32" in anchors[0].quote and "12" not in anchors[0].quote
    assert (
        anchors[0].quote
        == parsed.block(anchors[0].block_id).text[anchors[0].start_char : anchors[0].end_char]
    )


def make_table(path, *, ruled=True):
    pdf = Canvas(str(path), pagesize=(400, 400))
    for page, title in enumerate(
        ["Table 1. Elapsed time (ms)", "Table 1 (continued)", "Table 2 (continued)"]
    ):
        pdf.drawString(22, 370, title)
        if ruled:
            for y in [350, 301, 235]:
                pdf.line(20, y, 350, y)
        if not page:
            pdf.drawCentredString(159, 335, "Validation")
            pdf.drawCentredString(290, 335, "Test")
            for x, name in [(115, "Fast"), (200, "Slow"), (290, "Fast")]:
                pdf.drawCentredString(x, 313, name)
        for y, label, values in [
            (285, "Model-A", ["7.14", "8.27", "7.14"]),
            (255, "Model-B", ["8.27", "7.14", "9.00"]),
        ]:
            pdf.drawString(25, y, label)
            for x, val in zip([115, 200, 290], values, strict=True):
                pdf.drawCentredString(x, y, val)
        pdf.showPage()
    pdf.rect(30, 50, 300, 250, fill=1)
    pdf.showPage()
    pdf.save()


@pytest.mark.parametrize("ruled", [True, False])
def test_grouped_headers_duplicate_numbers_and_explicit_continuation(tmp_path, ruled):
    path = tmp_path / "grouped.pdf"
    make_table(path, ruled=ruled)
    parsed = PdfParser().parse(path, "frozen")
    _, refs = sources(path, parsed)
    results = [
        r
        for r in cells(refs, "Table 1")
        if r.table_locator.row_label == "Model-A" and r.table_locator.value == "7.14"
    ]
    assert {(r.page_index, tuple(r.table_locator.column_path)) for r in results} == {
        (i, (group, "Fast")) for i in (0, 1) for group in ("Validation", "Test")
    }
    assert all(r.table_locator.unit == "ms" for r in results)
    assert not cells(refs, "Table 2")
    scan = next(r for r in refs if r.page_index == 3)
    assert scan.table_locator.precision == "page" and scan.quote == ""
    assert scan.support_status == "unverified" and scan.bbox is None


def test_validation_checks_secondary_sentence_against_its_own_model_and_column():
    from paper_assistant.schemas.evidence import Claim

    path = paper_file("SENet-arXiv*.pdf")
    parsed = parsed_page(path, 6)
    service, refs = sources(path, parsed)
    chosen = [r for r in cells(refs, "Table 4") if "ResNet" in r.table_locator.row_label]
    ids = [r.evidence_id for r in chosen]

    def check(text, evidence=chosen):
        claim = Claim(
            id="c", text=text, evidence_ids=ids, kind="reported_fact", support_status="supported"
        )
        return service._citations.validate(
            [claim], evidence, source_by_version={"frozen": "paper"}
        ).valid_claim_ids

    assert check("ResNet-110 为 6.37% → 5.21%。ResNet-164 为 5.46% → 4.39%。") == ["c"]
    assert not check("ResNet-110 为 6.37% → 5.21%。ResNet-110 的另一组结果为 5.46% → 4.39%。")
    assert not check("ResNet-110 的 original 为 5.21%，SENet 为 6.37%。")
    clone = chosen[0].model_copy(
        update={
            "table_locator": chosen[0].table_locator.model_copy(update={"row_label": "Fabricated"})
        }
    )
    assert not check("6.37%", [clone, *chosen[1:]])


def test_mislabelled_dataset_split_and_prose_only_table_numbers_are_rejected():
    from paper_assistant.schemas.evidence import Claim

    path = paper_file("ResNet-arXiv*.pdf")
    parsed = parsed_page(path, 5)
    service, refs = sources(path, parsed)
    r = next(r for r in cells(refs, "Table 5") if r.table_locator.value == "3.57")

    def check(ref, text):
        claim = Claim(
            id="c",
            text=text,
            evidence_ids=[ref.evidence_id],
            kind="reported_fact",
            support_status="supported",
        )
        return service._citations.validate(
            [claim], [ref], source_by_version={"frozen": "paper"}
        ).valid_claim_ids

    assert check(r, "集成模型在测试集上的 top-5 错误率为 3.57%。") == ["c"]
    assert not check(r, "单模型在验证集上的 top-5 错误率为 3.57%。")

    path = paper_file("DenseNet-arXiv*.pdf")
    parsed = parsed_page(path, 3)
    service, refs = sources(path, parsed)
    block = next(b for b in parsed.blocks if "12" in b.text and "k =" in b.text and b.bbox.y0 > 310)
    raw = reading._block_evidence_slices("paper", parsed, block)[0]
    assert not check(raw, "表 1 的 ImageNet 配置使用 k = 12。")


def test_quick_and_research_inject_original_table_rows_before_model_call():
    from paper_assistant.research.table_sources import select_table_refs, table_evidence_text

    path = paper_file("SENet-arXiv*.pdf")
    parsed = parsed_page(path, 6)
    _, refs = sources(path, parsed)
    selected = select_table_refs(
        refs, "表 4 中 ResNet-110 与 ResNet-164 的 CIFAR-10 错误率是什么？", limit=8
    )
    rows = [r for r in selected if r.table_locator and r.table_locator.precision == "cell"]
    assert {(r.table_locator.row_label.split()[0], r.table_locator.value) for r in rows} >= {
        ("ResNet-110", "6.37"),
        ("ResNet-110", "5.21"),
        ("ResNet-164", "5.46"),
        ("ResNet-164", "4.39"),
    }
    assert all(r.table_locator.table_label == "Table 4" for r in rows)
    from paper_assistant.research.reader_output import CompactSources

    for prompt in [CompactSources(rows).prompt(), reading._format_evidence(rows)]:
        assert (
            "ResNet-110" in prompt
            and "original" in prompt
            and "CIFAR-10" in prompt
            and "6.37" in prompt
        )
    assert "ResNet-110" in table_evidence_text(rows[0])


def test_secondary_explanation_inherits_the_named_row_and_cannot_cite_a_reference_as_percent():
    from paper_assistant.research.table_claims import check_table_relations

    path = paper_file("SENet-arXiv*.pdf")
    _, all_refs = sources(path, parsed_page(path, 6))
    refs = [r for r in cells(all_refs, "Table 4") if "ResNet" in r.table_locator.row_label]
    bad = "ResNet-110 的错误率由 6.37% 降至 5.21%。进一步解释，原模型为 5.46%，加入模块后为 4.39%。"
    assert not check_table_relations(bad, refs, all_refs)[0]
    assert not check_table_relations("ResNet-110 的错误率为 14%。", refs, all_refs)[0]


def test_side_by_side_borderless_tables_do_not_share_headers_and_scan_remains_navigable(tmp_path):
    from paper_assistant.research.table_sources import select_table_refs

    path = tmp_path / "columns.pdf"
    pdf = Canvas(str(path), pagesize=(440, 400))
    for x, label in [(15, 1), (235, 2)]:
        pdf.drawString(x, 370, f"Table {label}. Trial")
        pdf.drawString(x + 105, 330, "Error")
        for y, method, val in [(295, "A", "7.14"), (275, "B", "8.27")]:
            pdf.drawString(x, y, f"Model-{method}{label}")
            pdf.drawString(x + 105, y, val)
    pdf.showPage()
    pdf.rect(30, 50, 300, 250, fill=1)
    pdf.showPage()
    pdf.save()
    parsed = PdfParser().parse(path, "frozen")
    _, refs = sources(path, parsed)
    for label in [1, 2]:
        rows = cells(refs, f"Table {label}")
        assert {r.table_locator.row_label for r in rows} == {f"Model-A{label}", f"Model-B{label}"}
        assert all(r.table_locator.column_path == ["Error"] for r in rows)
    assert (
        select_table_refs([r for r in refs if r.page_index == 1], "表 8 中的具体值是什么？")[
            0
        ].page_index
        == 1
    )


def test_dense_caption_is_a_verified_original_source_with_architecture_headers():
    from paper_assistant.research.table_sources import select_table_refs
    from paper_assistant.schemas.evidence import Claim

    path = paper_file("DenseNet-*.pdf")
    parsed = parsed_page(path, 3)
    service, refs = sources(path, parsed)
    selected = select_table_refs(refs, "表1中四种ImageNet结构的增长率k都是多少？", limit=3)
    cap = selected[0]
    assert cap.table_locator.precision == "caption" and cap.support_status == "supports"
    assert cap.table_locator.column_headers[-4:] == [
        "DenseNet-121",
        "DenseNet-169",
        "DenseNet-201",
        "DenseNet-264",
    ]
    text = "在 ImageNet 的表 1 中，DenseNet-121、DenseNet-169、DenseNet-201 和 DenseNet-264 的增长率均为 k=32。"
    claim = Claim(
        id="c",
        text=text,
        evidence_ids=[cap.evidence_id],
        kind="reported_fact",
        support_status="supported",
    )
    assert service._citations.validate(
        [claim], [cap], source_by_version={"frozen": "paper"}
    ).valid_claim_ids == ["c"]
    assert not service._citations.validate(
        [claim.model_copy(update={"text": text.replace("32", "12")})],
        [cap],
        source_by_version={"frozen": "paper"},
    ).valid_claim_ids


def test_percentage_point_difference_requires_both_original_cells_of_same_row():
    from paper_assistant.schemas.evidence import Claim

    path = paper_file("SENet-*.pdf")
    service, refs = sources(path, parsed_page(path, 6))
    pairs = [r for r in cells(refs, "Table 4") if "ResNet" in r.table_locator.row_label]

    def valid(statement, subset):
        claim = Claim(
            id="delta",
            text=statement,
            kind="reported_fact",
            support_status="supported",
            evidence_ids=[r.evidence_id for r in subset],
        )
        return service._citations.validate(
            [claim], list(subset), source_by_version={"frozen": "paper"}
        ).valid_claim_ids

    assert valid("ResNet-110 的错误率下降 1.16 个百分点。", pairs[:2]) == ["delta"]
    assert valid("ResNet-164 的错误率下降 1.07 个百分点。", pairs[2:]) == ["delta"]
    assert not valid("ResNet-110 的错误率下降 1.07 个百分点。", pairs[:2])
    assert not valid("ResNet-110 的错误率下降 1.16 个百分点。", pairs[:1])
    assert not valid("ResNet-110 的错误率下降 1.16 个百分点。", [pairs[0], pairs[3]])


@pytest.mark.parametrize("mode", ["quick", "research"])
def test_reader_adds_requested_derived_difference_and_cites_both_cells(mode):
    import re

    from paper_assistant.providers.fake import FakeLLMProvider, Fixture
    from paper_assistant.schemas.retrieval import EvidenceBundle

    path = paper_file("SENet-*.pdf")
    service, _ = sources(path, parsed_page(path, 6))

    class Retrieval:
        def allowed_versions(self, *_):
            return {"frozen": "paper"}

        def search(self, query, **_):
            return EvidenceBundle(query=query, chunks=[], insufficient=True, total_tokens=0)

    class Provider(FakeLLMProvider):
        def generate_structured(self, messages, *args, **kwargs):
            prompt = messages[-1].content
            hits = re.findall(
                r"\[(E\d+)\] page=\d+\nTable 4[^\n]*?row: ResNet-110 [^\n]*?value: ([\d.]+)", prompt
            )
            self.push(
                Fixture(
                    payload={
                        "claims": [
                            {
                                "text": "ResNet-110 的错误率从 6.37% 降至 5.21%。",
                                "refs": [key for key, _ in hits],
                            }
                        ]
                    }
                )
            )
            return super().generate_structured(messages, *args, **kwargs)

    service._retrieval = Retrieval()
    service._provider = Provider([])
    question = "表 4 中 ResNet-110 两个错误率是多少？下降了多少个百分点？"
    result = service.answer(
        question,
        project_id="p",
        paper_ids=["paper"],
        research_context={
            "papers": [{"document_version_id": "frozen", "paper_id": "paper"}],
            "evidence": [],
            "reader_turn": {"mode": mode, "question": question, "history": []},
        },
    )
    delta = next(c for c in result.claims if "1.16" in c.text)
    assert len(delta.evidence_ids) == 2 and all(
        next(r for r in result.evidence if r.evidence_id == eid).table_locator.precision == "cell"
        for eid in delta.evidence_ids
    )


def test_prose_example_and_experiment_are_reopened_separately_from_table_caption():
    from paper_assistant.research import table_sources
    from paper_assistant.research.reader_output import CompactSources

    path = paper_file("DenseNet-*.pdf")
    parsed = parsed_page(path, 2)
    assert hasattr(table_sources, "requested_example_sources"), (
        "explicit parameter example cannot be reopened"
    )
    refs = table_sources.requested_example_sources(
        parsed, "paper", "那正文所举的 k=12 与上面的表 1 有矛盾吗？"
    )
    assert len(refs) == 1 and refs[0].page_index == 2
    assert any(
        "very narrow layers" in r.quote and "k = 12" in r.quote
        for r in CompactSources(refs).refs.values()
    )


def test_image_table_has_real_region_and_no_readable_value(tmp_path):
    from PIL import Image
    from reportlab.lib.utils import ImageReader

    path = tmp_path / "raster.pdf"
    pdf = Canvas(str(path), pagesize=(300, 400))
    pdf.drawString(15, 370, "Table 7. Experimental results")
    pdf.drawImage(ImageReader(Image.new("RGB", (60, 40), "gray")), 15, 175, width=240, height=165)
    pdf.showPage()
    pdf.save()
    parsed = PdfParser().parse(path, "frozen")
    _, refs = sources(path, parsed)
    fallback = next(r for r in refs if r.table_locator and r.table_locator.precision == "table")
    assert fallback.bbox.model_dump() == {"x0": 15, "x1": 255, "y0": 60, "y1": 225}
    assert not cells(refs, "Table 7") and fallback.support_status == "unverified"


def test_value_followed_by_wrong_row_is_rejected():
    from paper_assistant.research.table_claims import check_table_relations

    path = paper_file("SENet-*.pdf")
    _, refs = sources(path, parsed_page(path, 6))
    exact = next(r for r in cells(refs, "Table 4") if r.table_locator.value == "5.46")
    assert not check_table_relations("5.46% 是 ResNet-110 的 original 错误率。", [exact], refs)[0]
    assert not check_table_relations(
        "错误率为 5.46%。", [exact], refs, question="ResNet-110 行是什么？"
    )[0]


def test_synthetic_source_rejects_incompatible_units_and_wrong_row(tmp_path):
    from paper_assistant.research.table_claims import check_table_relations

    path = tmp_path / "units.pdf"
    make_table(path)
    _, refs = sources(path, PdfParser().parse(path, "frozen"))
    exact = next(r for r in cells(refs, "Table 1") if r.table_locator.value == "7.14")
    assert check_table_relations("Model-A 用时 7.14 毫秒。", [exact], refs)[0]
    assert not check_table_relations("Model-A 用时 7.14 秒。", [exact], refs)[0]
    assert not check_table_relations("Model-B 用时 7.14 毫秒。", [exact], refs)[0]


def test_comparison_does_not_assign_a_prose_example_to_a_negated_table():
    from paper_assistant.research.table_claims import check_table_relations

    path = paper_file("DenseNet-*.pdf")
    doc = parsed_page(path, 3)
    _, refs = sources(path, doc)
    cap = next(r for r in refs if r.table_locator and r.table_locator.precision == "caption")
    for text in (
        "正文的 k=12 只是很窄的层的例子，并非表 1 的 ImageNet 设置。",
        "表 1 的 k=32，而正文举例用 k=12。",
    ):
        assert check_table_relations(text, [cap], refs)[0]
    assert not check_table_relations("表 1 的四个网络使用 k=12。", [cap], refs)[0]


def test_compared_parameters_retain_native_example_when_only_table_claim_survived():
    from paper_assistant.research import table_claims, table_sources

    path = paper_file("DenseNet-*.pdf")
    q = "那正文所举的 k=12 与上面的表 1 有矛盾吗？请区分举例和实验设置。"
    ex = table_sources.requested_example_sources(parsed_page(path, 2), "paper", q)
    _, table = sources(path, parsed_page(path, 3))
    assert hasattr(table_claims, "parameter_comparison")
    result = table_claims.parameter_comparison(q, [], [*ex, *table])
    assert len(result) == 1
    assert (
        "k=12" in result[0].text
        and "k=32" in result[0].text
        and "very narrow layers" in result[0].text
    )
    assert ex[0].evidence_id in result[0].evidence_ids


def test_native_prose_links_only_unique_matching_table_measurement_and_condition():
    from paper_assistant.research.table_claims import check_table_relations

    path = paper_file("ResNet-*.pdf")
    doc = parsed_page(path, 6)
    _, refs = sources(path, parsed_page(path, 5))
    block = next(b for b in doc.blocks if "4.49" in b.text)
    raw = reading._block_evidence_slices("paper", doc, block)[0]
    statement = "152 层 ResNet 的单模型 top-5 验证误差为 4.49%。"
    ok, linked = check_table_relations(statement, [raw], refs)
    assert ok and [r.table_locator.row_label for r in linked] == ["ResNet-152"]
    correct = linked[0]
    wrong = correct.model_copy(
        update={
            "evidence_id": "elsewhere",
            "table_locator": correct.table_locator.model_copy(update={"row_label": "ResNet-50"}),
        }
    )
    assert check_table_relations(statement, [raw], [correct, wrong])[1] == [correct]
    ambiguous = correct.model_copy(update={"evidence_id": "alternative"})
    assert not check_table_relations(statement, [raw], [correct, ambiguous])[1]


def test_comparator_table_attached_to_second_phrase_does_not_override_the_number_source():
    from paper_assistant.research.table_claims import check_table_relations

    path = paper_file("ResNet-*.pdf")
    doc = parsed_page(path, 6)
    _, refs = sources(path, parsed_page(path, 5))
    block = next(b for b in doc.blocks if "4.49" in b.text)
    raw = reading._block_evidence_slices("paper", doc, block)[0]
    statement = "原文另指出152层ResNet的单模型top-5验证错误率为4.49%，该单模型结果优于此前所有集成结果（表5）。"
    ok, linked = check_table_relations(statement, [raw], refs)
    assert ok and [r.table_locator.table_label for r in linked] == ["Table 4"]


def test_duplicate_value_cannot_use_other_split_even_if_answer_omits_column(tmp_path):
    from paper_assistant.research.table_claims import check_table_relations

    path = tmp_path / "splits.pdf"
    make_table(path)
    _, refs = sources(path, PdfParser().parse(path, "frozen"))
    row = [
        r
        for r in cells(refs, "Table 1")
        if r.page_index == 0
        and r.table_locator.row_label == "Model-A"
        and r.table_locator.value == "7.14"
    ]
    valid, test = sorted(row, key=lambda r: r.bbox.x0)
    question = "Model-A 的 Test / Fast 用时是多少？"
    assert check_table_relations("用时为7.14毫秒。", [test], refs, question)[0]
    assert not check_table_relations("用时为7.14毫秒。", [valid], refs, question)[0]
    assert not check_table_relations("用时为7.14毫秒。", row, refs)[0]


def test_original_prose_measurement_can_cite_a_comparator_table_in_any_subsequent_clause():
    from paper_assistant.research.table_claims import check_table_relations

    path = paper_file("ResNet-*.pdf")
    doc = parsed_page(path, 6)
    _, refs = sources(path, parsed_page(path, 5))
    raw = reading._block_evidence_slices(
        "paper", doc, next(b for b in doc.blocks if "4.49" in b.text)
    )[0]
    statement = "原文另给出152层ResNet的单模型top-5验证误差为4.49%，并称该单模型结果优于此前所有集成结果（表5）。"
    assert [
        r.table_locator.table_label for r in check_table_relations(statement, [raw], refs)[1]
    ] == ["Table 4"]
    inappropriate = "表5中152层ResNet的单模型top-5验证误差为4.49%。"
    assert not check_table_relations(inappropriate, [raw], refs)[1]


def test_number_only_labels_over_stacked_tables_attach_to_their_own_captions():
    from paper_assistant.research.table_sources import select_table_refs

    path = paper_file("Robust_Robot*")
    _, refs = sources(path, parsed_page(path, 5))
    selected = select_table_refs(refs, "表三的 DFPS-Nav 成功率和碰撞率是多少？", limit=4)
    measured = {
        r.table_locator.column_path[-1]: r
        for r in selected
        if r.table_locator and "DFPS-Nav" in r.table_locator.row_label
    }
    with pdfplumber.open(path) as doc:
        for header, value in [("SR↑", "80.0%"), ("CR↓", "14.5%")]:
            ref = measured[header]
            assert ref.table_locator.table_label == "Table III"
            assert ref.table_locator.value == value
            assert (
                doc.pages[5].crop(tuple(ref.bbox.model_dump().values())).extract_text().strip()
                == value
            )
    assert all(r.table_locator.value != "80.0%" for r in cells(refs, "Table IV"))

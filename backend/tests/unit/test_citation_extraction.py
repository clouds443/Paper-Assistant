"""Bibliographic relationships must be tied to exact, independent occurrences."""
from __future__ import annotations

import pytest

from paper_assistant.documents.parser import normalize_text
from paper_assistant.schemas.documents import (
    BBox,
    DocumentQuality,
    PageDiagnostics,
    ParsedBlock,
    ParsedDocument,
    ParsedPage,
)


def document(*paragraphs: str) -> ParsedDocument:
    blocks = []
    for i, raw in enumerate(paragraphs):
        text, mapping = normalize_text(raw)
        heading = text.lower() in {"references", "bibliography", "appendix"}
        blocks.append(ParsedBlock(
            block_id=f"b{i}", page_index=0, kind="heading" if heading else "text",
            text=text, raw_text=raw, raw_to_normalized=mapping,
            bbox=BBox(x0=50, y0=20+i*25, x1=550, y1=40+i*25),
            reading_order=i, heading_level=1 if heading else None,
        ))
    return ParsedDocument(
        document_version_id="version-source", blocks=blocks, sections=[],
        pages=[ParsedPage(
            page_index=0, width=612, height=792,
            block_ids=[b.block_id for b in blocks],
            diagnostics=PageDiagnostics(
                page_index=0, char_count=sum(len(b.text) for b in blocks),
                text_coverage=.5, reading_order_risk="low", column_count=1,
            ),
        )],
        quality=DocumentQuality(status="parsed", page_count=1, text_pages=1),
    )


def extract(parsed: ParsedDocument):
    from paper_assistant.citations.extraction import CitationExtractor
    return CitationExtractor().extract(parsed, snapshot_id="snapshot-source")


def test_separate_reference_heading_line_at_end_of_body_block():
    parsed = document(
        "Our model builds on [1].\nR EFERENCES",
        '[1] J. Smith, “A Graph Method,” in Proc. Example, 2020.',
    )
    result = extract(parsed)
    assert [r.title for r in result.references] == ["A Graph Method"]
    assert [m.marker_text for m in result.mentions] == ["[1]"]
    assert result.mentions[0].context_spans[0].block_id == "b0"


def test_numeric_groups_ranges_and_exact_independent_contexts():
    parsed = document(
        "Earlier methods [1, 3-4] inspired us.",
        "We compare the same method [1] in a different setting.",
        "References",
        '[1] J. Smith. Reliable Robot Navigation. Robotics Journal, 2020.',
        '[3] K. Jones. Safer Planning. Robotics Journal, 2021.',
        '[4] M. Green. Robust Control. Robotics Journal, 2022.',
    )
    result = extract(parsed)
    assert len(result.references) == 3
    assert [m.marker_text for m in result.mentions] == ["[1, 3-4]", "[1]"]
    first = [link for link in result.links if link.mention_id == result.mentions[0].id]
    assert [link.raw_target_token for link in first] == ["1", "3", "4"]
    assert all(link.mapping_status == "resolved" for link in first)
    assert result.mentions[0].context_spans != result.mentions[1].context_spans
    for mention in result.mentions:
        for span in [*mention.source_spans, *mention.context_spans]:
            assert parsed.block(span.block_id).text[span.start_char:span.end_char] == span.quote


def test_missing_group_item_is_kept_without_inventing_a_reference():
    result = extract(document(
        "Related work [1,99] matters.", "References",
        "[1] J. Smith. Reliable Robot Navigation. 2020.",
    ))
    assert len(result.references) == 1
    assert [link.mapping_status for link in result.links] == ["resolved", "unresolved"]
    assert result.links[1].raw_target_token == "99"
    assert result.links[1].reference_entry_id is None


def test_sentence_ending_in_a_numeric_citation_is_not_an_author_initial():
    first = 'Collision avoidance prevents obstacles and collisions [1].'
    second = 'Energy consumption improves battery endurance and efficiency [1].'
    result = extract(document(first+' '+second, 'References',
        '[1] A. Lee. Navigation Study. 2020.'))
    assert len(result.mentions) == 2
    assert [[s.quote for s in mention.context_spans] for mention in result.mentions] == [[first], [second]]


def test_numbered_bibliography_keeps_author_continuations_in_the_numbered_entry():
    result = extract(document('Earlier work [3,12] is relevant.', 'References',
        '[3] M. Mondal, S. Ramasamy, and J.-\nP. F. Reddinger, M. Childers, and P. Bhounsule, "A robust framework." 2024.',
        '[12] M. Andrychowicz, F. Wolski, and P. Welin-\nder, B. McGrew, and W. Zaremba, "Hindsight experience replay." 2017.'))
    assert [r.label for r in result.references] == ['3','12']
    assert [r.title for r in result.references] == ['A robust framework','Hindsight experience replay']
    assert all(link.mapping_status == 'resolved' for link in result.links)


def test_author_year_continuation_before_year_does_not_become_a_new_reference():
    result = extract(document('Prior work (Jullien et al., 2025; Li et al., 2023) matters.', 'References',
        'Jullien, S.; Deffayet, R.; and\nde Rijke, M. 2025. Distributional Reinforcement Learning. In UAI.',
        'Li, W.; Wang, Z.; and\nXu, N.; Fan, Z.\n2023. Modular robot design. In Robotics.'))
    assert len(result.references) == 2
    assert [r.year for r in result.references] == [2025,2023]
    assert result.references[0].authors[0] == 'Jullien, S'
    assert all(link.mapping_status == 'resolved' for link in result.links)


def test_author_year_citation_uses_the_first_author_not_an_arbitrary_coauthor():
    result = extract(document('We compare (Liu et al., 2023; Wang et al., 2023).', 'References',
        'Liu, C.; and Yang, J. 2023. Adaptive Navigation. In Robotics.',
        'Wang, Z.; and Liu, A. 2023. Interactive Planning. In Robotics.'))
    assert [link.mapping_status for link in result.links] == ['resolved','resolved']
    assert [link.reference_entry_id for link in result.links] == [r.id for r in result.references]


def test_coauthor_alone_does_not_create_a_bibliography_match():
    result = extract(document('Prior work (Liu et al., 2023) matters.', 'References',
        'Wang, Z.; and Liu, A. 2023. Interactive Planning. In Robotics.'))
    assert result.links[0].mapping_status == 'unresolved'


def test_author_year_marker_can_cross_saved_blocks_without_losing_source_context():
    parsed = document('Prior work (Guo et al.', '2024; Lin, McConnell, and Englot 2023) matters.',
        'References', 'Guo, T.; and Chen, X. 2024. Multi-agent Survey. In Robotics.',
        'Lin, X.; McConnell, J.; and Englot, B. 2023. Navigation. In Robotics.')
    result = extract(parsed)
    assert len(result.mentions) == 1
    mention = result.mentions[0]
    assert [p.block_id for p in mention.source_spans] == ['b0','b1']
    assert [p.quote for p in mention.source_spans] == ['(Guo et al.','2024; Lin, McConnell, and Englot 2023)']
    assert [link.mapping_status for link in result.links] == ['resolved','resolved']
    assert any('Prior work' in p.quote for p in mention.context_spans)
    assert any('matters.' in p.quote for p in mention.context_spans)
    for p in mention.source_spans+mention.context_spans:
        assert parsed.block(p.block_id).text[p.start_char:p.end_char] == p.quote


def test_cross_block_numeric_marker_preserves_other_occurrences_and_math_filter():
    result = extract(document('A method [1,', '2] is useful, unlike [3].',
        'The array [1,', '2] stores dimensions.', 'References',
        '[1] J. Smith. First Study. 2020.', '[2] K. Jones. Second Study. 2021.',
        '[3] M. Lee. Third Study. 2022.'))
    assert sorted(m.marker_text for m in result.mentions) == ['[1, 2]','[3]']
    assert all(link.mapping_status == 'resolved' for link in result.links)


def test_unclosed_body_marker_does_not_consume_a_bibliography_or_new_section():
    result = extract(document('An unfinished citation (Smith et al.', 'Appendix',
        '2020) is not part of the prior sentence.', 'References',
        'Smith, J. 2020. Study. In Robotics.'))
    assert not result.mentions


def test_an_earlier_unclosed_aside_does_not_duplicate_a_later_cross_block_citation():
    result = extract(document('A separate unfinished aside (see Figure',
        'Prior work (Smith et al.,', '2020) matters.', 'References',
        'Smith, J. 2020. Study. In Robotics.'))
    assert len(result.mentions) == 1
    assert len(result.links) == 1
    assert [p.block_id for p in result.mentions[0].source_spans] == ['b1','b2']


def test_an_undated_reference_does_not_take_the_next_entrys_year_and_title():
    result = extract(document('Prior work (Jones, 2020) matters.', 'References',
        'Smith, J. n.d. Undated Study. In Robotics.',
        'Jones, K. 2020. Dated Study. In Robotics.'))
    assert len(result.references) == 2
    assert result.references[0].year is None
    assert result.references[0].title == 'Undated Study'
    assert result.references[1].year == 2020
    assert result.links[0].reference_entry_id == result.references[1].id


@pytest.mark.parametrize('raw', ['Smith, N. D. 2020. Navigation. In Robotics.',
    'Smith, J.; Davis, N. D. 2020. Navigation. In Robotics.',
    '[1] N. D. Smith. Navigation. 2020.'])
def test_author_initials_nd_do_not_override_an_explicit_publication_year(raw):
    from paper_assistant.citations.extraction import reference_fields
    fields = reference_fields(raw)
    assert fields['year'] == 2020
    assert fields['title'] == 'Navigation'


def test_parenthesized_uppercase_undated_marker_is_not_an_author_initial():
    from paper_assistant.citations.extraction import reference_fields
    fields = reference_fields('Smith, J. (N.D.). Navigation. In Robotics.')
    assert fields['year'] is None
    assert fields['title'] == 'Navigation'


def test_narrative_compound_surname_is_not_truncated_into_another_author():
    result = extract(document('Van den Berg et al. (2008) proposed this.', 'References',
        'Van den Berg, J.; Guy, S. 2008. Reciprocal Navigation. In Robotics.',
        'Berg, K.; Smith, J. 2008. Unrelated Study. In Robotics.'))
    assert len(result.mentions) == 1
    assert result.mentions[0].marker_text == 'Van den Berg et al. (2008)'
    assert result.links[0].reference_entry_id == result.references[0].id


def test_lowercase_compound_surname_is_recognized_in_parenthetical_citation():
    result = extract(document('Prior work (de Vries et al., 2020) matters.', 'References',
        'de Vries, J.; Smith, K. 2020. Navigation. In Robotics.'))
    assert len(result.mentions) == 1
    assert result.links[0].mapping_status == 'resolved'


def test_hidden_layer_sizes_are_not_bibliographic_citations():
    result = extract(document('The policy uses three hidden layers of sizes [256, 256, 128].',
        'References', '[1] J. Smith. Navigation. 2020.'))
    assert not result.mentions


def test_author_year_parenthetical_narrative_and_suffix():
    result = extract(document(
        "Prior studies (Smith et al., 2020a; Jones, 2021) explored this.",
        "Smith et al. (2020b) used a different setting.",
        "References",
        "Smith, J.; Green, M. 2020a. Reliable Robot Navigation. In Robotics.",
        "Smith, J.; Green, M. 2020b. Safer Robot Navigation. In Robotics.",
        "Jones, K. 2021. Robust Control. In Robotics.",
    ))
    assert [r.year_suffix for r in result.references] == ["a", "b", None]
    assert len(result.mentions) == 2
    assert len(result.links) == 3
    assert all(link.mapping_status == "resolved" for link in result.links)
    assert result.references[0].title == "Reliable Robot Navigation"


def test_same_surname_and_year_remains_ambiguous():
    result = extract(document(
        "Earlier findings (Smith, 2020) differ.", "References",
        "Smith, J. 2020. First Study. In Robotics.",
        "Smith, K. 2020. Second Study. In Robotics.",
    ))
    assert len(result.links) == 1
    assert result.links[0].mapping_status == "ambiguous"
    assert len(result.links[0].candidate_reference_ids) == 2


def test_reference_continuation_across_blocks_retains_exact_spans():
    parsed = document(
        "We use the prior method [1].", "References",
        '[1] J. Smith, "Reliable Robot Navigation,"',
        "IEEE Robotics, vol. 3, pp. 1-9, 2020.",
        "doi:10.1234/navigation.2020.42",
    )
    result = extract(parsed)
    assert len(result.references) == 1
    ref = result.references[0]
    assert ref.title == "Reliable Robot Navigation"
    assert ref.year == 2020
    assert ref.doi == "10.1234/navigation.2020.42"
    assert len(ref.source_spans) == 3
    assert all(parsed.block(s.block_id).text[s.start_char:s.end_char] == s.quote
               for s in ref.source_spans)


def test_several_references_in_one_normalized_block():
    result = extract(document(
        "Earlier work [1,2] is useful.", "References",
        "[1] J. Smith. First Method. 2020.\n[2] K. Jones. Second Method. 2021.",
    ))
    assert [r.label for r in result.references] == ["1", "2"]
    assert len(result.mentions) == 1
    assert all(link.mapping_status == "resolved" for link in result.links)


@pytest.mark.parametrize("prefix", ["The array", "The vector", "The interval"])
def test_mathematical_brackets_are_not_confirmed_citations(prefix: str):
    result = extract(document(
        f"{prefix} [1,2] has two values.", "References",
        "[1] J. Smith. First Method. 2020.", "[2] K. Jones. Second Method. 2021.",
    ))
    assert not result.mentions


def test_reference_section_ends_at_appendix_and_can_restart():
    result = extract(document(
        "A result [1] is used.", "References", "[1] J. Smith. Main Study. 2020.",
        "Appendix", "An extra result [1] is discussed.", "References",
        "[1] K. Jones. Appendix Study. 2021.",
    ))
    assert len(result.references) == 2
    assert len(result.mentions) == 2
    assert result.references[0].bibliography_scope != result.references[1].bibliography_scope


def test_absent_bibliography_reports_unresolved_and_preserves_body():
    parsed = document("We use prior work [12] without an available list.")
    result = extract(parsed)
    assert not result.references
    assert len(result.mentions) == 1
    assert result.links[0].mapping_status == "unresolved"
    assert result.diagnostics


def test_range_expansion_is_bounded():
    result = extract(document("Many methods [1-999999] are discussed."))
    assert len(result.links) <= 100
    assert any("range" in d.lower() or "limit" in d.lower() for d in result.diagnostics)


def test_unicode_offsets_and_long_context_are_valid():
    parsed = document("机器人😀的研究 [1] 给出了结果。" + "x"*2500, "References",
                      "[1] J. Smith. Study. 2020.")
    result = extract(parsed)
    assert len(result.mentions) == 1
    for span in result.mentions[0].context_spans:
        assert len(span.quote) <= 2000
        assert parsed.block(span.block_id).text[span.start_char:span.end_char] == span.quote


def test_compressed_author_names_and_letterspaced_heading():
    result = extract(document(
        "Priorwork(Liuetal.2023;Baietal.2025)exploresthis.", "R EFERENCES",
        "Liu,C.;etal.2023. Adaptive Risk Tendency. In Robotics.",
        "Bai,D.;Singh,I.;andThomason,J.2025. TwoStep. In Robotics.",
    ))
    assert len(result.references) == 2
    assert len(result.links) == 2
    assert all(link.mapping_status == "resolved" for link in result.links)


def test_compound_surname_matches_spacing_variation():
    result = extract(document(
        "Prior work (Van den Berg et al., 2008) is relevant.", "References",
        "VandenBerg,J.;Guy,S.2008. Reciprocal Navigation. In Robotics.",
    ))
    assert len(result.links) == 1
    assert result.links[0].mapping_status == "resolved"


def test_funding_years_and_zero_based_arrays_are_not_citations():
    result = extract(document(
        "Supported by (GrantNo.2024ABC) and normalized to [0,1].",
        "The hidden layer sizes are [256,128].", "References",
        "[1] J. Smith. Study. 2020.",
    ))
    assert not result.mentions

@pytest.mark.parametrize('heading', ['8 References', '8. References', 'R e f e r e n c e s'])
def test_review_numbered_and_letterspaced_reference_heading(heading):
    parsed = document('Prior work [1].', heading, '[1] J. Smith. Study. 2020.')
    before = parsed.model_dump()
    result = extract(parsed)
    assert len(result.references) == 1
    assert result.links[0].mapping_status == 'resolved'
    assert parsed.model_dump() == before
    for item in [*result.references, *result.mentions]:
        for source in item.source_spans:
            assert parsed.block(source.block_id).text[source.start_char:source.end_char] == source.quote


def test_review_apa_parenthesized_year_title():
    from paper_assistant.citations.extraction import reference_fields
    fields = reference_fields('Smith, J. (2020). Reliable Robot Navigation. Journal of Robotics.')
    assert fields['title'] == 'Reliable Robot Navigation'
    assert fields['authors'] == ['Smith, J']
    assert fields['year'] == 2020
    assert fields['venue'] == 'Journal of Robotics'


def test_review_assignment_array_is_not_reference_but_method_group_is():
    body = 'Let x = [1,2] denote the state. Method [1,2] is useful.'
    result = extract(document(body, 'References',
        '[1] J. Smith. First Study. 2020.', '[2] K. Jones. Second Study. 2021.'))
    assert len(result.mentions) == 1
    assert result.mentions[0].source_spans[0].start_char == body.rindex('[1,2]')
    assert [link.mapping_status for link in result.links] == ['resolved', 'resolved']

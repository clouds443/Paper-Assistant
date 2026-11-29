"""A shared topic is insufficient to identify a bibliographic work."""
from datetime import UTC, datetime

from paper_assistant.citations.matching import confirmed_candidate, rank_candidates
from paper_assistant.schemas.citations import ReferenceEntryView
from paper_assistant.schemas.papers import PaperSummary


def reference(**overrides):
    return ReferenceEntryView(
        id="ref", snapshot_id="snapshot", ordinal=0,
        raw_text="J. Smith. Reliable Robot Navigation. 2020.",
        **({"title": "Reliable Robot Navigation", "authors": ["J. Smith"], "year": 2020}
           | overrides),
    )


def paper(**overrides):
    return PaperSummary(**({
        "paper_id": "paper", "project_id": "project", "title": "Reliable Robot Navigation",
        "authors": ["J. Smith"], "year": 2020, "created_at": datetime(2026, 1, 1, tzinfo=UTC),
    } | overrides))


def test_shared_topic_does_not_become_a_bibliographic_candidate():
    assert rank_candidates(reference(), [paper(title="Source Navigation", authors=[], year=None)]) == []


def test_exact_title_without_author_is_candidate_but_not_confirmed():
    candidates = rank_candidates(reference(), [paper(authors=[], year=None)])
    assert len(candidates) == 1
    assert confirmed_candidate(candidates) is None


def test_identifier_conflict_prevents_auto_match_even_for_same_title():
    candidates = rank_candidates(reference(doi="10.1234/a"), [paper(doi="10.1234/b")])
    assert candidates
    assert confirmed_candidate(candidates) is None


def test_unique_identifier_matches_and_duplicate_records_remain_ambiguous():
    ref = reference(doi="https://doi.org/10.1234/A.")
    papers = [paper(doi="10.1234/a")]
    assert confirmed_candidate(rank_candidates(ref, papers)) == ("paper", "doi")
    papers.append(paper(paper_id="duplicate", doi="10.1234/a"))
    assert confirmed_candidate(rank_candidates(ref, papers)) is None


def test_review_known_given_name_conflicts_never_confirm():
    for other in ['Karen Smith', 'James Smith', 'K. Smith']:
        candidates = rank_candidates(reference(authors=['John Smith']), [paper(authors=[other])])
        assert candidates
        assert 'author_conflict' in candidates[0].reasons
        assert confirmed_candidate(candidates) is None


def test_review_compatible_initials_and_full_names_keep_reasonable_matches():
    for left, right in [('J. Smith', 'John Smith'), ('Smith, J.', 'John Smith'),
                        ('John Smith', 'John Smith')]:
        candidates = rank_candidates(reference(authors=[left]), [paper(authors=[right])])
        assert confirmed_candidate(candidates) == ('paper', 'title_author_year')


def test_review_surname_alone_remains_candidate_without_identity():
    candidates = rank_candidates(reference(authors=['Smith']), [paper(authors=['John Smith'])])
    assert candidates
    assert confirmed_candidate(candidates) is None


def test_review_identifier_identity_survives_author_metadata_conflict():
    for identifiers, method in [({'doi': '10.1234/a'}, 'doi'),
                                ({'arxiv_id': '2401.12345'}, 'arxiv')]:
        candidates = rank_candidates(reference(authors=['John Smith'], **identifiers),
                                     [paper(authors=['Karen Smith'], **identifiers)])
        assert 'author_conflict' in candidates[0].reasons
        assert confirmed_candidate(candidates) == ('paper', method)


def test_review_matching_identifier_with_other_identifier_conflict_stays_unconfirmed():
    candidates = rank_candidates(reference(doi='10.1234/a', arxiv_id='2401.12345'),
                                 [paper(doi='10.1234/a', arxiv_id='2401.54321')])
    assert 'identifier_conflict' in candidates[0].reasons
    assert confirmed_candidate(candidates) is None

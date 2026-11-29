"""Conservative paper identity matching; ranking alone never confirms identity."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from paper_assistant.citations.extraction import author_keys, normalized_identity
from paper_assistant.schemas.citations import PaperMatchCandidate, ReferenceEntryView
from paper_assistant.schemas.papers import PaperSummary

MATCHER_VERSION = "1.0.1"
CANDIDATE_MIN_SCORE = 0.6


def normalized_doi(value: str | None) -> str:
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value or "",
                  flags=re.I).strip().rstrip(".,;)]}").casefold()


def normalized_arxiv(value: str | None) -> str:
    return re.sub(r"v\d+$", "", re.sub(
        r"^(?:https?://arxiv\.org/(?:abs|pdf)/|arxiv:\s*)", "", value or "",
        flags=re.I).removesuffix(".pdf")).strip().casefold()


def _author_identity(authors: list[str]) -> list[tuple[str, list[str]]]:
    identities = []
    for author in authors:
        if "," in author:
            surname, given = author.split(",", 1)
            names = normalized_identity(given).split()
        else:
            words = normalized_identity(author).split()
            surname = words[-1] if words else ""
            names = words[:-1]
        identities.append((normalized_identity(surname), names))
    return identities


def _author_evidence(left: list[str], right: list[str]) -> tuple[bool, bool]:
    """Surname recall is separate from known compatible given-name evidence."""
    compatible = conflict = False
    for surname, given in _author_identity(left):
        for other_surname, other_given in _author_identity(right):
            if surname != other_surname or not given or not other_given:
                continue
            disagrees = any(a != b and ((len(a) > 1 and len(b) > 1) or a[0] != b[0])
                            for a, b in zip(given, other_given, strict=False))
            conflict |= disagrees
            compatible |= not disagrees
    return compatible, conflict


def rank_candidates(reference: ReferenceEntryView, papers: list[PaperSummary], *,
                    query: str | None = None, limit: int = 20) -> list[PaperMatchCandidate]:
    candidates = []
    ref_title = normalized_identity(reference.title or "")
    ref_authors = author_keys(reference.authors)
    for paper in papers:
        reasons = []
        title = normalized_identity(paper.title)
        score = SequenceMatcher(None, ref_title, title).ratio()*.7 if ref_title else 0.0
        doi_equal = bool(normalized_doi(reference.doi) and
                         normalized_doi(reference.doi) == normalized_doi(paper.doi))
        arxiv_equal = bool(normalized_arxiv(reference.arxiv_id) and
                           normalized_arxiv(reference.arxiv_id) == normalized_arxiv(paper.arxiv_id))
        identifier_conflict = bool(
            (reference.doi and paper.doi and normalized_doi(reference.doi) != normalized_doi(paper.doi))
            or (reference.arxiv_id and paper.arxiv_id
            and normalized_arxiv(reference.arxiv_id) != normalized_arxiv(paper.arxiv_id))
        )
        if doi_equal:
            reasons.append("doi")
            score = 1.0
        if arxiv_equal:
            reasons.append("arxiv")
            score = max(score, .99)
        if identifier_conflict:
            reasons.append("identifier_conflict")
        if ref_title and ref_title == title:
            reasons.append("exact_title")
        if ref_authors & author_keys(paper.authors):
            reasons.append("author_surname")
            score += .2
        author_compatible, author_conflict = _author_evidence(reference.authors, paper.authors)
        if author_compatible:
            reasons.append("author")
        if author_conflict:
            reasons.append("author_conflict")
        if reference.year is not None and reference.year == paper.year:
            reasons.append("year")
            score += .1
        if query:
            haystack = normalized_identity(" ".join([
                paper.title, *paper.authors, paper.doi or "", paper.arxiv_id or "",
                str(paper.year or ""),
            ]))
            terms = normalized_identity(query).split()
            if not terms or not all(term in haystack for term in terms):
                continue
            reasons.append("query")
        elif score < CANDIDATE_MIN_SCORE:
            continue
        candidates.append(PaperMatchCandidate(
            paper_id=paper.paper_id, title=paper.title, authors=paper.authors,
            year=paper.year, doi=paper.doi, arxiv_id=paper.arxiv_id,
            score=min(score, 1.0), reasons=reasons, versions=paper.versions,
        ))
    return sorted(candidates, key=lambda c: (-c.score, c.title, c.paper_id))[:limit]


def confirmed_candidate(candidates: list[PaperMatchCandidate]) -> tuple[str, str] | None:
    strong = [candidate for candidate in candidates
              if "identifier_conflict" not in candidate.reasons and (
                  "doi" in candidate.reasons or "arxiv" in candidate.reasons
                  or ("author_conflict" not in candidate.reasons
                      and {"exact_title", "author", "year"} <= set(candidate.reasons)))]
    if len(strong) != 1:
        return None
    selected = strong[0]
    method = "doi" if "doi" in selected.reasons else (
        "arxiv" if "arxiv" in selected.reasons else "title_author_year")
    return selected.paper_id, method

"""Derived bibliography fields. All source offsets and quotes stay in the extractor."""
# ruff: noqa: RUF001 -- bibliography punctuation includes typographic dashes and apostrophes.
from __future__ import annotations

import re
from collections.abc import Iterable, Set

from paper_assistant.documents.text_normalization import lexical_words
from paper_assistant.schemas.citations import CitationSpan
from paper_assistant.schemas.documents import ParsedBlock

_WORD = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*")
_WRAP = re.compile(r"([A-Za-z]+)-[ \t]*\r?\n[ \t]*([a-z]+)")


def reference_vocabulary(blocks: Iterable[ParsedBlock]) -> set[str]:
    """Independent, intact spellings can disambiguate names absent from the lexicon."""
    return {word.casefold() for block in blocks for word in _WORD.findall(block.raw_text or block.text)}


def _reflow(text: str, document_words: Set[str]) -> str:
    def join(match: re.Match[str]) -> str:
        left, right = match.groups()
        if right in {"and", "or"}:
            return f"{left}- {right}"
        solid, hyphenated = (left + right).lower(), (left + "-" + right).lower()
        if hyphenated in document_words:
            return left + "-" + right
        if solid in document_words or (solid in lexical_words() and hyphenated not in lexical_words()):
            return left + right
        return left + "-" + right

    text = re.sub(r"\u00ad\s*", "", text)
    return " ".join(_WRAP.sub(join, text).split())


def reference_field_text(parts: list[CitationSpan], document_words: Set[str]) -> str:
    """Use physical PDF line breaks without re-splitting words joined by the base parser."""
    chunks = []
    previous: CitationSpan | None = None
    for part in parts:
        # Adjacent normalized offsets within one block already share a word when
        # normalization removed a discretionary hyphen and its physical newline.
        adjacent = (previous is not None and previous.block_id == part.block_id
                    and previous.end_char == part.start_char)
        if previous and (not adjacent or previous.quote.endswith("-")):
            chunks.append("\n")
        chunks.append(part.quote)
        previous = part
    return _reflow("".join(chunks), document_words)


_SURNAME_WORD = r"[^\W\d_]+(?:['’\-][^\W\d_]+)*"
_INVERTED_NAME = rf"{_SURNAME_WORD}(?:\s+{_SURNAME_WORD})*,\s*(?:[A-ZÀ-ÖØ-Þ]\.(?:[ -]?))+"
_NAME_LIST = re.compile(rf"{_INVERTED_NAME}(?:\s*[,;]\s*(?:(?:and|&)\s+)?{_INVERTED_NAME})*"
                        r"(?:,\s*et al\.)?")
_NAME_ITEM = re.compile(_INVERTED_NAME)
DOI = re.compile(r"\b10\.\d{4,9}/[^\s<>]+", re.I)
_DOI_TAIL = re.compile(r"(?:\bdoi\s*:\s*)?" + DOI.pattern + r"\s*$", re.I)
_URL = re.compile(
    r"\b(?:https?://|www\.\s*)"
    # A printed host can have a space after each period, before the URL path.
    r"(?:(?:[\w-]+\.\s*)+[A-Za-z]{2,63}(?=/))?"
    r"(?:\.\s+(?:html?|pdf|aspx?|php)\b|[^\s<>\"“”])+",
    re.I,
)
_PAREN_YEAR = re.compile(r"\((?:[A-Za-z]+\s+)?((?:18|19|20|21)\d{2})([a-z]?)\)\s*[.,]?\s*$")
_YEAR_TAIL = re.compile(r"[,;]\s*((?:18|19|20|21)\d{2})([a-z]?)\s*[.,]?\s*$")
_VOLUME = re.compile(r"\s+(\d+)\s*(?:\(\s*([\w-]+)\s*\))?\s*,\s*(\d+(?:\s*[-–—]\s*\d+)?)$")
_VENUE_PREFIX = re.compile(r"(?:In:|IEEE\b|ACM\b|Journal\b|Proceedings\b|arXiv\b)", re.I)


def _title_end(text: str) -> int:
    for stop in re.finditer(r"[.!?](?=\s|$)", text):
        before, following = text[:stop.start()], text[stop.end():].lstrip()
        if (stop[0] == "." and following and not _VENUE_PREFIX.match(following)
                and re.search(r"\b(?:[A-Za-z]|e\.g|i\.e|vs|Dr|Mr|Prof|Fig|Eq)\Z", before, re.I)):
            continue
        return stop.end() if stop[0] in "?!" else stop.start()
    return len(text)


def colon_reference(value: str) -> dict[str, object] | None:
    """Parse an inverted author list followed by a colon, as used by Springer."""
    names, separator, rest = value.partition(":")
    if not separator or not _NAME_LIST.fullmatch(names.strip()):
        return None
    authors = [m[0].strip() for m in _NAME_ITEM.finditer(names)]
    rest = rest.strip()
    address = _URL.search(rest)
    url = None
    if address:
        printed = address[0].rstrip(".,;:)]}")
        url = "".join(printed.split())
        # Keep the surrounding punctuation, including the title/venue boundary.
        rest = rest[:address.start()].rstrip(" :,") + rest[address.start() + len(printed):]
    rest = _DOI_TAIL.sub("", rest).rstrip()
    date = _PAREN_YEAR.search(rest) or _YEAR_TAIL.search(rest)
    if date:
        rest = rest[:date.start()].strip()
    end = 0 if rest.lower().startswith("in:") else _title_end(rest)
    title = rest[:end].strip(" ,.:")
    if title.startswith(("“", '"')) and title.endswith(("”", '"')):
        title = title[1:-1].rstrip(".,")
    venue = rest[end:].strip(" ,.")
    fields: dict[str, object] = {"authors": authors, "title": title or None,
                                 "year": int(date[1]) if date else None,
                                 "year_suffix": date[2] or None if date else None, "url": url}
    if venue.lower().startswith("in:"):
        venue = re.split(r"\.\s+pp?\.\s*\d", venue[3:].strip(), maxsplit=1, flags=re.I)[0]
    elif volume := _VOLUME.search(venue):
        fields.update(zip(("volume", "issue", "pages"), volume.groups(), strict=True))
        venue = venue[:volume.start()]
    elif re.match(r"arXiv preprint\s+arXiv:", venue, re.I):
        venue = venue.split(" ", 2)[0] + " preprint"
    fields["venue"] = venue or None
    return fields

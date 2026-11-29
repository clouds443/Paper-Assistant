"""Deterministic bibliography extraction against immutable ParsedBlock text.

Matching normalization never changes saved source spans. Ambiguity is data, not
a reason to invent a bibliography record or silently pick an author.
"""
# ruff: noqa: RUF001 -- citation typography is intentionally recognized verbatim.
from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

from paper_assistant.citations.reference_metadata import (
    DOI,
    colon_reference,
    reference_field_text,
    reference_vocabulary,
)
from paper_assistant.citations.windows import cross_block_windows
from paper_assistant.schemas.citations import (
    CitationLinkView,
    CitationMentionView,
    CitationSpan,
    ReferenceEntryView,
)
from paper_assistant.schemas.documents import ParsedBlock, ParsedDocument

EXTRACTOR_VERSION = "1.0.10"
_HEADING = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s*)?(?:references|bibliography|参考文献)\s*[:：]?$", re.I
)
_NUMBER_START = re.compile(r"^\s*(?:\[(\d{1,5})\]|(\d{1,3})[.)]?)\s+")
_NUMBER_MARKER = re.compile(r"\[\s*\d+(?:\s*[-–—]\s*\d+)?"
                            r"(?:\s*[,;，]\s*\d+(?:\s*[-–—]\s*\d+)?)*\s*\]")
_YEAR = re.compile(r"(?<!\d)((?:18|19|20|21)\d{2})([a-z]?)(?!\d)")
_UNDATED = re.compile(r"(?<!\w)(?:n\.\s*d\.|\((?i:n\.\s*d\.)\))(?!\w)")
_ARXIV = re.compile(r"(?:arxiv\s*:?\s*|arxiv\.org/(?:abs|pdf)/)"
                    r"(\d{4}\.\d{4,5}(?:v\d+)?)", re.I)
_NAME = r"[A-ZÀ-ÖØ-Þ][\w'’.-]+"
_SURNAME = (rf"(?:(?:[Vv]an|[Vv]on|[Dd]e|[Dd]el|[Dd]a|[Dd]os|[Dd]u|[Ll]e|[Ll]a|[Tt]en|[Tt]er)"
            rf"\s+(?:(?:den|der|de|la)\s+)?)?{_NAME}")
_NARRATIVE = re.compile(
    rf"\b({_SURNAME}(?:\s+(?:and|&)\s+{_SURNAME})?(?:\s+et\s+al\.)?)"
    r"\s*\(((?:18|19|20|21)\d{2}[a-z]?(?:\s*[,;]\s*(?:(?:18|19|20|21)\d{2})?[a-z]?)*?)\)"
)
_PARENTHETICAL = re.compile(r"\(([^()]{2,500})\)")
_MATH_PREFIX = re.compile(r"\b(?:array|vector|interval|matrix|indices|index|range)"
                          r"\s*(?:is|equals|=|:)?\s*$"
                          r"|\b(?:normalized|(?:hidden\s+)?layers?\s+(?:of\s+)?sizes?|dimensions|shape)"
                          r"\s*(?:to|are|is|=|:)?\s*$"
                          r"|\b(?:let\s+)?[a-z](?:_\w+)?\s*=\s*$", re.I)
_AUTHOR_START = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿ][\w'’.-]*(?:\s+[\w'’.-]+)*,"
                           r"\s*(?:[A-Z]\.|\b[A-Z]\b)")
_ABBREVIATIONS = {"al", "fig", "eq", "vol", "pp", "dr", "mr", "mrs", "prof", "vs"}
_LICENSE_FOOTER = re.compile(r"^\s*authorized\s*licensed\s*use\s*limited\s*to:"
    r"|^\s*(?:downloaded|wnloaded)\s*on\b.*\bIEEE\s*Xplore\.\s*Restrictions\s*apply\.\s*$",re.I)


@dataclass
class ExtractionResult:
    references: list[ReferenceEntryView] = field(default_factory=list)
    mentions: list[CitationMentionView] = field(default_factory=list)
    links: list[CitationLinkView] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)


def stable_id(snapshot_id: str, kind: str, identity: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"citation:{snapshot_id}:{kind}:{identity}"))


def normalized_identity(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return " ".join(re.findall(r"\w+", "".join(c for c in decomposed
                                               if not unicodedata.combining(c))))


def author_keys(authors: list[str]) -> set[str]:
    keys: set[str] = set()
    for author in authors:
        value = re.sub(r"\bet\s+al\.?", "", author, flags=re.I).strip(" ,;.")
        if "," in value:
            surname = value.split(",", 1)[0]
        else:
            words = re.findall(r"[\w'’-]+", value)
            surname = words[-1] if words else ""
        if surname:
            surname = re.sub(r"^and(?:\s+|(?=[A-Z]))", "", surname)
            keys.add(normalized_identity(surname).replace(" ", ""))
    return keys


def span(block: ParsedBlock, start: int, end: int) -> CitationSpan:
    return CitationSpan(page_index=block.page_index, block_id=block.block_id,
                        start_char=start, end_char=end, quote=block.text[start:end])


def _source_lines(block: ParsedBlock) -> list[CitationSpan]:
    """Recover physical line boundaries without modifying normalized block text."""
    if not block.text:
        return []
    raw = block.raw_text or block.text
    mapping = block.raw_to_normalized
    result = []
    raw_start = 0
    for raw_line in raw.splitlines(keepends=True):
        raw_end = raw_start + len(raw_line.rstrip("\r\n"))
        if mapping is not None:
            indices = [i for i, raw_i in enumerate(mapping) if raw_start <= raw_i < raw_end]
            start, end = (indices[0], indices[-1]+1) if indices else (0, 0)
        else:
            start, end = raw_start, min(raw_end, len(block.text))
        while start < end and block.text[start].isspace():
            start += 1
        while end > start and block.text[end-1].isspace():
            end -= 1
        if end > start:
            # A PDF block may have lost its physical newlines; split explicit labels too.
            starts = [m.start() for m in re.finditer(r"(?<!\S)\[\d{1,5}\]\s+(?=\S)",
                                                    block.text[start:end])]
            boundaries = sorted({0, *starts, end-start})
            for left, right in pairwise(boundaries):
                a, b = start+left, start+right
                while b > a and block.text[b-1].isspace():
                    b -= 1
                if b > a:
                    result.append(span(block, a, b))
        raw_start += len(raw_line)
    return result or [span(block, 0, len(block.text))]


def _reading_blocks(parsed: ParsedDocument) -> list[ParsedBlock]:
    """Re-establish column order; the base parser's final draft order is geometric."""
    page_lookup = {p.page_index: p for p in parsed.pages}

    def key(block: ParsedBlock) -> tuple[int, int, float, float]:
        page = page_lookup.get(block.page_index)
        if page and page.rotation in {90, 270}:
            return (block.page_index, 0,
                    -block.bbox.x0 if page.rotation == 90 else block.bbox.x0,
                    block.bbox.y0)
        column = 0
        if page and page.diagnostics.column_count > 1:
            column = int(block.bbox.x0 >= page.width*.48)
        if page and page.rotation == 180:
            if page.diagnostics.column_count > 1:
                column = 1-column
            return block.page_index, column, -block.bbox.y0, -block.bbox.x0
        return block.page_index, column, block.bbox.y0, block.bbox.x0

    return sorted(parsed.blocks, key=key)


def _page_furniture(block: ParsedBlock, page_height: float, page_width: float) -> bool:
    if page_height <= 0 or block.bbox.y0 < page_height*.92:
        return False
    centered_number = (block.bbox.x0 <= page_width*.53 and block.bbox.x1 >= page_width*.47
        and re.fullmatch(r"\d+(?:\s+\d+)*",block.text.strip()))
    return bool(_LICENSE_FOOTER.search(block.text) or centered_number)


def _running_headers(parsed: ParsedDocument) -> set[str]:
    """Recognize recurring standalone blocks at the top of different pages."""
    pages = {p.page_index: p for p in parsed.pages}
    top = {p.page_index: p.height for p in parsed.pages}
    for block in parsed.blocks:
        top[block.page_index] = min(top.get(block.page_index, block.bbox.y0), block.bbox.y0)
    candidates: dict[tuple[int, str], list[ParsedBlock]] = {}
    for block in parsed.blocks:
        page = pages.get(block.page_index)
        if (page is None or block.kind != "text" or block.bbox.y0 > page.height * .13
                or block.bbox.y0 > top[block.page_index] + 2
                or len((block.raw_text or block.text).strip().splitlines()) != 1):
            continue
        # Mirrored running heads may put the page number before or after the text.
        signature = re.sub(r"^\d+(?=\s|$)|(?<=\s)\d+$", "#", block.text.strip())
        key = (round(block.bbox.y0 / 2), signature)
        candidates.setdefault(key, []).append(block)
    return {b.block_id for group in candidates.values() if len({b.page_index for b in group}) > 1
            for b in group}


def _numbered_reference_heading(text: str) -> bool:
    """A bracketed label, or a number followed by an author, can open an entry."""
    label = _NUMBER_START.match(text)
    if label is None:
        return False
    author_text = text[label.end():]
    return bool(label.group(1) or _AUTHOR_START.match(author_text)
                or re.match(rf"(?:[A-Z]\.\s*)+{_SURNAME}\b", author_text))


def _split_authors(value: str) -> list[str]:
    value = value.strip(" ,.;:，")
    if not value:
        return []
    if ";" in value:
        return [s.strip(" ,.") for s in value.split(";") if s.strip(" ,.")]
    # Preserve surname, initials together.
    surname_initial = re.findall(rf"{_NAME},\s*(?:[A-Z]\.\s*)+", value)
    if surname_initial:
        return [s.strip(" ,.") for s in surname_initial]
    return [s.strip(" ,.") for s in re.split(r",\s*(?=(?:[A-Z]\.\s*)+[A-Z])"
                                            r"|\s+(?:and|&)\s+", value) if s.strip(" ,.")]


def _sentence_end(value: str) -> int:
    for match in re.finditer(r"\.(?:\s+|$)", value):
        words = re.findall(r"[\w'-]+", value[:match.start()])
        if words and (len(words[-1]) == 1 or words[-1].casefold() in _ABBREVIATIONS):
            continue
        return match.start()
    return len(value)


def reference_fields(raw: str) -> dict[str, object]:
    """Conservative fields; raw entry and its provenance remain authoritative."""
    value = _NUMBER_START.sub("", raw).strip()
    doi_match = DOI.search(value)
    arxiv_match = _ARXIV.search(value)
    colon_fields = colon_reference(value)
    if colon_fields is not None:
        colon_fields["doi"] = doi_match.group(0).rstrip(".,;)]}") if doi_match else None
        colon_fields["arxiv_id"] = arxiv_match.group(1) if arxiv_match else None
        return colon_fields
    years = list(_YEAR.finditer(value))
    year_match = years[0] if years and years[0].start() < 130 else (years[-1] if years else None)
    undated = _UNDATED.search(value[:130])
    if undated:
        year_match = None
    quote = re.search(r'["“]([^"”]+)["”]', value)
    title: str | None = None
    author_part = ""
    venue: str | None = None
    if quote:
        author_part = value[:quote.start()]
        title = quote.group(1).strip(" ,.")
        venue = value[quote.end():].strip(" ,.") or None
    elif (year_match or undated) and not _NUMBER_START.match(raw):
        date_match = year_match or undated
        assert date_match is not None
        author_part = value[:date_match.start()].rstrip(" (")
        rest = value[date_match.end():]
        if value[:date_match.start()].rstrip().endswith("("):
            rest = rest.removeprefix(")")
        rest = rest.lstrip(" .,:;")
        end = _sentence_end(rest)
        title = rest[:end].strip(" ,.") or None
        venue = rest[end:].strip(" ,.") or None
    else:
        # Numbered entries with unquoted titles: skip initials when finding the
        # author/title sentence boundary.
        end = _sentence_end(value)
        if end < len(value):
            author_part = value[:end]
            rest = value[end+1:].strip()
            title_end = _sentence_end(rest)
            candidate = rest[:title_end].strip(" ,.")
            if candidate and not _YEAR.fullmatch(candidate):
                title = candidate
            venue = rest[title_end:].strip(" ,.") or None
    fields: dict[str, object] = {
        "title": title, "authors": _split_authors(author_part),
        "year": int(year_match.group(1)) if year_match else None,
        "year_suffix": year_match.group(2) or None if year_match else None,
        "venue": venue,
        "doi": doi_match.group(0).rstrip(".,;)]}") if doi_match else None,
        "arxiv_id": arxiv_match.group(1) if arxiv_match else None,
    }
    return fields


def _context(block: ParsedBlock, start: int, end: int) -> list[CitationSpan]:
    left, right = 0, len(block.text)
    for match in re.finditer(r"[.!?。！？](?:\s+|(?=[^\x00-\x7f])|$)", block.text):
        words = re.findall(r"[\w'-]+", block.text[:match.start()])
        if (match.group(0).startswith(".") and words
                and ((len(words[-1]) == 1 and words[-1].isalpha())
                     or words[-1].casefold() in _ABBREVIATIONS)):
            continue
        if match.end() <= start:
            left = match.end()
        elif match.start() >= end:
            right = match.end()
            break
    while left < start and block.text[left].isspace():
        left += 1
    while right > end and block.text[right-1].isspace():
        right -= 1
    return [span(block, a, min(a+2000, right)) for a in range(left, right, 2000)]


def _numeric_tokens(marker: str, diagnostics: list[str]) -> list[str]:
    values: list[str] = []
    for item in re.split(r"[,;，]", marker.strip("[] ")):
        bounds = re.split(r"[-–—]", item.strip())
        if len(bounds) == 1:
            values.append(str(int(bounds[0])))
        else:
            low, high = int(bounds[0]), int(bounds[1])
            if high < low:
                diagnostics.append("invalid_reverse_range")
                continue
            if high-low+1 > 100 or len(values)+high-low+1 > 100:
                diagnostics.append("range_expansion_limit")
            values.extend(str(n) for n in range(low, min(high+1, low+100-len(values))))
        if len(values) >= 100:
            diagnostics.append("reference_group_limit")
            break
    return values[:100]


def _author_year_tokens(value: str) -> list[tuple[str, int, str, str]]:
    tokens = []
    for part in value.split(";"):
        years = list(_YEAR.finditer(part))
        if not years:
            continue
        author = part[:years[0].start()].strip(" ,")
        if not author or len(author.split()) > 8 or not re.match(_SURNAME, author):
            continue
        if re.search(r"\b(?:figure|table|equation|section|appendix|confidence|interval)\b",
                     author, flags=re.I):
            continue
        if normalized_identity(author).replace(" ", "").startswith("grantno"):
            continue
        author = re.sub(r"\s*et\s*al\.?\s*$", "", author, flags=re.I)
        key = normalized_identity(re.split(r"\s+(?:and|&)\s*|,", author)[0]).replace(" ", "")
        for year in years:
            tokens.append((key, int(year.group(1)), year.group(2),
                           f"{author}, {year.group(0)}"))
        # Handle (Smith, 2020a,b) without treating the suffix as another author.
        tail = part[years[-1].end():]
        for suffix in re.findall(r",\s*([a-z])\b", tail):
            tokens.append((key, int(years[-1].group(1)), suffix,
                           f"{author}, {years[-1].group(1)}{suffix}"))
    return tokens


class CitationExtractor:
    version = EXTRACTOR_VERSION

    def extract(self, parsed: ParsedDocument, *, snapshot_id: str,
                pdf_path: Path | None = None) -> ExtractionResult:
        if pdf_path is not None:
            from paper_assistant.citations.geometry import source_layout
            layout = source_layout(parsed, pdf_path)
            return layout.apply(self.extract(layout.parsed, snapshot_id=snapshot_id))
        result = ExtractionResult()
        heights = {page.page_index:page.height for page in parsed.pages}
        widths = {page.page_index:page.width for page in parsed.pages}
        headers = _running_headers(parsed)
        blocks = [b for b in _reading_blocks(parsed) if not _page_furniture(
            b,heights.get(b.page_index,0),widths.get(b.page_index,0))]
        body_scopes: dict[str, str] = {}
        reference_blocks: set[str] = set()
        scopes: list[str] = []
        current_scope = "main"
        in_references = False
        entries: list[tuple[str, str | None, list[CitationSpan]]] = []
        current_entry: tuple[str, str | None, list[CitationSpan]] | None = None
        for block in blocks:
            raw_lines = (block.raw_text or block.text).rstrip().splitlines()
            heading_line = raw_lines[-1] if raw_lines else ""
            whole_heading = _HEADING.fullmatch("".join(block.text.split()))
            if whole_heading or _HEADING.fullmatch("".join(heading_line.split())):
                preceding_body = not whole_heading and not in_references
                if preceding_body:
                    body_scopes[block.block_id] = current_scope
                if current_entry:
                    entries.append(current_entry)
                    current_entry = None
                if in_references:
                    current_scope = f"references_{len(scopes)+1}"
                scopes.append(current_scope)
                in_references = True
                if not preceding_body:
                    reference_blocks.add(block.block_id)
                continue
            if in_references and block.kind == "heading" and not _numbered_reference_heading(block.text):
                if current_entry:
                    entries.append(current_entry)
                    current_entry = None
                in_references = False
                current_scope = f"section_{len(scopes)+1}"
            if not in_references:
                body_scopes[block.block_id] = current_scope
                continue
            reference_blocks.add(block.block_id)
            if (block.block_id in headers or block.kind in {"figure", "table", "formula"}
                    or not block.text.strip()):
                continue
            for part in _source_lines(block):
                number = _NUMBER_START.match(part.quote)
                # A numbered bibliography is split by its labels. A continuation
                # author can look exactly like a new author-year record; before
                # the current record's year it is still part of that author list.
                current_text = " ".join(s.quote for s in current_entry[2]) if current_entry else ""
                author_entry = bool(_AUTHOR_START.match(part.quote)) and (
                    current_entry is None or (current_entry[1] is None and (
                    bool(_YEAR.search(current_text)) or bool(_UNDATED.search(current_text))
                    or _sentence_end(current_text) < len(current_text))))
                if number or author_entry or current_entry is None:
                    if current_entry:
                        entries.append(current_entry)
                    label = (number.group(1) or number.group(2)) if number else None
                    current_entry = (current_scope, label, [part])
                elif current_entry:
                    current_entry[2].append(part)
        if current_entry:
            entries.append(current_entry)
        if not scopes:
            result.diagnostics.append("bibliography_region_not_found")
        document_words = reference_vocabulary(blocks) if entries else set()
        for ordinal, (scope, label, parts) in enumerate(entries):
            raw = "\n".join(s.quote for s in parts)
            fields = reference_fields(reference_field_text(parts, document_words))
            ref = ReferenceEntryView(
                id=stable_id(snapshot_id, "reference", str(ordinal)), snapshot_id=snapshot_id,
                bibliography_scope=scope, ordinal=ordinal, label=label, raw_text=raw,
                source_spans=parts, parse_status="parsed" if fields.get("title") else "partial",
                field_provenance={k: "source_rule" for k, v in fields.items() if v},
                **fields,
            )
            result.references.append(ref)
        windows = cross_block_windows(blocks, reference_blocks, body_scopes)
        seen_occurrences: set[tuple[tuple[str,int,int],...]] = set()
        for recognition_window in windows.values():
            body_scopes[recognition_window.block.block_id] = body_scopes.get(recognition_window.segments[0][2].block_id, "main")
        for block in [*blocks, *(w.block for w in windows.values())]:
            if block.block_id in reference_blocks or block.kind not in {"text", "caption", "list", "heading"}:
                continue
            scope = body_scopes.get(block.block_id, "main")
            candidates: list[tuple[int, int, str, list[str | tuple[str, int, str, str]]]] = []
            for match in _NUMBER_MARKER.finditer(block.text):
                if not _MATH_PREFIX.search(block.text[max(0, match.start()-35):match.start()]):
                    numeric_tokens = _numeric_tokens(match.group(0), result.diagnostics)
                    if "0" in numeric_tokens and not any(r.label == "0" for r in result.references):
                        continue
                    candidates.append((match.start(), match.end(), "numeric", list(numeric_tokens)))
            occupied: list[tuple[int, int]] = []
            for match in _NARRATIVE.finditer(block.text):
                narrative_tokens = _author_year_tokens(f"{match.group(1)}, {match.group(2)}")
                if narrative_tokens:
                    candidates.append((match.start(), match.end(), "author_year", list(narrative_tokens)))
                    occupied.append((match.start(), match.end()))
            for match in _PARENTHETICAL.finditer(block.text):
                if any(a <= match.start() < b for a, b in occupied):
                    continue
                parenthetical_tokens = _author_year_tokens(match.group(1))
                if parenthetical_tokens:
                    candidates.append((match.start(), match.end(), "author_year", list(parenthetical_tokens)))
            for start, end, style, target_tokens in sorted(candidates):
                window = windows.get(block.block_id)
                parts = window.spans(start,end) if window else [span(block,start,end)]
                if window and (len(parts) < 2 or start >= window.segments[0][1]):
                    continue  # Ordinary single-block occurrences are already emitted.
                occurrence = tuple((p.block_id,p.start_char,p.end_char) for p in parts)
                if occurrence in seen_occurrences:
                    continue
                seen_occurrences.add(occurrence)
                contexts = []
                if window:
                    by_id = {source.block_id:source for _,_,source,_ in window.segments}
                    for part in parts:
                        contexts.extend(_context(by_id[part.block_id],part.start_char,part.end_char))
                else:
                    contexts = _context(block,start,end)
                mention_id = stable_id(snapshot_id, "mention", f"{block.block_id}:{start}:{end}")
                mention = CitationMentionView(
                    id=mention_id, snapshot_id=snapshot_id,
                    marker_text=block.text[start:end], citation_style=style,
                    source_spans=parts,
                    context_spans=contexts,
                    section_path=block.section_path, detection_method="bibliography_rules_v1",
                )
                result.mentions.append(mention)
                for target_ordinal, token in enumerate(target_tokens):
                    if isinstance(token, str):
                        raw_token = token
                        matching = [r for r in result.references
                                    if r.label == token and r.bibliography_scope == scope]
                    else:
                        key, year, suffix, raw_token = token
                        matching = [r for r in result.references
                                    if r.year == year and (r.year_suffix or "") == suffix
                                    and key in author_keys(r.authors[:1])
                                    and r.bibliography_scope == scope]
                    status = "resolved" if len(matching) == 1 else (
                        "ambiguous" if matching else "unresolved")
                    result.links.append(CitationLinkView(
                        id=stable_id(snapshot_id, "link", f"{mention_id}:{target_ordinal}"),
                        mention_id=mention_id, target_ordinal=target_ordinal,
                        raw_target_token=raw_token,
                        reference_entry_id=matching[0].id if len(matching) == 1 else None,
                        mapping_status=status, mapping_method=style,
                        candidate_reference_ids=[r.id for r in matching] if len(matching) > 1 else [],
                        reason_codes=[] if matching else ["reference_entry_not_found"],
                    ))
        return result

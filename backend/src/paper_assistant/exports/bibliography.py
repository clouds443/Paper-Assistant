"""BibTeX/RIS export from normalised metadata.

Only recorded metadata is used: missing DOI stays missing, an arXiv id is exported
as an ``eprint`` rather than an invented journal entry.
"""

from __future__ import annotations

import re
from dataclasses import field

from paper_assistant.schemas.common import Contract

_UNSAFE_KEY = re.compile(r"[^A-Za-z0-9]+")


class SourceMetadata(Contract):
    source_id: str
    title: str
    authors: list[str] = field(default_factory=list)  # type: ignore[assignment]
    year: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None

    model_config = Contract.model_config.copy()  # type: ignore[assignment]


def _key(source: SourceMetadata) -> str:
    first_author = source.authors[0].split()[-1] if source.authors else "anon"
    year = str(source.year or "nd")
    stem = _UNSAFE_KEY.sub("", f"{first_author}{year}") or "ref"
    return f"{stem}{_UNSAFE_KEY.sub('', source.source_id)[:6]}"


def _clean(value: str) -> str:
    return value.replace("\\", r"\textbackslash{}").replace("{", r"\{").replace("}", r"\}")


def to_bibtex(sources: list[SourceMetadata]) -> str:
    entries: list[str] = []
    seen: set[str] = set()
    for source in sources:
        key = _key(source)
        if key in seen:
            continue
        seen.add(key)
        fields = [f"  title = {{{_clean(source.title)}}}"]
        if source.authors:
            fields.append("  author = {" + " and ".join(_clean(name) for name in source.authors) + "}")
        if source.year:
            fields.append(f"  year = {{{source.year}}}")
        if source.doi:
            fields.append(f"  doi = {{{_clean(source.doi)}}}")
        if source.arxiv_id:
            fields.append(f"  eprint = {{{_clean(source.arxiv_id)}}}")
            fields.append("  archivePrefix = {arXiv}")
        entries.append("@misc{" + key + ",\n" + ",\n".join(fields) + "\n}\n")
    return "\n".join(entries)


def to_ris(sources: list[SourceMetadata]) -> str:
    lines: list[str] = []
    seen: set[str] = set()
    for source in sources:
        if source.source_id in seen:
            continue
        seen.add(source.source_id)
        lines.append("TY  - GEN")
        lines.append(f"TI  - {source.title}")
        for author in source.authors:
            lines.append(f"AU  - {author}")
        if source.year:
            lines.append(f"PY  - {source.year}")
        if source.doi:
            lines.append(f"DO  - {source.doi}")
        if source.arxiv_id:
            lines.append(f"AN  - arXiv:{source.arxiv_id}")
        lines.append(f"ID  - {source.source_id}")
        lines.append("ER  - ")
        lines.append("")
    return "\n".join(lines)


def format_citation(source: SourceMetadata) -> str:
    authors = ", ".join(source.authors) if source.authors else "佚名"
    year = source.year or "n.d."
    return f"{authors}. {source.title}. {year}."

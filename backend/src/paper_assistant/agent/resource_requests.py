"""Freeze the exact public metadata and locally identified links shown at submission."""

# ruff: noqa: RUF001 -- The source PDF may contain Chinese punctuation and Unicode dashes.
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from paper_assistant.agent.resource_pdf import pdf_resource_fields, resource_paragraphs
from paper_assistant.application import ApplicationRuntime
from paper_assistant.core.errors import ConflictError, NotFoundError, ValidationFailedError
from paper_assistant.schemas.documents import ParsedDocument
from paper_assistant.schemas.resource_lookup import ResourcePreview, ResourceSubmit

_URL = re.compile(r"https?://[^\s<>\"'，。；【】]+", re.I)
_BIB = re.compile(r"^(?:[\d.A-Z]+\s+)?(?:references|bibliography|参考文献)\s*[:.]?$", re.I)
_CODE_LABEL = re.compile(
    r"^(?:source\s+code|code|project\s+(?:page|website)|项目主页|代码)\s*[:—–-]\s*$", re.I
)
_OWN = re.compile(
    r"\b(?:our|we\s+(?:release|publish|provide|share|make))\b.{0,80}\b(?:code|implementation|"
    r"project|repo(?:sitory)?|model|data|software|weights|available)\b|"
    r"\b(?:project (?:page|website)|code (?:availability|is available|available)|"
    r"(?:source code|code and data)(?:\s+(?:is|are))?\s+(?:available|at))\b|"
    r"(?:项目主页|本文.{0,20}(?:代码|数据)|代码开源)",
    re.I,
)
_DEPENDENCY = re.compile(
    r"\b(?:baseline|dependenc(?:y|ies)|trained?\s+(?:using|with|on)|based\s+on|"
    r"built\s+(?:with|on)|we\s+(?:use(?:d)?|follow)|third.party|(?:previous|prior|related)\s+work|"
    r"their\s+(?:source\s+)?(?:code|repository|implementation|models?|datasets?)|et\s+al)\b|(?:基于|使用了|依赖)",
    re.I,
)
_ARXIV = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z][a-z.-]+/\d{7})(?:v\d+)?", re.I)
_DOI = re.compile(r"10\.\d{4,9}/[-._;()/A-Z0-9:+]+", re.I)
_PATH_OR_CONTROL = re.compile(
    r"(?:[A-Z]:[\\/]|\\\\|file://|(?:^|\s)/(?:[^/\s]+/)+|[\x00-\x1f\x7f])", re.I
)


def _metadata_text(value: str, limit: int) -> str:
    if _PATH_OR_CONTROL.search(value):
        return ""
    return " ".join(value.split())[:limit]


def _source_links(
    parsed: ParsedDocument, annotated: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    from paper_assistant.external_resources.types import PAPER_RESOURCE_STATEMENT, public_url

    links: dict[str, dict[str, Any]] = {}
    bibliography = False
    cover: list[str] = []
    front = True
    for block, previous, text in resource_paragraphs(parsed, annotated or {}):
        front = (
            front
            and block.page_index == 0
            and block.bbox.y0 < parsed.pages[0].height * 0.43
            and not re.search(r"\b(?:abstract|introduction|references)\b|摘要", block.text, re.I)
        )
        lines = text.splitlines()
        for line in lines:
            line = line.strip()
            if _BIB.fullmatch(line) or any(_BIB.fullmatch(s.strip()) for s in block.section_path):
                bibliography = True
            for match in _URL.finditer(line):
                raw = match.group().rstrip(".,;:)]}")
                url = public_url(raw)
                if not url or (len(links) >= 64 and url not in links):
                    continue
                prefix = line[: match.start()]
                local = f"{previous} {prefix}" if previous and not _URL.search(previous) else prefix
                # An earlier URL on the same row ends its own release statement.
                local = _URL.split(local)[-1]
                sentence = re.split(r"(?<!et al)[.!?。；;]\s+", local, flags=re.I)[-1][-200:]
                quote = (sentence + raw)[-360:]
                host = (urlsplit(url).hostname or "").removeprefix("www.").split(".")[0]
                # An organization on the paper's byline can identify its own project
                # domain even when the cover says neither "our code" nor "project page".
                affiliation = (
                    next(
                        (
                            s
                            for s in cover
                            if len(host) > 5 and re.sub(r"\W", "", s.casefold()) == host
                        ),
                        None,
                    )
                    if front
                    else None
                )
                authored = (
                    not bibliography
                    and not _DEPENDENCY.search(sentence)
                    and bool(
                        _OWN.search(sentence)
                        or PAPER_RESOURCE_STATEMENT.fullmatch(sentence.strip())
                        or _CODE_LABEL.fullmatch(sentence.strip())
                        or affiliation
                    )
                )
                if authored and affiliation:
                    quote = f"{affiliation} … {quote}"
                prior = links.get(url)
                if prior is None or (prior["is_reference"] and authored):
                    links[url] = {
                        "url": url,
                        "page": block.page_index + 1,
                        "quote": quote,
                        "is_reference": not authored,
                    }
            previous = line[-200:]
            if front and len(cover) < 20 and len(line) <= 140 and not _URL.search(line):
                cover.append(line)
    return list(links.values())


def _identifier(value: str, pattern: re.Pattern[str]) -> str | None:
    value = value.strip()
    return value if pattern.fullmatch(value) else None


def _document_identifiers(lines: list[str]) -> tuple[str | None, str | None]:
    # Accept labelled front-matter identifiers. Bibliographic mentions are not paper identity.
    doi = arxiv = None
    for line in lines:
        if _BIB.fullmatch(line.strip()):
            break
        prefix = re.match(r"^\s*arxiv:\s*(" + _ARXIV.pattern + r")(?=\s|$)", line, re.I)
        if prefix:
            arxiv = prefix.group(1)
        match = re.fullmatch(
            r"\s*(?:(?:[^\n]*\bIEEE\b[^\n]*)\|\s*)?(?:doi:\s*|https://doi.org/)("
            + _DOI.pattern
            + r")\s*",
            line,
            re.I,
        )
        if match:
            doi = match.group(1)
    return doi, arxiv


def _imprint_ids(path: Path) -> tuple[str | None, str | None]:
    # The reading parser removes margin/rotated text, including arXiv and IEEE
    # publication stamps. Inspect only the original first page, locally.
    try:
        with path.open("rb") as stream:
            first_page = PdfReader(stream).pages[0].extract_text() or ""
    except (PyPdfError, ValueError, OSError, IndexError, RecursionError):
        return None, None
    return _document_identifiers(first_page.splitlines())


def preview_resources(
    runtime: ApplicationRuntime, project: str, paper_id: str, version_id: str
) -> tuple[ResourcePreview, list[dict[str, Any]]]:
    paper = runtime.documents.get_paper(paper_id)
    version = next((v for v in paper.versions if v.document_version_id == version_id), None)
    if paper.project_id != project or version is None or version.status in {"deleted", "failed"}:
        raise NotFoundError("论文版本不存在")
    links: list[dict[str, Any]] = []
    title = paper.title
    doi = _identifier(
        re.sub(r"^(?:https://doi.org/|doi:\s*)", "", paper.doi or "", flags=re.I), _DOI
    )
    arxiv = _identifier(
        re.sub(r"^(?:arxiv:\s*|https://arxiv.org/abs/)", "", paper.arxiv_id or "", flags=re.I),
        _ARXIV,
    )
    if version.status in {"parsed", "partial", "needs_ocr", "indexing", "ready"}:
        parsed = runtime.documents.get_parsed_document(paper_id, version_id)
        original, _ = runtime.documents.open_original(paper_id, version_id)
        title, annotated = pdf_resource_fields(original, parsed, title)
        links = _source_links(parsed, annotated)
        parsed_doi, parsed_arxiv = _document_identifiers(
            [line for b in parsed.blocks_for_page(0) for line in b.text.splitlines()]
        )
        doi, arxiv = doi or parsed_doi, arxiv or parsed_arxiv
        if not (doi or arxiv):
            doi, arxiv = _imprint_ids(original)
    fields = {
        "paper_id": paper_id,
        "document_version_id": version_id,
        "title": _metadata_text(title, 500),
        "authors": [name for value in paper.authors[:32] if (name := _metadata_text(value, 160))],
        "year": paper.year,
        "doi": doi,
        "arxiv_id": arxiv,
        "source_urls": [link["url"] for link in links if not link["is_reference"]],
        "requires_confirmation": not bool(doi or arxiv),
    }
    token = hashlib.sha256(
        json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    return ResourcePreview(**fields, preview_token=token), links


def freeze_resources(
    preview: ResourcePreview, links: list[dict[str, Any]], body: ResourceSubmit
) -> dict[str, Any]:
    from paper_assistant.external_resources.types import public_url

    if body.preview_token != preview.preview_token:
        raise ConflictError("公开检索字段已更新，请重新查看后确认")
    doi, arxiv = preview.doi, preview.arxiv_id
    if body.public_url:
        try:
            parts = urlsplit(body.public_url)
            url = public_url(body.public_url)
        except ValueError:
            url = None
        if not url or parts.query or parts.fragment or parts.scheme != "https":
            raise ValidationFailedError("请提供不含查询参数的公开 HTTPS 项目链接")
        if preview.requires_confirmation and not body.confirm_public_metadata:
            # A URL-only grant can corroborate that URL against the paper, but
            # it does not authorize visiting other links in this manuscript.
            links = [link for link in links if link["url"] == url]
        host = parts.hostname
        if host in {"doi.org", "dx.doi.org"}:
            doi = _identifier(parts.path.lstrip("/"), _DOI)
            if not doi:
                raise ValidationFailedError("DOI 链接无效")
        elif host in {"arxiv.org", "www.arxiv.org"} and parts.path.startswith(("/abs/", "/pdf/")):
            arxiv = _identifier(parts.path[5:].removesuffix(".pdf"), _ARXIV)
            if not arxiv:
                raise ValidationFailedError("arXiv 链接无效")
        else:
            links = [{"url": url, "is_reference": False, "user_provided": True}, *links]
    if not (doi or arxiv or body.public_url or (body.confirm_public_metadata and preview.title)):
        raise ValidationFailedError("请确认允许发送所列论文元数据，或提供公开项目链接")
    return {
        "paper_id": preview.paper_id,
        "document_version_id": preview.document_version_id,
        "metadata": {
            "title": preview.title if body.confirm_public_metadata else "",
            "authors": preview.authors if body.confirm_public_metadata else [],
            "year": preview.year if body.confirm_public_metadata else None,
            "doi": doi or "",
            "arxiv_id": arxiv or "",
            "local_title": preview.title,
            "local_authors": preview.authors,
        },
        "links": links,
    }

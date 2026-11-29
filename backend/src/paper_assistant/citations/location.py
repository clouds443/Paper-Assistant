"""Bounded local lexical passage suggestions, never claims of citation intent."""
from __future__ import annotations

import math
import re
from collections import Counter

from paper_assistant.schemas.documents import ParsedBlock, ParsedDocument

RESOLVER_VERSION = "lexical-v2"
_STOPWORDS = {'using', 'may', 'this', 'for', 'and', 'used', 'compare', 'also', 'build', 'these', 'have', 'use', 'earlier', 'with', 'builds', 'prior', 'into', 'based', 'that', 'are', 'its', 'work', 'those', 'were', 'study', 'was', 'than', 'they', 'method', 'paper', 'the', 'their', 'has', 'such', 'not', 'can', 'methods', 'had', 'more', 'compared', 'from', 'our'}


def terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z][a-z0-9]{2,}", text.casefold()))-_STOPWORDS


def rank_passages(parsed: ParsedDocument, query: str, *, limit: int = 3) -> list[tuple[ParsedBlock, float]]:
    query_terms = terms(query)
    blocks: list[ParsedBlock] = []
    in_references = False
    for block in sorted(parsed.blocks, key=lambda b: b.reading_order):
        compact = re.sub(r"\s+", "", block.text).casefold()
        if compact in {"references", "bibliography", "参考文献"}:
            in_references = True
        elif block.kind == "heading":
            in_references = False
        if (in_references or block.kind not in {"text", "list", "caption"}
                or len(block.text) < 35 or any(
                    "reference" in section.casefold() or "bibliography" in section.casefold()
                    for section in block.section_path)):
            continue
        blocks.append(block)
    documents = [terms(block.text) for block in blocks]
    frequencies = Counter(token for document in documents for token in document)
    ranked = []
    for block, document in zip(blocks, documents, strict=True):
        shared = query_terms & document
        if len(shared) < 2:
            continue
        score = sum(math.log(1+len(blocks)/(1+frequencies[token])) for token in shared)
        score /= math.sqrt(max(len(document), 1))
        ranked.append((block, score))
    return sorted(ranked, key=lambda value: (-value[1], value[0].reading_order))[:limit]

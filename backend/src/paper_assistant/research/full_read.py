"""Build stable source intervals and interleave section batches for a full read.

Canonical citation offsets index the frozen parser's block.text (Unicode code points).
PDF raw-text offsets are retained separately when the parser provides the mapping.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from itertools import zip_longest

from pydantic import Field

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.documents import ParsedBlock, ParsedDocument
from paper_assistant.schemas.research import ReadingRange

BATCH_CHARS = 5000
FULL_READ_LIMIT = 80
_SLICE_SIZE = 1800
_ABSTRACT = re.compile(r"^(?:abstract\b|摘要)", re.I)
_NUMBERED = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+[A-Z\u3400-\u9fff]|[IVX]+[.、]\s+\S)")
_APPENDIX = re.compile(r"^[A-Z][.、]\s+[A-Z][^.!?]{1,100}$")
_REF_END = re.compile(r"(?<!\w)(R\s*EFERENCES|References|参考文献)$")
_INLINE_EXCLUDED = re.compile(
    r"(?:(?<=\.)\s+|^)(?P<title>Acknowledg(?:e)?ments?|Funding(?: statement)?|致谢|资金支持)[.:：。]\s*",
    re.I,
)
_EXCLUDED = {
    "references": "references",
    "bibliography": "references",
    "参考文献": "references",
    "acknowledgment": "acknowledgments",
    "acknowledgments": "acknowledgments",
    "acknowledgement": "acknowledgments",
    "acknowledgements": "acknowledgments",
    "致谢": "acknowledgments",
    "funding": "funding",
    "fundingstatement": "funding",
    "fundinginformation": "funding",
    "资金支持": "funding",
}


class ReadBatch(Contract):
    batch_id: str
    section_path: str
    ranges: list[ReadingRange]


class ReadManifest(Contract):
    manifest_id: str
    source_hash: str
    document_version_id: str
    batches: list[ReadBatch]
    excluded_ranges: list[ReadingRange]
    uncertain_classification: list[str]
    document_total_chars: int


def source_hash(parsed: ParsedDocument) -> str:
    return hashlib.sha256(parsed.model_dump_json().encode()).hexdigest()


def _range(block, section, start, end, reason=None):
    mapping = block.raw_to_normalized
    if mapping and len(mapping) == len(block.text) and block.raw_text:
        raw_start = 0 if start == 0 else mapping[start]
        raw_end = len(block.raw_text) if end == len(block.text) else mapping[end]
    elif not block.raw_text or block.raw_text == block.text:
        raw_start, raw_end = start, end
    else:
        raw_start = raw_end = None
    return ReadingRange(
        section_path=section,
        block_id=block.block_id,
        page_index=block.page_index,
        start_char=start,
        end_char=end,
        raw_start_char=raw_start,
        raw_end_char=raw_end,
        reason=reason,
    )


def _margin(block: ParsedBlock, heights: dict[int, float]) -> bool:
    height = heights.get(block.page_index)
    return bool(height and (block.bbox.y1 <= height * 0.07 or block.bbox.y0 >= height * 0.92))


def plan_document(parsed: ParsedDocument) -> ReadManifest:
    from paper_assistant.research.reading import _slice_boundary

    blocks = sorted(parsed.blocks, key=lambda b: (b.page_index, b.reading_order))
    heights = {p.page_index: p.height for p in parsed.pages}
    margin_pages = defaultdict(set)
    for b in blocks:
        if _margin(b, heights) and len(b.text) < 150:
            margin_pages[b.text].add(b.page_index)
    abstract = next(
        (i for i, b in enumerate(blocks) if b.page_index == 0 and _ABSTRACT.match(b.text)), None
    )
    section = "Document"
    exclude = None
    grouped = defaultdict(list)
    excluded, uncertain = [], []
    if abstract is None and blocks:
        uncertain.append("未识别首页摘要分界，保留无法确认的首页内容。")
    for page in parsed.quality.empty_pages:
        uncertain.append(f"p.{page + 1} 没有可解析文字，无法核验该页的正文或图注。")
    for i, b in enumerate(blocks):
        t = b.text
        compact = "".join(t.casefold().split()).strip(".:：")
        label = re.sub(r"^(?:\d+\.|[ivx]+\.)", "", compact)
        length = len(t)
        reason = None
        if not t.strip():
            reason = "no_extractable_text"
        elif (
            b.kind in {"text", "heading"}
            and _margin(b, heights)
            and (t == str(b.page_index + 1) or (not t.isdigit() and len(margin_pages[t]) >= 2))
        ):
            reason = "running_header_footer"
        elif re.fullmatch(
            r"arXiv:\s*\d{4}\.\d{4,5}v?\d*(?:\s*\[[^\]]+\])?(?:\s*\d+\s+\w+\s+\d{4})?", t, re.I
        ):
            reason = "publication_metadata"
        elif abstract is not None and i < abstract:
            if b.kind in {"caption", "table", "list"} or len(t) >= 110:
                uncertain.append(
                    f"p.{b.page_index + 1} {b.block_id} 摘要前的段落或图表说明已保留。"
                )
            else:
                reason = "front_matter"
        elif label in _EXCLUDED:
            exclude = _EXCLUDED[label]
            section = t
        elif len(t) <= 130 and (
            compact.startswith(("appendix", "appendices", "supplementarymaterial", "附录"))
            or _APPENDIX.fullmatch(t)
        ):
            section, exclude = t, None
        elif _ABSTRACT.match(t):
            section, exclude = "Abstract", None
        elif (
            b.kind == "heading"
            and len(t) <= 110
            and not t.endswith((".", "。", ","))
            and (not exclude or _NUMBERED.match(t))
            and not re.match(r"^(?:0\.|\d+[.)]?\s+(?:https?://|[a-z]|\d+\s))", t)
            and not re.search(r"\b(?:their|although|was|were|until|are|also spread)\b", t, re.I)
        ):
            section, exclude = t, None
        elif b.kind == "heading" and not exclude:
            uncertain.append(
                f"p.{b.page_index + 1} {b.block_id} 解析标题可能是正文或脚注，已按当前章节保留。"
            )
        elif b.section_path and section == "Document" and not exclude:
            section = " > ".join(b.section_path)
        reason = reason or exclude
        if reason:
            excluded.append(_range(b, section, 0, length, reason))
            continue
        embedded = _INLINE_EXCLUDED.search(t)
        tail = _REF_END.search(t)
        if embedded and (
            not b.raw_text
            or re.search(r"(?im)^\s*" + re.escape(embedded["title"]) + r"[.:：。]", b.raw_text)
        ):
            length = embedded.start("title")
            exclude = _EXCLUDED.get(embedded["title"].casefold().replace(" ", ""), "funding")
            excluded.append(_range(b, embedded["title"], length, len(t), exclude))
        elif (
            tail
            and tail.start() > 0
            and (b.raw_text.rstrip().split("\n")[-1].strip() == tail[0] or tail[0].isupper())
        ):
            length = tail.start()
            excluded.append(_range(b, "References", length, len(t), "references"))
            exclude = "references"
        start = 0
        while start < length:
            end = _slice_boundary(t[:length], start, _SLICE_SIZE)
            grouped[section].append(_range(b, section, start, end))
            start = end
    # Each first pass visits every section before returning to long sections.
    per_section = []
    for ranges in grouped.values():
        chunks = []
        current, size = [], 0
        for span in ranges:
            n = span.end_char - span.start_char
            if current and (size + n > BATCH_CHARS or len(current) >= 90):
                chunks.append(current)
                current, size = [], 0
            current.append(span)
            size += n
        if current:
            chunks.append(current)
        per_section.append(chunks)
    batches = []
    for wave in zip_longest(*per_section):
        for ranges in wave:
            if ranges:
                batches.append(
                    ReadBatch(
                        batch_id=f"B{len(batches) + 1}",
                        section_path=ranges[0].section_path,
                        ranges=ranges,
                    )
                )
    manifest = ReadManifest(
        manifest_id="",
        source_hash=source_hash(parsed),
        document_version_id=parsed.document_version_id,
        batches=batches,
        excluded_ranges=excluded,
        uncertain_classification=uncertain,
        document_total_chars=sum(len(b.text) for b in blocks),
    )
    manifest.manifest_id = hashlib.sha256(manifest.model_dump_json().encode()).hexdigest()
    return manifest


class ReadState(Contract):
    # Only committed findings have coverage. Failed dispatches, missing results and
    # an interrupted in-flight request retain the original pending source ranges.
    results: dict[str, list[dict]] = Field(default_factory=dict)
    failures: dict[str, str] = Field(default_factory=dict)
    synthesis: list[dict] = Field(default_factory=list)
    synthesis_failed: bool = False
    active_batch: str | None = None


def coverage(manifest: ReadManifest, state: ReadState, used: int, limit: int, reason="completed"):
    from paper_assistant.schemas.research import ReadingCoverage, SectionProgress

    sections, read = Counter(), Counter()
    blocks, read_blocks = set(), set()
    pending, failed = [], []
    next_batch = None
    for b in manifest.batches:
        count = sum(s.end_char - s.start_char for s in b.ranges)
        sections[b.section_path] += count
        blocks.update(s.block_id for s in b.ranges)
        if b.batch_id in state.results:
            read[b.section_path] += count
            read_blocks.update(s.block_id for s in b.ranges)
        else:
            if next_batch is None or state.active_batch == b.batch_id:
                next_batch = {"batch_id": b.batch_id, "section_path": b.section_path}
            if b.batch_id in state.failures:
                failed.extend(
                    s.model_copy(update={"reason": state.failures[b.batch_id]}) for s in b.ranges
                )
            else:
                pending.extend(b.ranges)
    complete = sum(read[k] == v for k, v in sections.items())
    done, total = sum(read.values()), sum(sections.values())
    return ReadingCoverage(
        reading_mode="full_document",
        manifest_id=manifest.manifest_id,
        document_total_chars=manifest.document_total_chars,
        excluded_ranges=manifest.excluded_ranges,
        uncertain_classification=manifest.uncertain_classification,
        excluded_counts=dict(Counter(s.reason for s in manifest.excluded_ranges)),
        section_progress=[
            SectionProgress(section_path=k, processed_chars=read[k], total_chars=v)
            for k, v in sections.items()
        ],
        total_sections=len(sections),
        planned_sections=len(sections),
        processed_sections=complete,
        skipped_sections=[k for k, v in sections.items() if read[k] < v],
        partial_sections=[k for k, v in sections.items() if 0 < read[k] < v],
        total_source_chars=total,
        planned_source_chars=total,
        processed_source_chars=done,
        total_source_blocks=len(blocks),
        processed_source_blocks=len(read_blocks),
        source_char_ratio=done / total if total else 0,
        coverage_ratio=complete / len(sections) if sections else 0,
        total_batches=len(manifest.batches),
        completed_batches=len(state.results),
        pending_batches=len(manifest.batches) - len(state.results) - len(state.failures),
        failed_batches=len(state.failures),
        pending_ranges=pending,
        failed_ranges=failed,
        calls_used=used,
        call_limit=limit,
        current_round=1 + max(0, used - 1) // 16,
        next_batch=next_batch,
        stop_reason=reason,
        synthesis_status="completed"
        if state.synthesis
        else ("failed" if state.synthesis_failed else "pending"),
    )

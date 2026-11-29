"""Section-aware chunking with block-level provenance.

Rules (design section 8.1):

* never merge blocks from different documents, versions or sections;
* target ~600 tokens with ~80 tokens of overlap, both configurable;
* every chunk keeps the block ids and the character spans it covers, so a
  retrieved chunk can be turned back into ``EvidenceRef`` objects;
* token counts are a documented estimate, not a claim of exact tokenisation.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from paper_assistant.schemas.documents import ParsedBlock, ParsedDocument

CHUNKER_VERSION = "1.0"
DEFAULT_TARGET_TOKENS = 600
DEFAULT_OVERLAP_TOKENS = 80
# A block is only split when it exceeds this multiple of the target; otherwise a
# slightly oversized paragraph stays intact, which keeps quotes readable.
PIECE_SPLIT_FACTOR = 1.5

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff]")
_WORD = re.compile(r"[A-Za-z0-9_]+")
# Sentence terminators for latin and CJK text (escaped so no confusables).
_SENTENCE_END = re.compile("(?<=[.!?;\u3002\uff01\uff1f\uff1b])\\s+")

TOKEN_ESTIMATE_METHOD = "cjk_char + 1.3*latin_word + 0.25*other_char"


def estimate_tokens(text: str) -> int:
    """Conservative token estimate documented in ``TOKEN_ESTIMATE_METHOD``.

    Chinese characters are roughly one token each; latin words average ~1.3
    tokens; remaining punctuation/whitespace is counted at a low weight. The
    estimate is intentionally conservative so budget checks do not overflow.
    """
    if not text:
        return 0
    cjk_chars = len(_CJK.findall(text))
    words = _WORD.findall(text)
    latin_chars = sum(len(word) for word in words)
    other = max(0, len(text) - cjk_chars - latin_chars)
    return round(cjk_chars + 1.3 * len(words) + 0.25 * other)


@dataclass
class BlockRef:
    """A slice of one block included in a chunk."""

    block_id: str
    page_index: int
    block_start: int
    block_end: int
    chunk_start: int
    chunk_end: int

    def as_dict(self) -> dict[str, int | str]:
        return {
            "block_id": self.block_id,
            "page_index": self.page_index,
            "block_start": self.block_start,
            "block_end": self.block_end,
            "chunk_start": self.chunk_start,
            "chunk_end": self.chunk_end,
        }


@dataclass
class ChunkDraft:
    document_version_id: str
    chunk_index: int
    section_path: str
    text: str
    token_estimate: int
    page_start: int | None
    page_end: int | None
    block_refs: list[BlockRef] = field(default_factory=list)
    quality_score: float | None = None

    @property
    def content_hash(self) -> str:
        payload = f"{self.document_version_id}:{self.chunk_index}:{self.text}".encode()
        return hashlib.sha256(payload).hexdigest()

    def to_row(self, *, chunker_version: str = CHUNKER_VERSION) -> dict[str, object]:
        return {
            "document_version_id": self.document_version_id,
            "chunk_index": self.chunk_index,
            "section_path": self.section_path,
            "text": self.text,
            "token_estimate": self.token_estimate,
            "content_hash": self.content_hash,
            "block_refs": [ref.as_dict() for ref in self.block_refs],
            "page_start": self.page_start,
            "page_end": self.page_end,
            "chunker_version": chunker_version,
        }


def _table_caption_enabled() -> bool:
    """Experiment switch: prefix a table's caption to digit-dense chunks only."""
    import os

    return os.environ.get("PAPER_ASSISTANT_TABLE_CAPTION", "") in {"1", "true", "yes"}


def _digit_dense(text: str) -> bool:
    """Result tables are digit-dense; prose is not. Used to scope caption injection."""
    if text.count("%") < 2 and "±" not in text:
        return False
    return sum(char.isdigit() for char in text) >= 12


class Chunker:
    def __init__(
        self,
        *,
        target_tokens: int = DEFAULT_TARGET_TOKENS,
        overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
        version: str = CHUNKER_VERSION,
    ) -> None:
        if overlap_tokens >= target_tokens:
            raise ValueError("overlap_tokens must be smaller than target_tokens")
        self.target_tokens = target_tokens
        self.overlap_tokens = overlap_tokens
        self.version = version

    def split(self, parsed: ParsedDocument) -> list[ChunkDraft]:
        chunks: list[ChunkDraft] = []
        for section_blocks in _blocks_by_section(parsed):
            chunks.extend(self._split_section(parsed.document_version_id, section_blocks, len(chunks)))
        for index, chunk in enumerate(chunks):
            chunk.chunk_index = index
        return chunks

    def _split_section(
        self,
        document_version_id: str,
        blocks: list[ParsedBlock],
        index_offset: int,
    ) -> list[ChunkDraft]:
        drafts: list[ChunkDraft] = []
        section_path = " > ".join(blocks[0].section_path) if blocks[0].section_path else ""
        buffer: list[BlockRef] = []
        buffer_text: list[str] = []
        buffer_tokens = 0
        caption = ""

        def flush() -> None:
            nonlocal buffer, buffer_text, buffer_tokens
            if not buffer:
                return
            body = "\n".join(buffer_text).strip()
            # Only digit-dense (table) chunks get the caption: a global prefix dilutes every
            # chunk and measurably hurt retrieval, so this stays scoped.
            if caption and _table_caption_enabled() and _digit_dense(body):
                text = f"{caption[:160]}\n{body}"
            else:
                text = body
            if text:
                pages = [ref.page_index for ref in buffer]
                drafts.append(
                    ChunkDraft(
                        document_version_id=document_version_id,
                        chunk_index=index_offset + len(drafts),
                        section_path=section_path,
                        text=text,
                        token_estimate=estimate_tokens(text),
                        page_start=min(pages),
                        page_end=max(pages),
                        block_refs=buffer,
                    )
                )
            # Block-aligned overlap: keep the trailing blocks up to the overlap budget.
            if self.overlap_tokens <= 0:
                buffer, buffer_text, buffer_tokens = [], [], 0
                return
            keep: list[BlockRef] = []
            keep_text: list[str] = []
            keep_tokens = 0
            for ref, segment in zip(reversed(buffer), reversed(buffer_text), strict=True):
                tokens = estimate_tokens(segment)
                if keep_tokens + tokens > self.overlap_tokens:
                    break
                keep.insert(0, ref)
                keep_text.insert(0, segment)
                keep_tokens += tokens
            buffer, buffer_text, buffer_tokens = keep, keep_text, keep_tokens

        for block in blocks:
            if not block.text.strip():
                continue
            if block.text.lstrip().lower().startswith("table"):
                # Remember the most recent caption so the following table chunk can carry it.
                caption = block.text.strip()
            for piece in _pieces(block, self.target_tokens):
                tokens = estimate_tokens(piece.text)
                if buffer and buffer_tokens + tokens > self.target_tokens:
                    flush()
                    # Re-number refs relative to the *new* chunk text below.
                offset = sum(len(segment) + 1 for segment in buffer_text)
                ref = BlockRef(
                    block_id=block.block_id,
                    page_index=block.page_index,
                    block_start=piece.start,
                    block_end=piece.end,
                    chunk_start=offset,
                    chunk_end=offset + len(piece.text),
                )
                buffer.append(ref)
                buffer_text.append(piece.text)
                buffer_tokens += tokens

            if buffer_tokens >= self.target_tokens:
                flush()

        flush()
        return drafts


@dataclass
class _Piece:
    text: str
    start: int
    end: int


def _pieces(block: ParsedBlock, target_tokens: int) -> list[_Piece]:
    """Split a block that is clearly longer than the target, at sentence boundaries."""
    text = block.text
    if estimate_tokens(text) <= int(target_tokens * PIECE_SPLIT_FACTOR):
        return [_Piece(text=text, start=0, end=len(text))]

    pieces: list[_Piece] = []
    start = 0
    while start < len(text):
        end = _find_split(text, start, target_tokens)
        pieces.append(_Piece(text=text[start:end], start=start, end=end))
        start = end
        while start < len(text) and text[start].isspace():
            start += 1
    return pieces


def _find_split(text: str, start: int, target_tokens: int) -> int:
    """Return an end index around ``target_tokens`` at a sentence/word boundary."""
    step = max(8, target_tokens)
    end = start
    while end < len(text) and estimate_tokens(text[start:end]) < target_tokens:
        end = min(len(text), end + step)
    if end >= len(text):
        return len(text)

    window = text[start:end]
    splits = [match.end() for match in _SENTENCE_END.finditer(window)]
    # Only accept a sentence boundary in the second half of the window, otherwise
    # the piece would be much smaller than the target.
    if splits and splits[-1] > len(window) // 2:
        return start + splits[-1]
    space = window.rfind(" ")
    if space > len(window) // 2:
        return start + space
    return end


def _blocks_by_section(parsed: ParsedDocument) -> list[list[ParsedBlock]]:
    groups: list[list[ParsedBlock]] = []
    current_key: tuple[str, ...] | None = None
    for block in sorted(parsed.blocks, key=lambda item: item.reading_order):
        if block.kind in {"figure", "table"} and not block.text.strip():
            continue
        key = tuple(block.section_path)
        if current_key != key:
            groups.append([])
            current_key = key
        groups[-1].append(block)
    return [group for group in groups if group]

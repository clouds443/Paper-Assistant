"""Bounded recognition windows across immutable source blocks."""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from paper_assistant.schemas.citations import CitationSpan
from paper_assistant.schemas.documents import ParsedBlock


@dataclass
class CitationWindow:
    block: ParsedBlock
    # virtual start/end, original block, original start
    segments: list[tuple[int, int, ParsedBlock, int]]

    def spans(self, start: int, end: int) -> list[CitationSpan]:
        result = []
        for left, right, block, offset in self.segments:
            a, b = max(start, left), min(end, right)
            if b > a:
                source_a, source_b = offset+a-left, offset+b-left
                result.append(CitationSpan(block_id=block.block_id, page_index=block.page_index,
                    start_char=source_a, end_char=source_b, quote=block.text[source_a:source_b]))
        return result


def cross_block_windows(blocks: list[ParsedBlock], reference_blocks: set[str],
                        scopes: dict[str, str]) -> dict[str, CitationWindow]:
    windows = {}
    for index, block in enumerate(blocks):
        if block.block_id in reference_blocks or block.kind not in {"text", "caption", "list"}:
            continue
        for opening, closing in (("(", ")"), ("[", "]")):
            begin = block.text.rfind(opening)
            if begin < 0 or closing in block.text[begin:] or len(block.text)-begin > 500:
                continue
            # Preserve preceding words for mathematical-array rejection.
            offset = max(0, begin-100)
            text = block.text[offset:]
            segments = [(0, len(text), block, offset)]
            for following in blocks[index+1:index+7]:
                if (following.block_id in reference_blocks
                        or following.kind not in {"text", "caption", "list"}
                        or scopes.get(following.block_id) != scopes.get(block.block_id)
                        or following.page_index > block.page_index+1):
                    break
                stop = following.text.find(closing)
                part = following.text if stop < 0 else following.text[:stop+1]
                if len(text)+len(part)+1 > 1200:
                    break
                start = len(text)+1
                text += " "+part
                segments.append((start, len(text), following, 0))
                if stop >= 0:
                    identity = "cw-"+uuid.uuid5(uuid.NAMESPACE_URL,
                        f"{block.block_id}:{begin}:{following.block_id}:{stop}").hex
                    virtual = block.model_copy(update={"block_id":identity,"text":text,
                        "raw_text":text,"raw_to_normalized":None})
                    windows[identity] = CitationWindow(virtual,segments)
                    break
    return windows

"""Immutable document coordinates for scoped reading and translation."""
from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from paper_assistant.core.config import FULL_TRANSLATION_LIMIT
from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.documents import ParsedBlock, ParsedDocument


class FullDocument(Contract):
    kind: Literal["document"] = "document"


class PageRange(Contract):
    kind: Literal["pages"] = "pages"
    start_page_index: int = Field(ge=0, strict=True)
    end_page_index: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.start_page_index > self.end_page_index:
            raise ValueError("reversed page range")
        return self


class BlockSelection(Contract):
    kind: Literal["selection"] = "selection"
    block_ids: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(min_length=1, max_length=1000)


ReadingScope = Annotated[FullDocument | PageRange | BlockSelection, Field(discriminator="kind")]


class ReadingOptionsInput(Contract):
    scope: ReadingScope
    document_version_id: str | None = Field(default=None, min_length=1, max_length=64)
    max_llm_calls: int | None = Field(default=None, ge=1, le=100, strict=True)
    input_token_budget: int | None = Field(default=None, ge=0, strict=True)
    target_language: str = Field(default="zh-CN", min_length=2, max_length=32)


class TranslationOptionsInput(ReadingOptionsInput):
    max_llm_calls: int | None = Field(default=None, ge=1, le=FULL_TRANSLATION_LIMIT, strict=True)


class DeepReadingOptionsInput(ReadingOptionsInput):
    reading_mode: Literal["quick", "full_document"] = "quick"

    @model_validator(mode="after")
    def consistent_mode(self) -> Self:
        if self.reading_mode == "full_document":
            if not isinstance(self.scope, FullDocument):
                raise ValueError("full_document requires document scope")
            if self.input_token_budget is not None:
                raise ValueError("full_document uses the entire frozen manifest")
            if self.max_llm_calls is not None and self.max_llm_calls > 80:
                raise ValueError("full_document allows up to 80 requests")
        return self


def scoped_document(parsed: ParsedDocument, scope: ReadingScope) -> ParsedDocument:
    if isinstance(scope, FullDocument):
        return parsed
    if isinstance(scope, PageRange):
        available = {page.page_index for page in parsed.pages}
        if scope.end_page_index >= len(parsed.pages) or not all(
            index in available for index in range(scope.start_page_index, scope.end_page_index + 1)
        ):
            raise ValidationFailedError("所选页码超出文档范围")
        blocks = [b for b in parsed.blocks if scope.start_page_index <= b.page_index <= scope.end_page_index]
        pages = [p for p in parsed.pages if scope.start_page_index <= p.page_index <= scope.end_page_index]
    else:
        ids = set(scope.block_ids)
        blocks = [b for b in parsed.blocks if b.block_id in ids]
        if len(blocks) != len(scope.block_ids):
            raise ValidationFailedError("选区包含重复或不属于此版本的文本块")
        indices = {b.page_index for b in blocks}
        pages = [p.model_copy(update={"block_ids": [bid for bid in p.block_ids if bid in ids]})
                 for p in parsed.pages if p.page_index in indices]
    # Global paths can name headings outside the requested evidence boundary.
    # Rebuild from selected headings in document order, without changing the
    # cached source blocks or sharing their mutable formula/offset metadata.
    headings: list[ParsedBlock] = []
    scoped_blocks = []
    for block in blocks:
        if block.kind == "heading" and block.heading_level is not None:
            while headings and (headings[-1].heading_level or 0) >= block.heading_level:
                headings.pop()
            headings.append(block)
        scoped_blocks.append(block.model_copy(deep=True, update={"section_path": [h.text for h in headings]}))
    return parsed.model_copy(update={"blocks": scoped_blocks, "pages": pages, "sections": []})


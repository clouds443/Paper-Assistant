"""Chunker behaviour: section boundaries, token target, overlap and provenance."""

from __future__ import annotations

from paper_assistant.documents.chunker import (
    Chunker,
    estimate_tokens,
)
from paper_assistant.schemas.documents import (
    BBox,
    DocumentQuality,
    ParsedBlock,
    ParsedDocument,
)


def block(
    index: int,
    text: str,
    *,
    page: int = 0,
    section: tuple[str, ...] = ("1 Introduction",),
    kind: str = "text",
) -> ParsedBlock:
    return ParsedBlock(
        block_id=f"p{page:04d}-b{index:03d}",
        page_index=page,
        kind=kind,  # type: ignore[arg-type]
        text=text,
        raw_text=text,
        bbox=BBox(x0=72, y0=100 + index * 20, x1=500, y1=115 + index * 20),
        reading_order=index,
        section_path=list(section),
        heading_level=None,
    )


def document(blocks: list[ParsedBlock], version_id: str = "version-1") -> ParsedDocument:
    return ParsedDocument(
        document_version_id=version_id,
        pages=[],
        blocks=blocks,
        sections=[],
        quality=DocumentQuality(status="parsed", page_count=1, text_pages=1),
    )


def test_estimate_tokens_counts_cjk_and_latin() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("hello world") >= 2
    assert estimate_tokens("证据追踪") >= 4


def test_chunks_do_not_cross_sections() -> None:
    blocks = [
        block(0, "Intro paragraph one. " * 6, section=("1 Introduction",)),
        block(1, "Intro paragraph two. " * 6, section=("1 Introduction",)),
        block(2, "Method paragraph. " * 6, section=("2 Method",)),
    ]

    chunks = Chunker(target_tokens=40, overlap_tokens=0).split(document(blocks))

    assert {chunk.section_path for chunk in chunks} == {"1 Introduction", "2 Method"}
    for chunk in chunks:
        sections = {ref.block_id[:5] for ref in chunk.block_refs}
        assert len(sections) == 1


def test_block_refs_map_back_into_block_text() -> None:
    long_text = "Sentence number one. Sentence number two. " * 12
    blocks = [block(0, long_text)]
    chunks = Chunker(target_tokens=40, overlap_tokens=5).split(document(blocks))

    assert len(chunks) > 1
    for chunk in chunks:
        for ref in chunk.block_refs:
            slice_of_block = long_text[ref.block_start : ref.block_end].strip()
            assert slice_of_block
            assert slice_of_block in chunk.text


def test_overlap_reuses_trailing_blocks() -> None:
    blocks = [block(index, f"Paragraph {index}. " * 12) for index in range(4)]

    chunks = Chunker(target_tokens=120, overlap_tokens=60).split(document(blocks))

    assert len(chunks) >= 2
    refs_per_chunk = [
        {(ref.block_id, ref.block_start) for ref in chunk.block_refs} for chunk in chunks
    ]
    overlaps = [
        refs_per_chunk[index] & refs_per_chunk[index - 1]
        for index in range(1, len(refs_per_chunk))
    ]
    assert all(overlap for overlap in overlaps), overlaps


def test_chunk_indexes_are_sequential() -> None:
    blocks = [block(index, f"Paragraph {index}. " * 15) for index in range(5)]

    chunks = Chunker(target_tokens=50, overlap_tokens=10).split(document(blocks))

    assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))


def test_empty_document_produces_no_chunks() -> None:
    assert Chunker().split(document([])) == []


def test_blank_blocks_are_skipped() -> None:
    blocks = [block(0, "   "), block(1, "Real text.")]

    chunks = Chunker(target_tokens=100, overlap_tokens=10).split(document(blocks))

    assert len(chunks) == 1
    assert chunks[0].text == "Real text."


def test_overlap_must_be_smaller_than_target() -> None:
    try:
        Chunker(target_tokens=50, overlap_tokens=50)
    except ValueError as exc:
        assert "overlap" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")

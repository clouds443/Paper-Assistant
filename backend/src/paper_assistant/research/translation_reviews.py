"""Resolve published warnings against that edition's immutable source inventory and PDF map."""
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError

from paper_assistant.schemas.documents import BBox
from paper_assistant.schemas.translation_artifacts import ReviewPosition, TranslationReviewItem


def _position(page: Any, bbox: Any) -> ReviewPosition | None:
    if type(page) is not int or page < 0:
        return None
    try:
        rectangle = BBox.model_validate(bbox)
    except ValidationError:
        rectangle = None
    return ReviewPosition(page_index=page, bbox=rectangle)


def build_translation_reviews(
    regions: Iterable[dict[str, Any]], anchors: Iterable[dict[str, Any]],
    warnings: Iterable[str] = (), units: Iterable[dict[str, Any]] = (),
) -> list[TranslationReviewItem]:
    by_id = {r["block_id"]: r for r in regions if r.get("block_id")}
    unit_blocks = {u["unit_id"]: u["block_id"] for u in units}
    messages: dict[str, list[str]] = defaultdict(list)
    formula_reason = "疑似公式碎片"
    for block_id, region in by_id.items():
        if region.get("review_required"):
            messages[block_id].append(formula_reason)
    for warning in warnings:
        if warning.startswith("原文区域 ") and warning.endswith(" 可能包含公式或碎片，请对照原页复核。"):
            key, reason = warning.split(" ", 2)[1], formula_reason
        else:
            key, _, reason = warning.partition(": ")
        block_id = unit_blocks.get(key, key)
        if block_id in by_id and reason and reason not in messages[block_id]:
            messages[block_id].append(reason)

    matched: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for anchor in anchors:
        if anchor.get("block_id") in messages and anchor.get("role") != "formula":
            matched[anchor["block_id"]].append(anchor)
    result = []
    for block_id, reasons in messages.items():
        region = by_id[block_id]
        source = _position(region.get("page_index"), region.get("bbox"))
        targets: list[ReviewPosition] = []
        for anchor in matched[block_id]:
            mapped_source = _position(anchor.get("source_page_index"), anchor.get("source_bbox"))
            if source and mapped_source and source.page_index != mapped_source.page_index:
                continue
            if mapped_source and (source is None or source.bbox is None):
                source = mapped_source
            target = _position(anchor.get("translated_page_index"), anchor.get("translated_bbox"))
            if target and target not in targets:
                targets.append(target)
        result.append(TranslationReviewItem(
            id=block_id, block_id=block_id, reason="；".join(reasons),
            excerpt=str(region.get("source_text") or "")[:240], source=source,
            targets=sorted(targets, key=lambda p: p.page_index),
        ))
    return result

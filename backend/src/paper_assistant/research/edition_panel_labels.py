"""Recover column headings over a source PDF's array of raster panels."""

from paper_assistant.schemas.documents import BBox, ParsedBlock


def _image_columns(region: BBox, images: list[BBox]) -> list[BBox]:
    images = [
        image for image in images
        if region.x0 - 1 <= image.x0 and image.x1 <= region.x1 + 1
        and region.y0 - 1 <= image.y0 <= region.y0 + 32 and image.y1 <= region.y1 + 1
        and min(image.width, image.height) >= 12
    ]
    if not images:
        return []
    first_top = min(image.y0 for image in images)
    top_row = sorted((b for b in images if b.y0 <= first_top + 2), key=lambda b: (b.x0, -b.width))
    columns: list[BBox] = []
    for image in top_row:
        # An inset can share the upper or right edge of its parent image.
        if columns and image.x1 <= columns[-1].x1 + 1 and image.y1 <= columns[-1].y1 + 1:
            continue
        if columns and image.x0 < columns[-1].x1 - 1:
            return []
        columns.append(image)
    if len(columns) < 2 or sum(b.width for b in columns) < 0.65 * region.width:
        return []
    return columns


def _matches_columns(row: list[BBox], columns: list[BBox]) -> bool:
    matched = 0
    for panel in columns:
        label = [w for w in row if panel.x0 - 1 <= w.x0 and w.x1 <= panel.x1 + 1]
        if not 1 <= len(label) <= 3:
            return False
        center = (min(w.x0 for w in label) + max(w.x1 for w in label)) / 2
        if abs(center - (panel.x0 + panel.x1) / 2) > panel.width * 0.15:
            return False
        matched += len(label)
    return matched == len(row)


def include_panel_labels(
    region: BBox, images: list[BBox], words: list[BBox], blocks: list[ParsedBlock]
) -> BBox:
    columns = _image_columns(region, images)
    if not columns:
        return region
    panel_top = min(b.y0 for b in columns)
    candidates = [
        w for w in words
        if w.x1 > region.x0 and w.x0 < region.x1
        and w.y0 >= panel_top - 32 and w.y1 <= panel_top + 1
    ]
    top = panel_top
    while candidates:
        nearest = max(candidates, key=lambda w: w.y1)
        if top - nearest.y1 > min(6, nearest.height * 0.7):
            break
        row = [w for w in candidates if abs(w.y1 - nearest.y1) <= 2]
        if not _matches_columns(row, columns):
            break
        top = min(w.y0 for w in row)
        candidates = [w for w in candidates if w not in row]
    if top == panel_top or top >= region.y0:
        return region
    # A parser block that also contains outside prose must remain in the flow.
    # Never extend over headings or captions, even if their words line up.
    for block in blocks:
        box = block.bbox
        if box.x1 <= region.x0 or box.x0 >= region.x1 or box.y1 <= top or box.y0 >= region.y0:
            continue
        if block.kind in {"heading", "caption"}:
            return region
        if block.text and (box.y0 < top - 0.1 or box.x0 < region.x0 - 0.1 or box.x1 > region.x1 + 0.1):
            return region
    return region.model_copy(update={"y0": top})

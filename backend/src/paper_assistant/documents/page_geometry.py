"""Page geometry: one coordinate convention for OCR, crops, highlights and search.

Source space is PDF points with the origin at the **top-left of the MediaBox**,
matching ``schemas.documents.BBox``. OCR and rendering work in pixels of the
visible page; every conversion goes through this module so the reader, formula
crops and the hidden text layer cannot invent their own convention.
"""

from __future__ import annotations

from dataclasses import dataclass

from paper_assistant.schemas.documents import BBox

SUPPORTED_ROTATIONS = (0, 90, 180, 270)
COORDINATE_SPACE_REVISION = "source-top-v1"


@dataclass(frozen=True)
class PageGeometry:
    """Visible page region in source points (top-left origin) plus rotation."""

    media_width: float
    media_height: float
    visible_x0: float = 0.0
    visible_y0: float = 0.0
    visible_width: float | None = None
    visible_height: float | None = None
    rotation: int = 0

    def __post_init__(self) -> None:
        if self.rotation not in SUPPORTED_ROTATIONS:
            raise ValueError(f"unsupported rotation {self.rotation}")
        width = self.visible_width if self.visible_width is not None else self.media_width
        height = self.visible_height if self.visible_height is not None else self.media_height
        if width <= 0 or height <= 0:
            raise ValueError("visible region must be positive")
        if self.visible_x0 < 0 or self.visible_y0 < 0:
            raise ValueError("visible origin must be non-negative")
        if self.visible_x0 + width > self.media_width + 0.01:
            raise ValueError("visible region exceeds the media box")
        if self.visible_y0 + height > self.media_height + 0.01:
            raise ValueError("visible region exceeds the media box")
        object.__setattr__(self, "visible_width", float(width))
        object.__setattr__(self, "visible_height", float(height))

    @property
    def rendered_size(self) -> tuple[float, float]:
        """(width, height) of the rendered visible page, swapping for 90/270."""
        assert self.visible_width is not None and self.visible_height is not None
        if self.rotation in (90, 270):
            return self.visible_height, self.visible_width
        return self.visible_width, self.visible_height

    def pixel_to_source(self, x: float, y: float, scale: float) -> tuple[float, float]:
        """Map a pixel of the rendered page (origin top-left) to source points."""
        if scale <= 0:
            raise ValueError("scale must be positive")
        assert self.visible_width is not None and self.visible_height is not None
        width, height = self.visible_width, self.visible_height
        if self.rotation == 0:
            u, v = x / scale, y / scale
        elif self.rotation == 90:  # page turned clockwise: top edge becomes right
            u, v = y / scale, height - x / scale
        elif self.rotation == 180:
            u, v = width - x / scale, height - y / scale
        else:  # 270
            u, v = width - y / scale, x / scale
        return self.visible_x0 + u, self.visible_y0 + v

    def source_to_pixel(self, x: float, y: float, scale: float) -> tuple[float, float]:
        """Inverse of :meth:`pixel_to_source`."""
        if scale <= 0:
            raise ValueError("scale must be positive")
        assert self.visible_width is not None and self.visible_height is not None
        u, v = x - self.visible_x0, y - self.visible_y0
        width, height = self.visible_width, self.visible_height
        if self.rotation == 0:
            return u * scale, v * scale
        if self.rotation == 90:
            return (height - v) * scale, u * scale
        if self.rotation == 180:
            return (width - u) * scale, (height - v) * scale
        return v * scale, (width - u) * scale

    def pixels_to_bbox(self, x0: float, y0: float, x1: float, y1: float, scale: float) -> BBox:
        """Axis-aligned pixel box -> source bbox, using all four corners."""
        corners = [self.pixel_to_source(x0, y0, scale), self.pixel_to_source(x1, y0, scale),
                   self.pixel_to_source(x1, y1, scale), self.pixel_to_source(x0, y1, scale)]
        xs = [point[0] for point in corners]
        ys = [point[1] for point in corners]
        return BBox(x0=min(xs), y0=min(ys), x1=max(xs), y1=max(ys))

    def pixels_to_polygon(self, points: list[tuple[float, float]], scale: float) -> list[tuple[float, float]]:
        """Map a polygon vertex by vertex (never only the bbox)."""
        return [self.pixel_to_source(x, y, scale) for x, y in points]

    def contains(self, box: BBox, *, tolerance: float = 0.5) -> bool:
        assert self.visible_width is not None and self.visible_height is not None
        return (box.x0 >= self.visible_x0 - tolerance
                and box.y0 >= self.visible_y0 - tolerance
                and box.x1 <= self.visible_x0 + self.visible_width + tolerance
                and box.y1 <= self.visible_y0 + self.visible_height + tolerance)


def geometry_from_pdf_page(media: tuple[float, float, float, float],
                           crop: tuple[float, float, float, float] | None,
                           rotation: int = 0) -> PageGeometry:
    """Build geometry from PDF boxes (bottom-left origin, as stored in the file).

    ``crop`` uses PDF coordinates; it is converted to the top-left convention
    here so callers never mix the two origins.
    """
    media_x0, media_y0, media_x1, media_y1 = media
    width, height = media_x1 - media_x0, media_y1 - media_y0
    if crop is None:
        return PageGeometry(media_width=width, media_height=height, rotation=rotation)
    crop_x0, crop_y0, crop_x1, crop_y1 = crop
    visible_x0 = crop_x0 - media_x0
    visible_y0 = media_y1 - crop_y1  # bottom-left PDF -> top-left source
    return PageGeometry(media_width=width, media_height=height,
                        visible_x0=visible_x0, visible_y0=visible_y0,
                        visible_width=crop_x1 - crop_x0,
                        visible_height=crop_y1 - crop_y0,
                        rotation=rotation)

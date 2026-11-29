"""Light OCR backend for the isolated service: layout + text OCR only.

Builds ``PP-DocLayout-L`` and the ``OCR`` pipeline directly, so no Chart/Table/
Formula decoder is ever constructed (PP-StructureV3 constructs PP-Chart2Table even
when its switches are off, which is what pushed the service into OOM).
"""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

FORMULA_LABELS = {"formula", "formula_number", "formula_caption"}


class LightEngine:
    name = "paddlex-light"

    def __init__(self) -> None:
        import paddle
        import paddlex
        from paddlex import create_model, create_pipeline
        from paddlex.inference.pipelines import load_pipeline_config

        paddle.set_device("cpu")
        self.version = getattr(paddlex, "__version__", "unknown")
        self.layout = create_model("PP-DocLayout-L")
        config = load_pipeline_config("OCR")
        # The publisher places these boxes on the original raster. Document
        # unwarping and auto-rotation would put them in a different space.
        config["use_doc_preprocessor"] = False
        config["use_textline_orientation"] = False
        self.ocr = create_pipeline(config=config)

    def config(self) -> dict[str, Any]:
        return {"models": ["PP-DocLayout-L", "PP-OCRv5_server_det", "PP-OCRv5_server_rec"],
                "formula_decoder": False, "table_decoder": False, "chart_decoder": False,
                "use_doc_preprocessor": False, "use_textline_orientation": False, "threads": 1}

    def recognize(self, png: bytes, dpi: float, page_index: int) -> dict[str, Any]:
        with _pil(png) as image:
            width_px, height_px = image.size
        scratch = os.environ.get("OCR_TMPDIR") or None
        if scratch:
            Path(scratch).mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as directory:
            page = Path(directory) / "page.png"
            page.write_bytes(png)
            layout_boxes = self._layout(str(page))
            lines = self._text(str(page))
        scale = 72.0 / dpi
        regions = []
        for order, line in enumerate(lines):
            box = line["box"]
            regions.append({
                "region_id": f"p{page_index}-r{order}",
                "kind": "text",
                "reading_order": order,
                "raw_text": line["text"],
                "normalized_text": line["text"].strip(),
                "source_polygon": _poly(box, scale),
                "source_bbox": _bbox(box, scale),
                "recognition_score": line.get("score"),
                "quality_flags": [],
                "origin": "ocr",
            })
        formulas = []
        for index, item in enumerate(layout_boxes):
            if str(item.get("label", "")).lower() not in FORMULA_LABELS:
                continue
            formulas.append({
                "region_id": f"p{page_index}-f{index}",
                "source_polygon": _poly(item["box"], scale),
                "source_bbox": _bbox(item["box"], scale),
                "candidate_latex": None,
                "verification_status": "unverified",
            })
        return {"regions": regions, "formula_regions": formulas,
                "render_width_px": width_px, "render_height_px": height_px,
                "config_hash": hashlib.sha256(
                    f"{self.version}|{sorted(self.config().items())}|dpi={dpi}".encode()
                ).hexdigest()[:16]}

    def _layout(self, path: str) -> list[dict[str, Any]]:
        items = []
        for result in self.layout.predict(path):
            payload = getattr(result, "json", None) or {}
            data = payload.get("res", payload)
            for box in data.get("boxes") or []:
                coordinate = box.get("coordinate") or box.get("bbox")
                if coordinate:
                    items.append({"label": box.get("label"), "box": list(coordinate)})
        return items

    def _text(self, path: str) -> list[dict[str, Any]]:
        lines = []
        for result in self.ocr.predict(path):
            payload = getattr(result, "json", None) or {}
            data = payload.get("res", payload)
            texts = data.get("rec_texts") or []
            polys = data.get("rec_polys") or data.get("dt_polys") or []
            scores = data.get("rec_scores") or []
            for index, text in enumerate(texts):
                poly = polys[index] if index < len(polys) else None
                if not text or poly is None:
                    continue
                xs = [float(point[0]) for point in poly]
                ys = [float(point[1]) for point in poly]
                score = float(scores[index]) if index < len(scores) else None
                lines.append({"text": str(text), "box": [min(xs), min(ys), max(xs), max(ys)],
                              "score": score})
        lines.sort(key=lambda item: (item["box"][1], item["box"][0]))
        return lines


def _pil(png: bytes):
    from PIL import Image

    return Image.open(io.BytesIO(png))


def _poly(box: list[float], scale: float) -> list[dict[str, float]]:
    x0, y0, x1, y1 = [value * scale for value in box]
    return [{"x": x0, "y": y0}, {"x": x1, "y": y0}, {"x": x1, "y": y1}, {"x": x0, "y": y1}]


def _bbox(box: list[float], scale: float) -> dict[str, float]:
    x0, y0, x1, y1 = [round(value * scale, 3) for value in box]
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}

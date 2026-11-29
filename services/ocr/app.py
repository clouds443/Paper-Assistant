"""Isolated OCR service: PaddleOCR PP-StructureV3 behind a small HTTP API.

The application posts one rendered page image per request and receives the
normalized result defined in ``paper_assistant.schemas.ocr``. Nothing here is
imported by the main app; the engine stays in its own image so its heavy
dependencies never leak into the API/worker images.

Resource behavior (matters: Docker Desktop gives WSL ~7.7 GB by default):

* the model loads in a background thread, so ``/health`` answers immediately and
  ``/ready`` reports ``loading`` / ``failed`` instead of pretending to be usable;
* ``OCR_FORMULA`` / ``OCR_TABLE`` / ``OCR_CHART`` let the operator drop the heavy
  decoders without losing layout and formula *regions*;
* inference runs single-threaded and one page at a time, and every response
  carries elapsed time and peak RSS so memory can be measured instead of guessed.

``OCR_ENGINE=mock`` exists for adapter/contract tests only. It never counts as
recognition-quality evidence.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

COORDINATE_SPACE_REVISION = "source-top-v1"


class PageGeometry(BaseModel):
    media_width: float
    media_height: float
    visible_x0: float = 0
    visible_y0: float = 0
    visible_width: float
    visible_height: float
    rotation: int = 0


class RecognizeRequest(BaseModel):
    source_sha256: str
    document_version_id: str
    page_index: int = Field(ge=0)
    geometry: PageGeometry
    render_dpi: float = Field(gt=0)
    engine: str = "pp-structurev3"
    options: dict[str, Any] = Field(default_factory=dict)
    image_base64: str


@dataclass
class EngineState:
    name: str = "pp-structurev3"
    version: str = "unknown"
    model_hashes: dict[str, str] = field(default_factory=dict)
    pipeline: Any = None
    state: Literal["idle", "loading", "ready", "failed"] = "idle"
    error: str | None = None
    load_seconds: float | None = None
    config: dict[str, Any] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def config_summary(self) -> dict[str, Any]:
        return {**self.config, "engine": self.name, "version": self.version}


STATE = EngineState()


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _config() -> dict[str, Any]:
    return {
        "formula": _env_flag("OCR_FORMULA", True),
        "table": _env_flag("OCR_TABLE", False),
        "chart": _env_flag("OCR_CHART", False),
        "orientation": _env_flag("OCR_ORIENTATION", False),
        "textline_orientation": _env_flag("OCR_TEXTLINE_ORIENTATION", False),
        "threads": int(os.environ.get("OCR_THREADS", "1")),
    }


def _load_pipeline() -> None:
    """Load PP-StructureV3 once, in a background thread."""
    config = _config()
    STATE.config = config
    mode = os.environ.get("OCR_ENGINE", "pp-structurev3").lower()
    STATE.name = mode
    STATE.state = "loading"
    started = time.time()
    try:
        if mode == "light":
            from light_engine import LightEngine

            engine = LightEngine()
            STATE.pipeline = engine
            STATE.version = engine.version
            STATE.config = {**config, **engine.config()}
            STATE.name = "paddlex-light"
            STATE.load_seconds = round(time.time() - started, 1)
            STATE.state = "ready"
            return
        if mode == "mock":
            STATE.version = "mock-0"
            STATE.state = "ready"
            STATE.load_seconds = 0.0
            return
        import paddle  # noqa: PLC0415 - heavy import kept off module import
        from paddleocr import PPStructureV3  # noqa: PLC0415

        # Paddle exposes thread control on the C++ bridge, not on the shim module.
        getattr(paddle, "set_num_threads", None) or paddle.base.core.set_num_threads(max(1, config["threads"]))
        options = {
            "use_doc_orientation_classify": config["orientation"],
            "use_doc_unwarping": False,  # non-linear unwarping is out of phase 1
            "use_textline_orientation": config["textline_orientation"],
            "use_formula_recognition": config["formula"],
            "use_table_recognition": config["table"],
            "device": os.environ.get("OCR_DEVICE", "cpu"),
        }
        try:
            STATE.pipeline = PPStructureV3(use_chart_recognition=config["chart"], **options)
            config["chart_supported"] = True
        except TypeError:
            # Older/newer builds without the chart switch: drop the option.
            config["chart_supported"] = False
            STATE.pipeline = PPStructureV3(**options)
        STATE.version = getattr(__import__("paddleocr"), "__version__", "unknown")
        STATE.load_seconds = round(time.time() - started, 1)
        STATE.state = "ready"
    except Exception as error:  # pragma: no cover - depends on the image
        STATE.error = f"{type(error).__name__}: {error}"
        STATE.load_seconds = round(time.time() - started, 1)
        STATE.state = "failed"


def _start_loading() -> None:
    if STATE.state in {"loading", "ready"}:
        return
    threading.Thread(target=_load_pipeline, name="ocr-loader", daemon=True).start()


def _box_to_points(box: list[float], dpi: float, height_px: int) -> tuple[list[dict], dict]:
    """Pixel box (x0,y0,x1,y1, top-left origin) -> source points (top-left origin)."""
    scale = 72.0 / dpi
    x0, y0, x1, y1 = box
    points = [{"x": x0 * scale, "y": y0 * scale}, {"x": x1 * scale, "y": y0 * scale},
              {"x": x1 * scale, "y": y1 * scale}, {"x": x0 * scale, "y": y1 * scale}]
    bbox = {"x0": round(x0 * scale, 3), "y0": round(y0 * scale, 3),
            "x1": round(x1 * scale, 3), "y1": round(y1 * scale, 3)}
    return points, bbox


def _label_to_kind(label: str) -> str:
    mapping = {"text": "text", "paragraph_title": "heading", "doc_title": "title",
               "figure_title": "caption", "table_title": "caption", "table": "table",
               "figure": "figure", "footnote": "footnote", "formula": "formula",
               "number": "other", "header": "other", "footer": "other"}
    return mapping.get(str(label or "").lower(), "other")


def _recognize_mock(request: RecognizeRequest) -> dict:
    return {
        "source_sha256": request.source_sha256,
        "document_version_id": request.document_version_id,
        "page_index": request.page_index,
        "engine_name": "mock",
        "engine_version": STATE.version,
        "model_hashes": {},
        "config_hash": "mock",
        "source_page_geometry": request.geometry.model_dump(),
        "render_width_px": 1000,
        "render_height_px": 1400,
        "render_dpi": request.render_dpi,
        "transform_chain": ["pixel-top-left", "dpi->points"],
        "coordinate_space_revision": COORDINATE_SPACE_REVISION,
        "regions": [],
        "formula_regions": [],
        "page_quality": "empty",
        "warnings": ["mock engine: not recognition evidence"],
    }


def _recognize(request: RecognizeRequest) -> dict:
    if request.engine == "mock":
        return _recognize_mock(request)
    if STATE.name == "paddlex-light":
        return _recognize_light(request)
    image_path = _write_temp(base64.b64decode(request.image_base64))
    try:
        results = STATE.pipeline.predict(input=image_path)
        regions: list[dict] = []
        formula_regions: list[dict] = []
        width_px = height_px = 0
        for page in results:
            payload = getattr(page, "json", None) or {}
            data = payload.get("res", payload) if isinstance(payload, dict) else {}
            width_px = int(data.get("width") or data.get("page_width") or 0) or width_px
            height_px = int(data.get("height") or data.get("page_height") or 0) or height_px
            # PP-StructureV3 repeats block_order (and leaves it None for some blocks).
            # Sort by (declared order, top, left) and renumber so downstream ordering
            # is stable and unique.
            blocks = list(data.get("parsing_res_list") or [])
            blocks.sort(key=lambda item: (
                item.get("block_order") if item.get("block_order") is not None else 10**9,
                float((item.get("block_bbox") or [0, 0, 0, 0])[1]),
                float((item.get("block_bbox") or [0, 0, 0, 0])[0])))
            for order, block in enumerate(blocks):
                label = block.get("block_label")
                content = block.get("block_content") or ""
                box = block.get("block_bbox") or [0, 0, 0, 0]
                points, bbox = _box_to_points([float(value) for value in box],
                                              request.render_dpi, height_px)
                if _label_to_kind(label) == "formula":
                    formula_regions.append({
                        "region_id": f"p{request.page_index}-f{len(formula_regions)}",
                        "source_polygon": points, "source_bbox": bbox,
                        "candidate_latex": content or None,
                        "verification_status": "unverified",
                    })
                    continue
                score = block.get("score")
                regions.append({
                    "region_id": f"p{request.page_index}-r{len(regions)}",
                    "kind": _label_to_kind(label),
                    "reading_order": order,  # renumbered after the (order, top, left) sort
                    "raw_text": content, "normalized_text": (content or "").strip(),
                    "source_polygon": points, "source_bbox": bbox,
                    "recognition_score": float(score) if isinstance(score, (int, float)) else None,
                    "quality_flags": [], "origin": "ocr",
                })
    finally:
        try:
            os.unlink(image_path)
        except OSError:
            pass
    return {
        "source_sha256": request.source_sha256,
        "document_version_id": request.document_version_id,
        "page_index": request.page_index,
        "engine_name": STATE.name,
        "engine_version": STATE.version,
        "model_hashes": STATE.model_hashes,
        "config_hash": hashlib.sha256(
            f"{STATE.version}|{sorted(STATE.config.items())}|dpi={request.render_dpi}".encode()
        ).hexdigest()[:16],
        "source_page_geometry": request.geometry.model_dump(),
        "render_width_px": width_px or 1,
        "render_height_px": height_px or 1,
        "render_dpi": request.render_dpi,
        "transform_chain": ["pixel-top-left", "dpi->points"],
        "coordinate_space_revision": COORDINATE_SPACE_REVISION,
        "regions": regions,
        "formula_regions": formula_regions,
        "page_quality": "ok" if regions else "empty",
        "warnings": [] if STATE.config.get("formula") else [
            "formula recognition disabled: formula regions come from layout only"],
    }


def _write_temp(image: bytes) -> str:
    directory = os.environ.get("OCR_TMPDIR", "/tmp")
    os.makedirs(directory, exist_ok=True)
    handle = io.FileIO(_temp_name(directory), mode="w")
    handle.write(image)
    handle.close()
    return handle.name


def _temp_name(directory: str) -> str:
    import uuid

    return os.path.join(directory, f"page-{uuid.uuid4().hex}.png")


def _max_rss_mb() -> float:
    if os.name == "nt":
        from psutil import Process

        return round(Process().memory_info().peak_wset / (1024 ** 2), 1)
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 ** 2 if sys.platform == "darwin" else 1024), 1)


def create_app() -> FastAPI:
    app = FastAPI(title="Paper Assistant OCR service", version="0.2.0")

    @app.on_event("startup")
    def _startup() -> None:
        _start_loading()

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "engine": STATE.name, "state": STATE.state}

    @app.get("/ready")
    def ready() -> dict:
        if STATE.state != "ready":
            raise HTTPException(status_code=503, detail={
                "state": STATE.state, "error": STATE.error,
                "load_seconds": STATE.load_seconds, "config": STATE.config_summary()})
        return {"status": "ok", "state": STATE.state, "engine": STATE.name,
                "version": STATE.version, "load_seconds": STATE.load_seconds,
                "max_rss_mb": _max_rss_mb(), "config": STATE.config_summary()}

    @app.post("/v1/recognize-page")
    def recognize_page(request: RecognizeRequest) -> dict:
        if STATE.state != "ready":
            raise HTTPException(status_code=503, detail={
                "state": STATE.state, "error": STATE.error})
        started = time.time()
        with STATE.lock:  # one page at a time: bounds peak memory
            if STATE.state != "ready":
                raise HTTPException(status_code=503, detail={"state": STATE.state})
            try:
                result = _recognize(request)
            except Exception as error:  # pragma: no cover - depends on the engine
                raise HTTPException(status_code=502,
                                    detail=f"{type(error).__name__}: {error}") from error
        return {"result": result,
                "meta": {"elapsed_ms": int((time.time() - started) * 1000),
                         "max_rss_mb": _max_rss_mb(), "config": STATE.config_summary()}}

    return app


def _recognize_light(request: RecognizeRequest) -> dict:
    """Contract result for the light backend (layout + text OCR only)."""
    import hashlib as _hash

    image = base64.b64decode(request.image_base64)
    payload = STATE.pipeline.recognize(image, request.render_dpi, request.page_index)
    return {
        "source_sha256": request.source_sha256,
        "document_version_id": request.document_version_id,
        "page_index": request.page_index,
        "engine_name": STATE.name,
        "engine_version": STATE.version,
        "model_hashes": {"models": ",".join(STATE.config.get("models", []))},
        "config_hash": payload["config_hash"],
        "source_page_geometry": request.geometry.model_dump(),
        "render_width_px": payload["render_width_px"],
        "render_height_px": payload["render_height_px"],
        "render_dpi": request.render_dpi,
        "transform_chain": ["pixel-top-left", "dpi->points"],
        "coordinate_space_revision": COORDINATE_SPACE_REVISION,
        "regions": payload["regions"],
        "formula_regions": payload["formula_regions"],
        "page_quality": "ok" if payload["regions"] else "empty",
        "warnings": [],
    }

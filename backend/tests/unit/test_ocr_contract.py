"""OCR contract and adapter guarantees (O01).

The fake HTTP server here stands in for the isolated OCR service; the *behavior*
of a real engine is validated separately against a real local model, never by
these tests.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

import pytest
from pydantic import ValidationError

from paper_assistant.documents.ocr_provider import (
    HttpOCRProvider,
    OCRBusy,
    OCRInvalidResult,
    OCRPageRequest,
    OCRTimeout,
    OCRUnavailable,
)
from paper_assistant.schemas.ocr import (
    COORDINATE_SPACE_REVISION,
    OCRPageResult,
    OCRRegion,
    PageGeometry,
    Point,
)

GEOMETRY = {"media_width": 612, "media_height": 792, "visible_x0": 0, "visible_y0": 0,
            "visible_width": 612, "visible_height": 792, "rotation": 0}


def page(**overrides) -> dict:
    base = {
        "source_sha256": "sha-source", "document_version_id": "ver-1", "page_index": 3,
        "engine_name": "pp-structurev3", "engine_version": "3.0.0", "config_hash": "cfg-1",
        "source_page_geometry": GEOMETRY, "render_width_px": 1700, "render_height_px": 2200,
        "render_dpi": 200.0, "coordinate_space_revision": COORDINATE_SPACE_REVISION,
        "regions": [{
            "region_id": "r1", "kind": "text", "reading_order": 0,
            "raw_text": "Robust navigation", "normalized_text": "Robust navigation",
            "source_polygon": [{"x": 10, "y": 20}, {"x": 110, "y": 20},
                               {"x": 110, "y": 40}, {"x": 10, "y": 40}],
            "source_bbox": {"x0": 10, "y0": 20, "x1": 110, "y1": 40},
        }],
    }
    base.update(overrides)
    return base


def test_valid_page_parses_and_keeps_scores_empty():
    result = OCRPageResult.model_validate(page())
    assert result.page_quality == "ok"
    assert result.regions[0].recognition_score is None, "a missing score must stay missing"
    assert result.coordinate_space_revision == COORDINATE_SPACE_REVISION


def test_missing_score_is_not_invented_as_one():
    result = OCRPageResult.model_validate(page())
    assert result.regions[0].recognition_score is None


@pytest.mark.parametrize("bbox", [
    {"x0": 600, "y0": 20, "x1": 700, "y1": 40},   # beyond the page width
    {"x0": 10, "y0": 20, "x1": 110, "y1": 900},   # beyond the page height
])
def test_out_of_page_regions_are_rejected(bbox):
    with pytest.raises(ValidationError, match="outside the visible page"):
        OCRPageResult.model_validate(page(regions=[{
            "region_id": "r1", "kind": "text", "reading_order": 0,
            "raw_text": "x", "normalized_text": "x",
            "source_polygon": [{"x": 10, "y": 20}] * 4, "source_bbox": bbox}]))


def test_non_finite_geometry_is_rejected():
    with pytest.raises(ValidationError):
        Point(x=float("nan"), y=1.0)


def test_duplicate_reading_order_is_rejected():
    regions = [{
        "region_id": "r1", "kind": "text", "reading_order": 0,
        "raw_text": "a", "normalized_text": "a",
        "source_polygon": [{"x": 10, "y": 20}] * 4,
        "source_bbox": {"x0": 10, "y0": 20, "x1": 110, "y1": 40}},
        {"region_id": "r2", "kind": "text", "reading_order": 0,
         "raw_text": "b", "normalized_text": "b",
         "source_polygon": [{"x": 10, "y": 60}] * 4,
         "source_bbox": {"x0": 10, "y0": 60, "x1": 110, "y1": 80}}]
    with pytest.raises(ValidationError, match="reading_order must be unique"):
        OCRPageResult.model_validate(page(regions=regions))


def test_formula_candidates_start_unverified():
    result = OCRPageResult.model_validate(page(formula_regions=[{
        "region_id": "f1", "source_polygon": [{"x": 10, "y": 20}] * 4,
        "source_bbox": {"x0": 10, "y0": 20, "x1": 110, "y1": 40},
        "candidate_latex": "\\frac{a}{b}"}]))
    assert result.formula_regions[0].verification_status == "unverified"
    assert result.formula_regions[0].crop_artifact_id is None


def test_normalization_map_must_match_text():
    with pytest.raises(ValidationError, match="normalization_map"):
        OCRRegion.model_validate({
            "region_id": "r1", "kind": "text", "reading_order": 0,
            "raw_text": "abc", "normalized_text": "abc", "normalization_map": [0, 1],
            "source_polygon": [{"x": 10, "y": 20}] * 4,
            "source_bbox": {"x0": 10, "y0": 20, "x1": 110, "y1": 40}})


class _Handler(BaseHTTPRequestHandler):
    reply: ClassVar[dict] = {}
    status = 200
    delay = 0.0

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        import time

        if self.delay:
            time.sleep(self.delay)
        body = json.dumps(self.reply).encode()
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        return


@pytest.fixture()
def server():
    handler = type("Handler", (_Handler,), {})
    httpd = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield handler, f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def request() -> OCRPageRequest:
    return OCRPageRequest(source_sha256="sha-source", document_version_id="ver-1",
                          page_index=3, image_png=b"\x89PNG", geometry=GEOMETRY, render_dpi=200.0)


def test_adapter_returns_validated_result(server):
    handler, url = server
    handler.reply = {"result": page()}
    result = HttpOCRProvider(url).recognize_page(request())
    assert result.regions[0].normalized_text == "Robust navigation"


def test_adapter_rejects_a_page_from_another_document(server):
    handler, url = server
    handler.reply = {"result": page(page_index=7)}
    with pytest.raises(OCRInvalidResult, match="another page"):
        HttpOCRProvider(url).recognize_page(request())


def test_adapter_reports_busy(server):
    handler, url = server
    handler.status = 503
    handler.reply = {"error": "busy"}
    with pytest.raises(OCRBusy):
        HttpOCRProvider(url).recognize_page(request())


def test_adapter_reports_timeout(server):
    handler, url = server
    handler.delay = 0.6
    handler.reply = {"result": page()}
    with pytest.raises(OCRTimeout):
        HttpOCRProvider(url, timeout_seconds=0.2).recognize_page(request())


def test_adapter_reports_unavailable(monkeypatch):
    # Inject the transport failure instead of depending on external DNS.
    import urllib.error

    def boom(*_args, **_kwargs):
        raise urllib.error.URLError(ConnectionRefusedError(111, "connection refused"))

    monkeypatch.setattr("urllib.request.urlopen", boom)
    with pytest.raises(OCRUnavailable):
        HttpOCRProvider("http://ocr.test", timeout_seconds=2.0).recognize_page(request())


def test_adapter_rejects_invalid_payload(server):
    handler, url = server
    handler.reply = {"result": {"page_index": 3}}
    with pytest.raises(OCRInvalidResult):
        HttpOCRProvider(url).recognize_page(request())


def test_geometry_contract_rejects_rotation_outside_the_supported_set():
    with pytest.raises(ValidationError):
        PageGeometry.model_validate({**GEOMETRY, "rotation": 45})

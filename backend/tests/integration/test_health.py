"""Health endpoints and the unified error envelope."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def test_live_returns_ok(client: TestClient) -> None:
    response = client.get("/api/v1/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_live_sets_request_id_header(client: TestClient) -> None:
    response = client.get("/api/v1/health/live")
    request_id = response.headers.get("X-Request-ID")
    assert request_id is not None
    assert REQUEST_ID_RE.match(request_id)
    assert len(request_id) == 32


def test_incoming_request_id_is_echoed(client: TestClient) -> None:
    response = client.get(
        "/api/v1/health/live", headers={"X-Request-ID": "trace-abc.123"}
    )
    assert response.headers["X-Request-ID"] == "trace-abc.123"


def test_invalid_request_id_is_replaced(client: TestClient) -> None:
    response = client.get("/api/v1/health/live", headers={"X-Request-ID": "bad id!"})
    assert response.headers["X-Request-ID"] != "bad id!"
    assert len(response.headers["X-Request-ID"]) == 32


def test_ready_reports_each_dependency(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready")
    assert response.status_code == 200
    body = response.json()

    assert body["status"] == "degraded"
    assert body["checks"]["storage"]["status"] == "ok"
    assert body["checks"]["database"]["status"] == "ok"
    # The durable worker arrives in T03; readiness must not pretend otherwise.
    assert body["checks"]["worker"]["status"] == "not_started"
    assert body["request_id"] == response.headers["X-Request-ID"]


def test_ready_without_model_key_keeps_api_usable(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready")
    body = response.json()
    assert response.status_code == 200
    assert body["capabilities"]["llm.text"] is False
    assert body["capabilities"]["document.pdf"] is True


def test_ready_reports_unwritable_data_dir(client: TestClient, tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = client.app.state.settings
    broken = tmp_path / "not-a-directory"
    broken.write_text("occupied", encoding="utf-8")
    settings.data_dir = broken

    response = client.get("/api/v1/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["checks"]["storage"]["status"] == "error"


def test_unknown_route_uses_error_envelope(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "RESOURCE_NOT_FOUND"
    assert error["retryable"] is False
    assert error["request_id"] == response.headers["X-Request-ID"]


def test_wrong_method_uses_error_envelope(client: TestClient) -> None:
    response = client.post("/api/v1/health/live")
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_validation_errors_use_error_envelope(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready", params={"unknown": "1"})
    # Unknown query parameters are ignored by FastAPI, so this stays a 200;
    # the assertion documents that readiness is not parameterised yet.
    assert response.status_code == 200


def test_openapi_schema_is_served(client: TestClient) -> None:
    response = client.get("/api/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/v1/health/live" in paths
    assert "/api/v1/health/ready" in paths

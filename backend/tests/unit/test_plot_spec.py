"""PlotSpec validation and dataset ingestion rules."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.plots.dataset import DatasetService
from paper_assistant.plots.spec import PlotSpec, build_series, validate_spec
from paper_assistant.schemas.plots import DatasetSchema

CSV = """method,accuracy,seed
baseline,88.1,1
baseline,88.4,2
baseline,88.2,3
ours,91.1,1
ours,91.2,2
ours,91.3,3
"""


@pytest.fixture
def service(database, settings):  # type: ignore[no-untyped-def]
    from paper_assistant.infra.artifact_registry import SqlArtifactRegistry
    from paper_assistant.infra.storage import ArtifactStore

    store = ArtifactStore(settings.paths, SqlArtifactRegistry(database))
    return DatasetService(database, store)


def ingest(service: DatasetService, project_id: str, content: str, source_kind: str = "uploaded"):
    return service.ingest(
        project_id, content.encode("utf-8"), name="accuracy.csv", source_kind=source_kind  # type: ignore[arg-type]
    )


def spec(dataset_id: str, **overrides: object):  # type: ignore[no-untyped-def]
    payload = {
        "dataset_id": dataset_id,
        "chart_type": "bar",
        "x": "method",
        "y": "accuracy",
        "aggregation": "mean",
        "error_bar": "std",
    }
    payload.update(overrides)
    return PlotSpec(**payload)  # type: ignore[arg-type]


def test_csv_schema_is_inferred(service, project_id: str) -> None:
    summary = ingest(service, project_id, CSV)

    assert summary.schema_.row_count == 6
    assert summary.schema_.column("accuracy").type == "number"  # type: ignore[union-attr]
    assert summary.schema_.column("method").type == "string"  # type: ignore[union-attr]
    assert summary.source_kind == "uploaded"


def test_unknown_column_is_rejected(service, project_id: str) -> None:
    summary = ingest(service, project_id, CSV)
    rows = service.rows(summary.dataset_id)

    with pytest.raises(ValidationFailedError, match="does not exist"):
        validate_spec(spec(summary.dataset_id, y="f1"), summary.schema_, rows)


def test_non_numeric_y_is_rejected(service, project_id: str) -> None:
    summary = ingest(service, project_id, CSV)
    rows = service.rows(summary.dataset_id)

    with pytest.raises(ValidationFailedError, match="not numeric"):
        validate_spec(spec(summary.dataset_id, y="method", x="accuracy"), summary.schema_, rows)


def test_error_bar_without_repeats_is_rejected(service, project_id: str) -> None:
    single = "method,accuracy\nbaseline,88.1\nours,91.1\n"
    summary = ingest(service, project_id, single)
    rows = service.rows(summary.dataset_id)

    with pytest.raises(ValidationFailedError, match="error bars"):
        validate_spec(spec(summary.dataset_id), summary.schema_, rows)


def test_error_bar_with_repeats_is_allowed(service, project_id: str) -> None:
    summary = ingest(service, project_id, CSV)
    rows = service.rows(summary.dataset_id)

    warnings = validate_spec(spec(summary.dataset_id), summary.schema_, rows)

    assert warnings == []


def test_synthetic_demo_is_flagged(service, project_id: str) -> None:
    summary = ingest(service, project_id, CSV, source_kind="synthetic_demo")
    rows = service.rows(summary.dataset_id)

    warnings = validate_spec(spec(summary.dataset_id), summary.schema_, rows, source_kind=summary.source_kind)

    assert any("合成数据" in warning for warning in warnings)


def test_series_aggregate_mean_and_std(service, project_id: str) -> None:
    summary = ingest(service, project_id, CSV)
    rows = service.rows(summary.dataset_id)

    series = build_series(spec(summary.dataset_id), rows)

    assert series[0].x == ["baseline", "ours"]
    assert series[0].y[0] == pytest.approx(88.2333333, rel=1e-6)
    assert series[0].error is not None
    assert series[0].error[0] > 0


def test_spec_rejects_error_bar_without_aggregation() -> None:
    with pytest.raises(ValidationError):
        PlotSpec(
            dataset_id="d",
            chart_type="bar",
            x="method",
            y="accuracy",
            aggregation="none",
            error_bar="std",
        )


def test_empty_dataset_is_rejected(service, project_id: str) -> None:
    with pytest.raises(ValidationFailedError):
        ingest(service, project_id, "method,accuracy\n")


def test_duplicate_header_is_rejected(service, project_id: str) -> None:
    with pytest.raises(ValidationFailedError, match="duplicate"):
        ingest(service, project_id, "a,a\n1,2\n")


def test_dataset_rows_roundtrip(service, project_id: str) -> None:
    summary = ingest(service, project_id, CSV)

    rows = service.rows(summary.dataset_id)

    assert len(rows) == 6
    assert rows[0]["method"] == "baseline"
    assert rows[0]["accuracy"] == "88.1"


def test_schema_helper_names() -> None:
    schema = DatasetSchema(columns=[], row_count=0)
    assert schema.names() == []
    assert schema.column("missing") is None

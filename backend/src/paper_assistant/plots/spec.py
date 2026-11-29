"""PlotSpec validation against a real dataset.

Everything here is deterministic: the model may propose a spec, but the columns,
types and statistics are checked against the stored data. Missing repeats cannot
produce an error bar, and a demo dataset is never presented as a real experiment.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import sqrt
from statistics import mean, stdev

from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.schemas.plots import (
    SOURCE_LABELS,
    DatasetSchema,
    PlotRequest,
    PlotSpec,
)

Row = dict[str, str]

NUMERIC_CHARTS = {"line", "bar", "scatter", "box"}


@dataclass
class Series:
    label: str
    x: list[str]
    y: list[float]
    error: list[float] | None = None
    distributions: list[list[float]] | None = None


def validate_spec(
    spec: PlotSpec,
    schema: DatasetSchema,
    rows: list[Row],
    *,
    source_kind: str = "uploaded",
) -> list[str]:
    """Return warnings; raise ``ValidationFailedError`` for unusable requests."""
    if spec.chart_type not in NUMERIC_CHARTS:
        raise ValidationFailedError(f"chart type {spec.chart_type!r} is not supported yet")

    for column in (spec.x, spec.y, spec.group):
        if column is None:
            continue
        if schema.column(column) is None:
            raise ValidationFailedError(
                f"column {column!r} does not exist",
                details={"available": schema.names()[:20]},
            )

    y_column = schema.column(spec.y)
    assert y_column is not None
    if y_column.type != "number":
        raise ValidationFailedError(
            f"y column {spec.y!r} is not numeric",
            details={"type": y_column.type},
        )

    x_column = schema.column(spec.x)
    assert x_column is not None
    if spec.chart_type in {"line", "scatter"} and x_column.type != "number":
        raise ValidationFailedError(
            f"{spec.chart_type} charts need a numeric x column",
            details={"column": spec.x, "type": x_column.type},
        )

    usable = [row for row in rows if (row.get(spec.y) or "").strip()]
    if not usable:
        raise ValidationFailedError(f"column {spec.y!r} has no values")
    for row in usable:
        _x_value(row, spec)

    warnings: list[str] = []
    if source_kind == "synthetic_demo":
        warnings.append(f"数据来源：{SOURCE_LABELS['synthetic_demo']}")
    elif source_kind == "digitized_approximation":
        warnings.append(f"数据来源：{SOURCE_LABELS['digitized_approximation']}")

    if spec.error_bar != "none":
        groups = _repeats(usable, spec)
        if all(count < 2 for count in groups.values()):
            raise ValidationFailedError(
                "误差线需要同组重复测量；当前数据没有足够的重复测量 (error bars need repeated measurements per group)",
                details={"error_bar": spec.error_bar},
            )
        if any(count < 2 for count in groups.values()):
            warnings.append(
                "部分分组只有一次测量，已省略这些分组的误差线"
            )
    return warnings


def build_series(spec: PlotSpec, rows: list[Row]) -> list[Series]:
    """Group rows and compute the requested aggregate, deterministically."""
    grouped: dict[tuple[str, str], list[float]] = {}
    for row in rows:
        raw_y = (row.get(spec.y) or "").strip()
        if not raw_y:
            continue
        try:
            value = float(raw_y)
        except ValueError:
            raise ValidationFailedError(
                f"value {raw_y!r} in column {spec.y!r} is not numeric",
                details={"column": spec.y},
            ) from None
        x_value = _x_value(row, spec)
        group_value = (row.get(spec.group) or "").strip() if spec.group else ""
        grouped.setdefault((group_value, x_value), []).append(value)

    series: list[Series] = []
    labels = sorted({group for group, _ in grouped})
    for label in labels:
        x_values: list[str] = []
        y_values: list[float] = []
        errors: list[float] = []
        distributions: list[list[float]] = []
        entries = [(x_value, values) for (group, x_value), values in grouped.items() if group == label]
        if spec.chart_type in {"line", "scatter"}:
            entries.sort(key=lambda entry: float(entry[0]))
        else:
            entries.sort(key=lambda entry: entry[0])
        for x_value, values in entries:
            x_values.append(x_value)
            y_values.append(_aggregate(values, spec))
            distributions.append(values)
            if spec.error_bar != "none":
                deviation = stdev(values) if len(values) > 1 else 0.0
                errors.append(deviation / sqrt(len(values)) if spec.error_bar == "sem" else deviation)
        series.append(
            Series(
                label=label or spec.y,
                x=x_values,
                y=y_values,
                error=errors if spec.error_bar != "none" else None,
                distributions=distributions if spec.chart_type == "box" else None,
            )
        )
    if not series:
        raise ValidationFailedError("no data left after filtering missing values")
    return series


def _aggregate(values: list[float], spec: PlotSpec) -> float:
    if spec.aggregation == "mean":
        return mean(values)
    if spec.aggregation == "sum":
        return float(sum(values))
    if spec.aggregation == "count":
        return float(len(values))
    return values[0]


def _repeats(rows: list[Row], spec: PlotSpec) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    for row in rows:
        x_value = _x_value(row, spec)
        group_value = (row.get(spec.group) or "").strip() if spec.group else ""
        counts[(group_value, x_value)] = counts.get((group_value, x_value), 0) + 1
    return counts


def _x_value(row: Row, spec: PlotSpec) -> str:
    value = (row.get(spec.x) or "").strip()
    if spec.chart_type in {"line", "scatter"}:
        if not value:
            raise ValidationFailedError(
                "数值横轴存在缺失值，请补全横轴或删除对应的有效纵轴数据行",
                details={"column": spec.x},
            )
        try:
            float(value)
        except ValueError:
            raise ValidationFailedError(
                f"横轴列 {spec.x!r} 包含非数值 {value!r}",
                details={"column": spec.x},
            ) from None
    return value or "-"


def spec_from_request(request: PlotRequest, schema: DatasetSchema) -> PlotSpec:
    """Fill in column defaults from the dataset; explicit values are kept."""
    numeric = [column.name for column in schema.columns if column.type == "number"]
    strings = [column.name for column in schema.columns if column.type == "string"]
    y = request.y or (numeric[0] if numeric else None)
    x = request.x or (strings[0] if strings else (numeric[1] if len(numeric) > 1 else None))
    if y is None or x is None:
        raise ValidationFailedError(
            "dataset does not have enough typed columns to choose x and y",
            details={"columns": schema.names()[:20]},
        )
    aggregation = request.aggregation
    if request.error_bar != "none" and aggregation == "none":
        aggregation = "mean"
    return PlotSpec(
        dataset_id=request.dataset_id,
        chart_type=request.chart_type,
        x=x,
        y=y,
        group=request.group,
        aggregation=aggregation,
        error_bar=request.error_bar,
        title=request.title,
        y_label=request.y_label,
        units=request.units,
    )

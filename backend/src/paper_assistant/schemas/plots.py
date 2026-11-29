"""Plot contracts: dataset schema, plot spec and generated artifacts."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from paper_assistant.schemas.common import Contract

ChartType = Literal["line", "bar", "scatter", "box"]
Aggregation = Literal["none", "mean", "sum", "count"]
ErrorBar = Literal["none", "std", "sem"]
SourceKind = Literal["uploaded", "verified_paper_table", "digitized_approximation", "synthetic_demo"]
ColumnType = Literal["number", "string", "date", "empty"]
OutputFormat = Literal["png", "svg"]

SOURCE_LABELS: dict[str, str] = {
    "uploaded": "用户上传数据",
    "verified_paper_table": "论文表格（已核对）",
    "digitized_approximation": "从图片近似的数值（非精确原表）",
    "synthetic_demo": "演示用合成数据（不是真实实验结果）",
}


class DatasetColumn(Contract):
    name: str = Field(min_length=1, max_length=120)
    type: ColumnType
    non_empty: int = Field(ge=0)
    missing: int = Field(ge=0)


class DatasetSchema(Contract):
    columns: list[DatasetColumn]
    row_count: int = Field(ge=0)

    def column(self, name: str) -> DatasetColumn | None:
        for column in self.columns:
            if column.name == name:
                return column
        return None

    def names(self) -> list[str]:
        return [column.name for column in self.columns]


class DatasetSummary(Contract):
    dataset_id: str
    project_id: str
    name: str
    source_kind: SourceKind
    sha256: str
    schema_: DatasetSchema = Field(alias="schema")
    created_at: datetime

    model_config = Contract.model_config.copy()  # type: ignore[assignment]
    model_config["populate_by_name"] = True


class DatasetPreview(Contract):
    dataset_id: str
    rows: list[dict[str, str]]
    limit: int = Field(ge=1, le=20)
    truncated: bool


class PlotSpec(Contract):
    dataset_id: str = Field(min_length=1, max_length=64)
    chart_type: ChartType
    x: str = Field(min_length=1, max_length=120)
    y: str = Field(min_length=1, max_length=120)
    group: str | None = Field(default=None, max_length=120)
    aggregation: Aggregation = "none"
    error_bar: ErrorBar = "none"
    title: str = Field(default="", max_length=200)
    x_label: str | None = Field(default=None, max_length=120)
    y_label: str | None = Field(default=None, max_length=120)
    units: str | None = Field(default=None, max_length=40)
    palette: Literal["colorblind", "mono", "default"] = "colorblind"
    output_formats: list[Literal["png", "svg"]] = Field(
        default_factory=lambda: list[OutputFormat](("png", "svg"))
    )

    @model_validator(mode="after")
    def _check_combinations(self) -> PlotSpec:
        if self.chart_type == "box" and (self.aggregation != "none" or self.error_bar != "none"):
            raise ValueError("box charts use raw distributions without aggregation or error bars")
        if self.aggregation == "none" and self.error_bar != "none":
            raise ValueError("error bars require an aggregation over repeated measurements")
        if self.chart_type in {"line", "bar"} and self.aggregation == "count":
            raise ValueError("count aggregation is only meaningful for scatter/box")
        if self.x == self.y:
            raise ValueError("x and y must be different columns")
        return self


class PlotRequest(Contract):
    """What a user (or a skill) asks for; the service turns it into a PlotSpec."""

    dataset_id: str = Field(min_length=1, max_length=64)
    chart_type: ChartType = "bar"
    x: str | None = Field(default=None, max_length=120)
    y: str | None = Field(default=None, max_length=120)
    group: str | None = Field(default=None, max_length=120)
    aggregation: Aggregation = "mean"
    error_bar: ErrorBar = "none"
    title: str = Field(default="", max_length=200)
    y_label: str | None = Field(default=None, max_length=120)
    units: str | None = Field(default=None, max_length=40)


class PlotArtifacts(Contract):
    plot_id: str
    dataset_id: str
    png_artifact_id: str | None = None
    svg_artifact_id: str | None = None
    script_artifact_id: str | None = None
    spec_artifact_id: str | None = None
    manifest_artifact_id: str | None = None
    warnings: list[str] = Field(default_factory=list)
    script_path_hint: str = "figure.py"

"""Render a checked PlotSpec into reproducible artifacts.

Outputs (design section 11.5): ``figure.py``, ``plot_spec.json``,
``data_manifest.json``, ``figure.png`` and ``figure.svg``. The manifest records the
dataset hash and source kind so a figure can always be traced back to its data.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from paper_assistant.core.ids import new_id
from paper_assistant.core.logging import get_logger
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.plots.spec import Series
from paper_assistant.plots.templates import build_payload, draw, render_script
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.plots import (
    SOURCE_LABELS,
    DatasetSummary,
    PlotArtifacts,
    PlotSpec,
)

logger = get_logger(__name__)

GENERATOR_VERSION = "1.0.0"


class PlotRenderer:
    def __init__(self, store: ArtifactStore) -> None:
        self._store = store

    def render(
        self,
        *,
        spec: PlotSpec,
        dataset: DatasetSummary,
        series: list[Series],
        warnings: list[str] | None = None,
    ) -> PlotArtifacts:
        if not series:
            raise ValueError("cannot render a figure without series data")

        source_label = SOURCE_LABELS.get(dataset.source_kind, dataset.source_kind)
        title = spec.title or f"{spec.y} by {spec.x}"
        if dataset.source_kind == "synthetic_demo":
            title = f"{title}（演示数据）"
        y_label = spec.y_label or spec.y
        if spec.units:
            y_label = f"{y_label} ({spec.units})"

        payload = build_payload(
            spec=spec.model_dump(mode="json"),
            series=[
                {
                    "label": item.label,
                    "x": item.x,
                    "y": item.y,
                    "error": item.error,
                    "distributions": item.distributions,
                }
                for item in series
            ],
            title=title,
            y_label=y_label,
        )
        drawn = draw(payload)
        script = render_script(payload)

        manifest = {
            "generator_version": GENERATOR_VERSION,
            "created_at": datetime.now(UTC).isoformat(),
            "dataset": {
                "dataset_id": dataset.dataset_id,
                "name": dataset.name,
                "sha256": dataset.sha256,
                "source_kind": dataset.source_kind,
                "source_label": source_label,
                "row_count": dataset.schema_.row_count,
            },
            "spec": spec.model_dump(mode="json"),
            "series": drawn.stats["series"],
            "warnings": list(warnings or []),
        }

        plot_id = new_id()
        project_id = dataset.project_id
        png = self._store.put_bytes(
            project_id,
            ArtifactKind.PLOT_PNG,
            drawn.png,
            metadata={"plot_id": plot_id, "dataset_id": dataset.dataset_id},
        )
        svg = self._store.put_bytes(
            project_id,
            ArtifactKind.PLOT_SVG,
            drawn.svg,
            metadata={"plot_id": plot_id, "dataset_id": dataset.dataset_id},
        )
        script_artifact = self._store.put_bytes(
            project_id,
            ArtifactKind.PLOT_SCRIPT,
            script.encode("utf-8"),
            metadata={"plot_id": plot_id, "generator": GENERATOR_VERSION},
        )
        spec_artifact = self._store.put_bytes(
            project_id,
            ArtifactKind.PLOT_SPEC_JSON,
            json.dumps(spec.model_dump(mode="json"), ensure_ascii=False, indent=2).encode("utf-8"),
            metadata={"plot_id": plot_id},
        )
        manifest_artifact = self._store.put_bytes(
            project_id,
            ArtifactKind.PLOT_DATA_MANIFEST,
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            metadata={"plot_id": plot_id},
        )

        logger.info(
            "plot_rendered",
            extra={"event_type": "plot.rendered", "run_id": plot_id},
        )
        return PlotArtifacts(
            plot_id=plot_id,
            dataset_id=dataset.dataset_id,
            png_artifact_id=png.artifact_id,
            svg_artifact_id=svg.artifact_id,
            script_artifact_id=script_artifact.artifact_id,
            spec_artifact_id=spec_artifact.artifact_id,
            manifest_artifact_id=manifest_artifact.artifact_id,
            warnings=list(warnings or []),
        )

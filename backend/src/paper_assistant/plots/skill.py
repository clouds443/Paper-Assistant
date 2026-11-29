"""Wire the plotting skill to the dataset/plot services.

Kept here (not inline in the worker entry point) so the exact function the worker
injects is the one under test.
"""

from __future__ import annotations

from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.plots.dataset import DatasetService
from paper_assistant.plots.renderer import PlotRenderer
from paper_assistant.plots.spec import build_series, spec_from_request, validate_spec
from paper_assistant.schemas.plots import PlotArtifacts, PlotRequest


def make_figure_renderer(
    datasets: DatasetService, store: ArtifactStore
) -> callable[[str, PlotRequest], PlotArtifacts]:  # type: ignore[valid-type]
    renderer = PlotRenderer(store)

    def render(project_id: str, request: PlotRequest) -> PlotArtifacts:
        summary = datasets.get(request.dataset_id)
        if summary.project_id != project_id:
            raise ValidationFailedError(
                "dataset belongs to another project",
                details={"dataset_id": request.dataset_id},
            )
        rows = datasets.rows(request.dataset_id)
        spec = spec_from_request(request, summary.schema_)
        warnings = validate_spec(spec, summary.schema_, rows, source_kind=summary.source_kind)
        series = build_series(spec, rows)
        return renderer.render(spec=spec, dataset=summary, series=series, warnings=warnings)

    return render

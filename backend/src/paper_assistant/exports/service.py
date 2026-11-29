"""Export orchestration: one document, several formats, one revision.

The HTML, JSON, PDF and citation files are all produced from the same
``ExportDocument`` instance, so a downloaded PDF cannot silently belong to a
different revision than the HTML beside it.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import Field

from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.core.ids import new_id
from paper_assistant.exports.bibliography import SourceMetadata, to_bibtex, to_ris
from paper_assistant.exports.html import FigureView, HtmlRenderer, SectionView
from paper_assistant.exports.pdf import BrowserPdfExporter, PdfUnavailableError
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.schemas.common import ArtifactKind, Contract
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.review import MatrixRow, ReviewSelector

MAX_FIGURES = 12
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@dataclass
class ExportDocument:
    project_id: str
    title: str
    subtitle: str = ""
    revision: str = "r1"
    summary: str = ""
    sections: list[SectionView] = field(default_factory=list)
    evidence: list[EvidenceRef] = field(default_factory=list)
    sources: list[SourceMetadata] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    source_review: ReviewSelector | None = None
    validated_sha256: str | None = None
    corpus_snapshot_id: str | None = None
    matrix: list[MatrixRow] = field(default_factory=list)
    paper_titles: dict[str, str] = field(default_factory=dict)


class ExportResult(Contract):
    """Export outcome.

    A Pydantic model (not a dataclass) so it appears in the OpenAPI schema and the
    frontend can bind to it instead of hand-writing the shape.
    """

    export_id: str
    revision: str
    artifact_ids: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    pdf_unavailable_reason: str | None = None
    source_review: ReviewSelector | None = None
    validated_sha256: str | None = None


def validate_formats(formats: list[str]) -> list[str]:
    if not formats or any(item not in {"html", "zip", "pdf", "bib", "ris"} for item in formats):
        raise ValidationFailedError("unsupported or empty export formats", details={"formats": formats[:5]})
    return list(dict.fromkeys(formats))


class ExportService:
    def __init__(self, store: ArtifactStore) -> None:
        self._store = store
        self._html = HtmlRenderer()

    def export(
        self,
        document: ExportDocument,
        *,
        formats: list[str] | None = None,
        figures: dict[str, bytes] | None = None,
    ) -> ExportResult:
        requested = validate_formats(formats if formats is not None else ["html", "zip"])
        figures = figures or {}
        if len(figures) > MAX_FIGURES:
            raise ValidationFailedError("too many figures for one export")

        figure_views: list[FigureView] = []
        for name in figures:
            if not _SAFE_NAME.match(name):
                raise ValidationFailedError(
                    "figure file name is not safe", details={"name": name[:64]}
                )
            figure_views.append(
                FigureView(path=f"assets/{name}", alt=name, caption=name)
            )

        bundle = self._html.render(
            title=document.title,
            subtitle=document.subtitle,
            revision_line=f"修订：{document.revision}",
            summary=document.summary,
            sections=document.sections,
            evidence=document.evidence,
            bibliography=[item.title for item in document.sources],
            warnings=document.warnings,
            figures=figure_views,
            matrix=document.matrix,
            paper_titles=document.paper_titles,
        )

        export_id = new_id()
        results: dict[str, str] = {}
        warnings = list(document.warnings)
        pdf_reason: str | None = None

        html_artifact = self._store.put_bytes(
            document.project_id,
            ArtifactKind.REPORT_HTML,
            bundle.html.encode("utf-8"),
            metadata={"export_id": export_id, "revision": document.revision},
        )
        results["html"] = html_artifact.artifact_id

        if "bib" in requested:
            bib = to_bibtex(document.sources)
            results["bib"] = self._store.put_bytes(
                document.project_id, ArtifactKind.BIBLIOGRAPHY_BIB, bib.encode("utf-8")
            ).artifact_id
        if "ris" in requested:
            ris = to_ris(document.sources)
            results["ris"] = self._store.put_bytes(
                document.project_id, ArtifactKind.BIBLIOGRAPHY_RIS, ris.encode("utf-8")
            ).artifact_id

        with tempfile.TemporaryDirectory(prefix="paper-assistant-export-") as tmp:
            bundle_dir = Path(tmp)
            (bundle_dir / "report.html").write_text(bundle.html, encoding="utf-8")
            (bundle_dir / "report.css").write_text(bundle.css, encoding="utf-8")
            (bundle_dir / "document.json").write_text(
                json.dumps(
                    {
                        "project_id": document.project_id,
                        "source_review": document.source_review.model_dump(mode="json") if document.source_review else None,
                        "validated_sha256": document.validated_sha256,
                        "corpus_snapshot_id": document.corpus_snapshot_id,
                        "matrix": [row.model_dump(mode="json") for row in document.matrix],
                        "paper_titles": document.paper_titles,
                        "revision": document.revision,
                        "title": document.title,
                        "subtitle": document.subtitle,
                        "summary": document.summary,
                        "sections": [
                            {
                                "title": section.title,
                                "paragraphs": section.paragraphs,
                                "claims": section.claims,
                            }
                            for section in document.sections
                        ],
                        "evidence": [
                            item.model_dump(mode="json") for item in document.evidence
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            if figures:
                assets = bundle_dir / "assets"
                assets.mkdir(exist_ok=True)
                for name, payload in figures.items():
                    (assets / name).write_bytes(payload)

            if "pdf" in requested:
                try:
                    pdf_result = BrowserPdfExporter().export(bundle_dir)
                    results["pdf"] = self._store.put_bytes(
                        document.project_id,
                        ArtifactKind.REPORT_PDF,
                        pdf_result.pdf,
                        metadata={
                            "export_id": export_id,
                            "revision": document.revision,
                            "browser": pdf_result.browser,
                        },
                    ).artifact_id
                except PdfUnavailableError as exc:
                    pdf_reason = exc.message
                    warnings.append(f"PDF 未生成：{exc.message}")

            if "zip" in requested:
                manifest = {
                    "schema_version": 1, "project_id": document.project_id,
                    "source_review": document.source_review.model_dump(mode="json") if document.source_review else None,
                    "validated_sha256": document.validated_sha256,
                    "corpus_snapshot_id": document.corpus_snapshot_id,
                    "source_version_ids": sorted({ref.document_version_id for ref in document.evidence if ref.document_version_id}),
                    "requested_formats": requested, "available_formats": [*results, "zip"],
                    "pdf_unavailable_reason": pdf_reason, "warnings": warnings,
                    "files": {path.relative_to(bundle_dir).as_posix(): {
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        "size_bytes": path.stat().st_size,
                    } for path in sorted(bundle_dir.rglob("*")) if path.is_file() and path.name != "report.pdf"},
                }
                (bundle_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                    for path in sorted(bundle_dir.rglob("*")):
                        if path.is_file():
                            relative = path.relative_to(bundle_dir).as_posix()
                            if relative.startswith("report.pdf"):
                                continue
                            archive.write(path, arcname=relative)
                results["zip"] = self._store.put_bytes(
                    document.project_id,
                    ArtifactKind.EXPORT_BUNDLE,
                    buffer.getvalue(),
                    metadata={"export_id": export_id, "revision": document.revision},
                ).artifact_id

        return ExportResult(
            export_id=export_id,
            revision=document.revision,
            artifact_ids=results,
            warnings=warnings,
            pdf_unavailable_reason=pdf_reason,
            source_review=document.source_review,
            validated_sha256=document.validated_sha256,
        )

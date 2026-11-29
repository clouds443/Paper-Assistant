"""O05-B: a durable, readable OCR source revision.

A publication is only meaningful together with the content it was built from: the
kept native blocks, the OCR text that actually entered the text layer, the source
coordinates and where each piece came from. The revision is stored as its own
artifact so the PDF, the manifest and later readers/indexes can all point at one
readable object instead of re-deriving "latest" state.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from paper_assistant.schemas.common import ArtifactKind


@dataclass
class RevisionPage:
    page_index: int
    status: str
    native_blocks: list[dict[str, Any]] = field(default_factory=list)
    ocr_regions: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"page_index": self.page_index, "status": self.status,
                "native_blocks": self.native_blocks, "ocr_regions": self.ocr_regions}


@dataclass
class OCRSourceRevision:
    source_sha256: str
    paper_id: str
    document_version_id: str
    engine: str
    engine_version: str
    config_hash: str
    render_dpi: float
    geometry_revision: str
    pages: list[RevisionPage] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"source_sha256": self.source_sha256, "paper_id": self.paper_id,
                "document_version_id": self.document_version_id, "engine": self.engine,
                "engine_version": self.engine_version, "config_hash": self.config_hash,
                "render_dpi": self.render_dpi, "geometry_revision": self.geometry_revision,
                "pages": [page.to_dict() for page in self.pages]}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> OCRSourceRevision:
        pages = [RevisionPage(page_index=item["page_index"], status=item["status"],
                              native_blocks=item.get("native_blocks", []),
                              ocr_regions=item.get("ocr_regions", []))
                 for item in value.get("pages", [])]
        return cls(source_sha256=value["source_sha256"], paper_id=value["paper_id"],
                   document_version_id=value["document_version_id"], engine=value["engine"],
                   engine_version=value["engine_version"], config_hash=value["config_hash"],
                   render_dpi=float(value["render_dpi"]),
                   geometry_revision=value["geometry_revision"], pages=pages)


def save_revision(store: Any, project_id: str, revision: OCRSourceRevision,
                  *, run_id: str | None = None) -> str:
    payload = json.dumps(revision.to_dict(), ensure_ascii=False).encode()

    stored = store.put_bytes(project_id, ArtifactKind.OCR_SOURCE_REVISION, payload,
                             metadata={"source_sha256": revision.source_sha256,
                                       "document_version_id": revision.document_version_id,
                                       "config_hash": revision.config_hash},
                             run_id=run_id)
    return str(stored.artifact_id)


def load_revision(store: Any, project_id: str, artifact_id: str) -> OCRSourceRevision:
    return OCRSourceRevision.from_dict(json.loads(store.read_bytes(project_id, artifact_id)))

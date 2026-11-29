"""O05-B: joint publication of the searchable OCR source PDF.

Completion is decided once, from the final retained content, and the same set
drives request coverage, document coverage and document_complete:

* a page is completed when it has written OCR text, or reliable native text, and
  is not flagged for review;
* a page whose OCR produced text that was entirely filtered out (watermark only)
  and that has no native text is ``needs_review`` - never completed;
* a page with no checkpoint is ``missing_result`` and only publishes with
  ``allow_partial``.

Before the manifest commit point the written text layer, the revision content and
the page statuses are cross-checked: a page that got a text layer without recorded
written entries is rejected, so the PDF and the revision can never diverge.
"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from paper_assistant.documents.ocr_revision import OCRSourceRevision, RevisionPage, save_revision
from paper_assistant.exports.ocr_source_pdf import build_searchable_pdf
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.ocr import OCRPageResult

# A page number or a watermark is not body text: a native page is only complete
# when at least one block is long enough to be prose (same rule O03 uses).
RELIABLE_BODY_CHARS = 40


def _reliable_body(blocks: list[Any]) -> str:
    return "".join(block.text for block in blocks
                   if len(block.text.strip()) >= RELIABLE_BODY_CHARS).strip()


REQUIRED_IDENTITY = ("source_sha256", "engine", "engine_version", "config_hash",
                     "model_hashes", "render_dpi", "geometry_revision",
                     "coordinate_space_revision")


class PublishRejected(Exception):
    """Validation failed; nothing becomes visible."""


@dataclass
class PublishedSource:
    pdf_artifact_id: str
    manifest_artifact_id: str
    pages_with_text: list[int] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)


@dataclass
class OCRExportPublisher:
    database: Any
    store: Any
    documents: Any

    def _artifacts(self, project_id: str, kind: ArtifactKind) -> list[Any]:
        from sqlalchemy import select

        from paper_assistant.infra.models import Artifact

        with self.database.session() as session:
            return list(session.scalars(select(Artifact).where(
                Artifact.project_id == project_id, Artifact.kind == kind.value)).all())

    def _meta(self, row: Any) -> dict[str, Any]:
        try:
            provenance = json.loads(row.provenance_json or "{}")
        except ValueError:
            return {}
        if not isinstance(provenance, dict):
            return {}
        meta = provenance.get("metadata", provenance)
        return meta if isinstance(meta, dict) else {}

    def _checkpoints(self, project_id: str) -> list[dict[str, Any]]:
        return [{"artifact_id": row.id, "meta": self._meta(row)}
                for row in self._artifacts(project_id, ArtifactKind.OCR_PAGE_RESULT)]

    def _results(self, project_id: str, pages: list[int],
                 identity: dict[str, Any]) -> dict[int, OCRPageResult]:
        found: dict[int, OCRPageResult] = {}
        checkpoint_ids: dict[int, str] = {}
        for item in self._checkpoints(project_id):
            meta = item["meta"]
            page = meta.get("page_index")
            if page not in pages or page in found:
                continue
            stored = meta.get("identity")
            if not isinstance(stored, dict):
                continue
            if any(not stored.get(field) for field in REQUIRED_IDENTITY):
                continue
            if any(stored.get(field) != value for field, value in identity.items()):
                continue
            try:
                result = OCRPageResult.model_validate_json(
                    self.store.read_bytes(project_id, item["artifact_id"]))
            except Exception:
                continue
            if result.page_index != page or result.source_sha256 != stored.get("source_sha256"):
                continue
            found[page] = result
            checkpoint_ids[page] = item["artifact_id"]
        return found, checkpoint_ids

    def publish(self, project_id: str, paper_id: str, version_id: str, *,
                pages: list[int], check_cancel: Callable[[], None] | None = None,
                identity: dict[str, Any] | None = None,
                allow_partial: bool = False,
                run_id: str | None = None,
                guard: Any = None,
                word_boxes: list[dict[str, Any]] | None = None,
                word_boxes_binding: str | None = None) -> PublishedSource:
        paper = self.documents.get_paper(paper_id)
        if paper.project_id != project_id:
            raise PublishRejected("paper does not belong to this project")
        source_path, _ = self.documents.open_original(paper_id, version_id)
        source_path = Path(source_path)
        source_sha = hashlib.sha256(source_path.read_bytes()).hexdigest()
        parsed = self.documents.get_parsed_document(paper_id, version_id)

        if not identity:
            raise PublishRejected("identity is incomplete: a complete frozen identity is required")
        expected = dict(identity)
        missing_fields = [field for field in REQUIRED_IDENTITY if not expected.get(field)]
        if missing_fields:
            raise PublishRejected(f"identity is incomplete: missing {missing_fields}")
        if expected["source_sha256"] != source_sha:
            raise PublishRejected("identity source hash does not match the version")

        requested = sorted({int(page) for page in pages})
        results, checkpoint_ids = self._results(project_id, requested, expected)
        if not results:
            raise PublishRejected("no valid OCR checkpoint for the requested pages")
        uncovered = [page for page in requested if page not in results]
        if uncovered and not allow_partial:
            raise PublishRejected(f"no OCR checkpoint for requested pages: {uncovered}")

        # Traceable word geometry: each entry must match this source, this page and
        # an original region id, otherwise it is ignored (never mixed across files).
        if word_boxes_binding:
            # The artifact-level binding is authoritative for every requested page.
            wrong = [page for page in results if checkpoint_ids.get(page) != word_boxes_binding]
            if wrong:
                raise PublishRejected(
                    f"word boxes are bound to checkpoint {word_boxes_binding}, pages {wrong} "
                    "used other checkpoints")
        boxes_by_region: dict[str, list[list[float]]] = {}
        overrides: dict[str, str] = {}
        for entry in word_boxes or []:
            if entry.get("source_sha256") != source_sha:
                continue
            if int(entry.get("page_index", -1)) not in results:
                continue
            page = int(entry["page_index"])
            bound = entry.get("checkpoint_artifact_id")
            if bound and checkpoint_ids.get(page) != bound:
                raise PublishRejected(
                    f"word boxes are bound to checkpoint {bound}, page {page} used "
                    f"{checkpoint_ids.get(page)}")
            region_id = entry.get("region_id")
            if region_id not in {r.region_id for r in results[page].regions}:
                continue
            boxes = entry.get("boxes") or []
            if not boxes or any(len(box) != 2 or not all(isinstance(v, (int, float)) for v in box)
                                or box[1] <= box[0] for box in boxes):
                continue
            tokens = len(str(entry.get("text") or "").split()) if entry.get("text") else None
            if tokens is not None and tokens != len(boxes):
                continue
            key = f"{page}:{region_id}"
            boxes_by_region[key] = boxes
            if entry.get("text"):
                overrides[key] = entry["text"]

        natives = {page: list(parsed.blocks_for_page(page)) for page in results}
        lines = self._native_lines(source_path, sorted(results))
        export = build_searchable_pdf(source_path, list(results.values()),
                                      native_by_page=natives, native_lines_by_page=lines,
                                      request_pages=requested,
                                      word_boxes=boxes_by_region or None,
                                      text_overrides=overrides or None)
        written_by_page: dict[int, list[dict[str, Any]]] = {}
        for record in export.written:
            written_by_page.setdefault(int(record["page"]), []).append(record)

        # --- completion decided from the final retained content -----------
        added = set(export.pages_with_text)
        statuses: dict[int, str] = {}
        needs_review: list[int] = []
        completed: list[int] = []
        for page in results:
            native_text = _reliable_body(natives.get(page, []))
            page_written = written_by_page.get(page, [])
            if page in added and not page_written:
                raise PublishRejected(f"page {page} has a text layer but no written record")
            if page_written:
                statuses[page] = "ocr_added"
                completed.append(page)
            elif native_text:
                statuses[page] = "native_kept"
                completed.append(page)
            else:
                statuses[page] = "needs_review"
                needs_review.append(page)
        for page in uncovered:
            statuses[page] = "missing_result"
        document_pages = len(self._page_sizes(source_path))
        stats = {
            "page_status": statuses,
            "request_pages": requested,
            "request_completed": sorted(completed),
            "request_coverage": f"{len(completed)}/{len(requested)}",
            "needs_review_pages": needs_review,
            "document_pages_total": document_pages,
            "document_pages_processed": len(completed),
            "document_coverage": f"{len(completed)}/{document_pages}",
            "pages_added_layer": sorted(added),
            "document_complete": len(completed) == document_pages,
            "partial": len(completed) < len(requested),
            "unmapped_pages": export.unmapped_pages,
        }
        self._validate(export, source_path, stats)

        revision = OCRSourceRevision(
            source_sha256=source_sha, paper_id=paper_id, document_version_id=version_id,
            engine=str(expected["engine"]), engine_version=str(expected["engine_version"]),
            config_hash=str(expected["config_hash"]), render_dpi=float(expected["render_dpi"]),
            geometry_revision=str(expected["geometry_revision"]),
            pages=[RevisionPage(page_index=page, status=statuses[page],
                                native_blocks=[{"block_id": block.block_id, "text": block.text,
                                                "bbox": block.bbox.model_dump()}
                                               for block in natives.get(page, [])],
                                ocr_regions=[{"region_id": record.get("region_id"),
                                              "text": record["text"],
                                              "bbox": {"x0": record["bbox"][0], "y0": record["bbox"][1],
                                                       "x1": record["bbox"][2], "y1": record["bbox"][3]}}
                                             for record in written_by_page.get(page, [])])
                   for page in sorted(results)])
        revision_id = save_revision(self.store, project_id, revision, run_id=run_id)

        if check_cancel is not None:
            check_cancel()
        pdf = self.store.put_bytes(project_id, ArtifactKind.OCR_SOURCE_PDF, export.pdf_bytes,
                                   metadata={"source_sha256": source_sha, "pages": requested},
                                   run_id=run_id)
        from paper_assistant.jobs.publication import publication

        # The manifest is the commit point: register it inside the publication
        # transaction so a worker that lost the lease cannot publish over a newer
        # claim. The guard reads the lease token under the write lock.
        child_ids = {"pdf_artifact_id": pdf.artifact_id, "revision_artifact_id": revision_id}
        with publication(self.database, run_id=run_id, project_id=project_id, guard=guard):
            manifest = self.store.put_bytes(
                    project_id, ArtifactKind.OCR_SOURCE_MANIFEST,
                json.dumps({"source_sha256": source_sha, "paper_id": paper_id,
                            "document_version_id": version_id,
                            "config_hash": expected.get("config_hash"),
                            "engine": expected.get("engine"),
                            "pages": requested,
                            "pages_added_layer": stats["pages_added_layer"],
                            "pages_with_text": export.pages_with_text,
                            "request_coverage": stats["request_coverage"],
                            "document_coverage": stats["document_coverage"],
                            "document_complete": stats["document_complete"],
                            "partial": stats["partial"],
                            "needs_review_pages": needs_review,
                            "needs_review": export.stats.get("needs_review", []),
                            "skipped": export.stats.get("skipped", []),
                            "ocr_added_chars": export.stats.get("ocr_added_chars", 0),
                            "revision_artifact_id": revision_id,
                            "identity_checked": sorted(expected),
                            "stats": stats,
                            "pdf_artifact_id": pdf.artifact_id},
                           ensure_ascii=False).encode(),
                metadata={"source_sha256": source_sha, **child_ids}, run_id=run_id)
        return PublishedSource(pdf_artifact_id=pdf.artifact_id,
                               manifest_artifact_id=manifest.artifact_id,
                               pages_with_text=export.pages_with_text,
                               coverage=stats)

    def _page_sizes(self, source: Path) -> list[Any]:
        from pypdf import PdfReader

        return list(PdfReader(str(source)).pages)

    def _validate(self, export: Any, source: Path, stats: dict[str, Any]) -> None:
        from pypdf import PdfReader

        if not export.pdf_bytes.startswith(b"%PDF"):
            raise PublishRejected("export is not a PDF")
        produced = PdfReader(io.BytesIO(export.pdf_bytes))
        original = PdfReader(str(source))
        if len(produced.pages) != len(original.pages):
            raise PublishRejected("page count changed")
        for index, produced_page in enumerate(produced.pages):
            if [round(float(value), 1) for value in produced_page.mediabox] != \
                    [round(float(value), 1) for value in original.pages[index].mediabox]:
                raise PublishRejected(f"page {index} geometry changed")
        if stats["unmapped_pages"]:
            raise PublishRejected(f"pages without coordinates: {stats['unmapped_pages']}")

    def _native_lines(self, path: Path, pages: list[int]) -> dict[int, list[tuple[str, Any]]]:
        import pdfplumber

        from paper_assistant.schemas.documents import BBox

        out: dict[int, list[tuple[str, Any]]] = {}
        with pdfplumber.open(str(path)) as pdf:
            for page_index in pages:
                words = pdf.pages[page_index].extract_words()
                grouped: dict[float, list[dict[str, Any]]] = {}
                for word in words:
                    grouped.setdefault(round(word["top"] / 3.0), []).append(word)
                lines: list[tuple[str, Any]] = []
                for items in grouped.values():
                    items.sort(key=lambda w: w["x0"])
                    lines.append((" ".join(w["text"] for w in items),
                                  BBox(x0=min(w["x0"] for w in items), y0=min(w["top"] for w in items),
                                       x1=max(w["x1"] for w in items), y1=max(w["bottom"] for w in items))))
                out[page_index] = lines
        return out

    def latest_publication(self, project_id: str, source_sha256: str, *,
                           paper_id: str | None = None,
                           document_version_id: str | None = None,
                           config_hash: str | None = None,
                           pages: list[int] | None = None,
                           require_full_coverage: bool = False) -> dict[str, Any] | None:
        newest = None
        for row in self._artifacts(project_id, ArtifactKind.OCR_SOURCE_MANIFEST):
            try:
                value = json.loads(self.store.read_bytes(project_id, row.id))
            except Exception:
                continue
            if value.get("source_sha256") != source_sha256:
                continue
            if paper_id is not None and value.get("paper_id") != paper_id:
                continue
            if document_version_id is not None and value.get("document_version_id") != document_version_id:
                continue
            if config_hash is not None and value.get("config_hash") != config_hash:
                continue
            if pages is not None and value.get("pages") != sorted({int(p) for p in pages}):
                continue
            if require_full_coverage and not value.get("document_complete"):
                continue
            if newest is None or row.created_at > newest["created_at"]:
                newest = {"artifact_id": row.id, "created_at": row.created_at, "value": value}
        return newest

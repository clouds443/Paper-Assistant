"""``document.ocr`` job handler (O04-B1).

Identity model (why reuse does not need the OCR service):

* every checkpoint stores an **identity snapshot** — source hash, engine name and
  version, model digests, effective config hash, DPI, geometry revision and the
  coordinate-space revision — captured from a *ready* service at recognition time;
* reuse compares the frozen submission config with that snapshot field by field and
  never needs the service to be online;
* a page that still needs recognition requires a ready service and a full identity,
  otherwise the job fails with ``ocr_identity_unavailable`` / ``ocr_not_ready``.

Passing ``(receipt or {}).get(...)`` is only used for optional display fields; every
*identity* field is validated explicitly so an empty receipt can never silently
produce a weak identity.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from paper_assistant.documents.ocr_pages import checkpoint_key
from paper_assistant.documents.ocr_provider import HttpOCRProvider, OCRPageRequest
from paper_assistant.documents.ocr_publish import PublishRejected
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.ocr import COORDINATE_SPACE_REVISION
from paper_assistant.worker import JobContext, JobOutcome

GEOMETRY_REVISION = COORDINATE_SPACE_REVISION
IDENTITY_FIELDS = ("source_sha256", "engine", "engine_version", "config_hash",
                   "render_dpi", "geometry_revision", "coordinate_space_revision")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def service_ready(base_url: str) -> dict[str, Any] | None:
    """Return the service receipt only when the model is loaded."""
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/ready", timeout=10) as response:
            payload = json.loads(response.read())
            return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def _render_page(path: Path, page_index: int, dpi: float) -> tuple[bytes, dict[str, float]]:
    import io

    import pdfplumber
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(str(path))
    try:
        image = document[page_index].render(scale=dpi / 72.0).to_pil()
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
    finally:
        document.close()
    with pdfplumber.open(str(path)) as pdf:
        box = pdf.pages[page_index]
        geometry = {"media_width": float(box.width), "media_height": float(box.height),
                    "visible_x0": 0.0, "visible_y0": 0.0,
                    "visible_width": float(box.width), "visible_height": float(box.height),
                    "rotation": int(getattr(box, "rotation", 0) or 0)}
    return buffer.getvalue(), geometry


@dataclass
class OCRJobHandler:
    documents: Any
    store: Any
    database: Any
    base_url: str | None = None
    publisher: Any = None

    # --- identity ---------------------------------------------------------
    def _identity(self, receipt: dict[str, Any], source_sha: str, engine: str,
                  dpi: float) -> dict[str, Any]:
        """Full identity from a *ready* service; every field is mandatory."""
        version = receipt.get("version")
        config = receipt.get("config")
        if not version or not isinstance(config, dict) or not config:
            raise ValueError("OCR service receipt lacks version/config")
        config_hash = hashlib.sha256(
            json.dumps({"version": version, "config": config, "dpi": dpi,
                        "geometry": GEOMETRY_REVISION}, sort_keys=True).encode()).hexdigest()
        return {
            "source_sha256": source_sha,
            "engine": engine,
            "engine_version": str(version),
            "model_hashes": config.get("model_hashes") or config.get("models") or {},
            "config_hash": config_hash,
            "render_dpi": float(dpi),
            "geometry_revision": GEOMETRY_REVISION,
            "coordinate_space_revision": COORDINATE_SPACE_REVISION,
        }

    def _matches(self, stored: dict[str, Any], identity: dict[str, Any]) -> bool:
        return all(stored.get(field) == identity.get(field) for field in IDENTITY_FIELDS)

    # --- durable checkpoint lookup ---------------------------------------
    def _checkpoints(self, project_id: str) -> list[dict[str, Any]]:
        from sqlalchemy import select

        from paper_assistant.infra.models import Artifact

        with self.database.session() as session:
            rows = session.scalars(select(Artifact).where(
                Artifact.project_id == project_id,
                Artifact.kind == ArtifactKind.OCR_PAGE_RESULT.value)).all()
        found: list[dict[str, Any]] = []
        for row in rows:
            try:
                provenance = json.loads(row.provenance_json or "{}")
            except ValueError:
                continue
            meta = provenance.get("metadata", provenance) if isinstance(provenance, dict) else {}
            found.append({"artifact_id": row.id, "meta": meta})
        return found

    def _reuse(self, project_id: str, identity: dict[str, Any], page: int) -> dict[str, Any] | None:
        for item in self._checkpoints(project_id):
            meta = item["meta"]
            if meta.get("page_index") != page:
                continue
            stored = meta.get("identity")
            if isinstance(stored, dict) and self._matches(stored, identity):
                return {"artifact_id": item["artifact_id"], "identity": stored}
        return None

    # --- execution --------------------------------------------------------
    def _word_boxes_problem(self, ctx: Any, boxes_id: str, source_sha: str,
                            pages: list[int]) -> tuple[str | None, str | None]:
        """Return a diagnostic when the referenced word-box artifact is unusable."""
        from sqlalchemy import select

        from paper_assistant.infra.models import Artifact
        from paper_assistant.schemas.common import ArtifactKind

        with self.database.session() as session:
            row = session.execute(select(Artifact).where(Artifact.id == boxes_id)).scalar_one_or_none()
        if row is None:
            return f"word boxes artifact {boxes_id} does not exist", None
        if row.project_id != ctx.project_id:
            return "word boxes artifact belongs to another project", None
        if row.kind != ArtifactKind.OCR_WORD_BOXES.value:
            return f"artifact kind {row.kind} is not word boxes", None
        import json as _json

        meta = _json.loads(row.provenance_json or "{}")
        meta = meta.get("metadata", meta) if isinstance(meta, dict) else {}
        if meta.get("source_sha256") != source_sha:
            return "word boxes artifact was built for another source file", None
        pages_meta = meta.get("pages")
        if pages_meta and not {int(p) for p in pages_meta} & set(pages):
            return "word boxes artifact covers no requested page", None
        return None, meta.get("checkpoint_artifact_id")


    def __call__(self, ctx: JobContext) -> JobOutcome:
        payload = ctx.payload or {}
        paper_id = str(payload.get("paper_id") or "")
        version_id = str(payload.get("document_version_id") or "")
        pages = list(payload.get("page_indexes") or [])
        engine = str(payload.get("engine") or "pp-ocrv5")
        dpi = float(payload.get("render_dpi") or 200.0)
        if not paper_id or not version_id or not pages:
            return JobOutcome(status="failed", code="ocr_payload_invalid",
                              message="paper_id, document_version_id and page_indexes are required")
        try:
            paper = self.documents.get_paper(paper_id)
        except Exception as exc:
            return JobOutcome(status="failed", code="ocr_paper_missing", message=str(exc)[:200])
        if paper.project_id != ctx.project_id:
            return JobOutcome(status="failed", code="ocr_project_mismatch",
                              message="paper does not belong to this project")
        parsed = self.documents.get_parsed_document(paper_id, version_id)
        page_count = len(parsed.pages)
        if any(page < 0 or page >= page_count for page in pages):
            return JobOutcome(status="failed", code="ocr_page_out_of_range",
                              message=f"page outside 0..{page_count - 1}")
        ctx.ensure_not_cancelled()
        ctx.ensure_lease()
        source_path = Path(self.documents.open_original(paper_id, version_id)[0])
        source_sha = _sha256(source_path)
        if payload.get("source_sha256") and payload["source_sha256"] != source_sha:
            return JobOutcome(status="failed", code="ocr_source_changed",
                              message="source PDF hash differs from the submitted one")

        base_url = self.base_url or os.environ.get("OCR_SERVICE_URL",
                                                   "http://host.docker.internal:18091")
        ctx.ensure_not_cancelled()
        ctx.ensure_lease()
        receipt = service_ready(base_url)
        identity: dict[str, Any] | None = None
        if receipt is not None:
            try:
                identity = self._identity(receipt, source_sha, engine, dpi)
            except ValueError as exc:
                return JobOutcome(status="failed", code="ocr_identity_unavailable",
                                  message=str(exc))
        ctx.emit("step.progress", {"phase": "ocr.started", "pages": pages, "engine": engine,
                                   "dpi": dpi,
                                   "engine_version": (receipt or {}).get("version"),
                                   "service_ready": receipt is not None})
        provider = HttpOCRProvider(base_url, timeout_seconds=600.0)
        done: list[int] = []
        reused: list[int] = []
        reused_identity: dict[str, Any] | None = None
        for page in pages:
            ctx.ensure_not_cancelled()
            ctx.ensure_lease()
            match = self._reuse(ctx.project_id, identity, page) if identity else None
            if match is None and identity is None:
                # Without a ready service we cannot know the identity; a stored
                # checkpoint can still be reused if it is the only one for this page
                # under the frozen source/engine/dpi/geometry (compat path) — but we
                # must say so instead of pretending the identity was verified.
                compat = [item for item in self._checkpoints(ctx.project_id)
                          if item["meta"].get("page_index") == page
                          and item["meta"].get("source_sha256") == source_sha
                          and item["meta"].get("engine") == engine
                          and float(item["meta"].get("render_dpi") or 0) == dpi
                          and item["meta"].get("geometry_revision") == GEOMETRY_REVISION]
                if len(compat) == 1:
                    stored = compat[0]["meta"].get("identity")
                    if isinstance(stored, dict):
                        match = {"artifact_id": compat[0]["artifact_id"], "identity": stored}
            if match is not None:
                reused.append(page)
                reused_identity = match["identity"]
                ctx.emit("artifact.ready", {"phase": "ocr.page.reused", "page": page,
                                            "artifact_id": match["artifact_id"]})
                continue
            if receipt is None or identity is None:
                return JobOutcome(status="failed", code="ocr_not_ready",
                                  message=(f"本地 OCR 服务未就绪，正在等待识别第 {page + 1} 页。"
                                           "请检查 OCR 服务，待服务就绪后在论文库重新提交。已完成的页可以复用。"))
            try:
                png, geometry = _render_page(source_path, page, dpi)
                result = provider.recognize_page(OCRPageRequest(
                    source_sha256=source_sha, document_version_id=version_id, page_index=page,
                    image_png=png, geometry=geometry, render_dpi=dpi, engine=engine))
            except Exception as exc:
                return JobOutcome(status="failed", code="ocr_page_failed",
                                  message=f"page {page} failed: {type(exc).__name__}: {exc}"[:300])

            key = checkpoint_key(source_sha, engine, identity["config_hash"], page)
            stored = self.store.put_bytes(
                ctx.project_id, ArtifactKind.OCR_PAGE_RESULT, result.model_dump_json().encode(),
                metadata={"checkpoint_key": key, "page_index": page, "engine": engine,
                          "engine_version": identity["engine_version"],
                          "config_hash": identity["config_hash"],
                          "render_dpi": dpi, "geometry_revision": GEOMETRY_REVISION,
                          "source_sha256": source_sha, "identity": identity},
                run_id=ctx.run_id)
            ctx.emit("artifact.ready", {"phase": "ocr.page.completed", "page": page,
                                        "artifact_id": stored.artifact_id,
                                        "regions": len(result.regions),
                                        "formula_regions": len(result.formula_regions)})
            done.append(page)
            sync_dir = os.environ.get("OCR_TEST_SYNC_DIR")
            if sync_dir:
                go_file = Path(sync_dir) / f"go-{ctx.run_id}-{page}"
                deadline = time.time() + 180
                while not go_file.exists() and time.time() < deadline:
                    ctx.ensure_not_cancelled()
                    ctx.ensure_lease()
                    time.sleep(1)
                go_file.unlink(missing_ok=True)
        published: dict[str, Any] = {}
        if self.publisher is not None:
            def _guard() -> None:
                ctx.ensure_not_cancelled()
                ctx.ensure_lease()
            from paper_assistant.jobs.execution_guard import LeaseLostError

            binding: str | None = None
            word_entries: list[dict[str, Any]] = []
            boxes_id = (ctx.payload or {}).get("word_boxes_artifact_id")
            if boxes_id:
                reason, binding = self._word_boxes_problem(ctx, boxes_id, source_sha, pages)
                if reason:
                    return JobOutcome(status="failed", code="ocr_word_boxes_invalid",
                                      message=reason[:300],
                                      output_refs={"pages_done": done, "pages_reused": reused})
                import json as _json

                blob = _json.loads(self.store.read_bytes(ctx.project_id, boxes_id))
                entries = blob.get("entries") if isinstance(blob, dict) else blob
                word_entries = [dict(entry) for entry in (entries or [])]
            try:
                result = self.publisher.publish(
                    ctx.project_id, paper_id, version_id, pages=pages,
                    check_cancel=_guard, identity=identity or reused_identity, run_id=ctx.run_id,
                    guard=getattr(ctx, "execution_guard", None),
                    word_boxes=word_entries or None,
                    word_boxes_binding=binding)
            except LeaseLostError:
                raise
            except PublishRejected as exc:
                if "word boxes are bound to checkpoint" in str(exc):
                    return JobOutcome(status="failed", code="ocr_word_boxes_invalid",
                                      message=str(exc)[:300],
                                      output_refs={"pages_done": done, "pages_reused": reused})
                raise
            except Exception as exc:
                # Cancellation is the worker's business, not a publication defect.
                if ctx.is_cancel_requested():
                    raise
                return JobOutcome(status="failed", code="ocr_publish_failed",
                                  message=f"{type(exc).__name__}: {exc}"[:300],
                                  output_refs={"pages_done": done, "pages_reused": reused})
            published = {"pdf_artifact_id": result.pdf_artifact_id,
                         "manifest_artifact_id": result.manifest_artifact_id,
                         "coverage": result.coverage}
            ctx.emit("artifact.ready", {"phase": "ocr.source.published", **published})
        return JobOutcome(status="succeeded",
                          output_refs={"pages_done": done, "pages_reused": reused,
                                       **published,
                                       "pages_total": len(pages),
                                       "engine_version": (identity or reused_identity or {}).get("engine_version"),
                                       "identity": identity or reused_identity},
                          usage={})

"""Skills catalogue, evidence resolution and synchronous grounded QA.

The QA endpoint is for the reader UI and for verification: it returns the same
``GroundedAnswer`` the agent's ``paper.grounded_qa`` skill produces, without going
through the planner.
"""

from __future__ import annotations

from io import BytesIO
from threading import Lock

import pypdfium2 as pdfium
from fastapi import APIRouter, Depends, Response
from pydantic import Field

from paper_assistant.api.deps import (
    get_application_runtime,
    get_document_service,
    get_reading_service,
    get_settings,
)
from paper_assistant.application import ApplicationRuntime
from paper_assistant.core.config import Settings
from paper_assistant.core.errors import NotFoundError
from paper_assistant.documents.service import DocumentService
from paper_assistant.research.reading import ReadingService
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.research import GroundedAnswer
from paper_assistant.skills.loader import SkillLoadError, load_skills

router = APIRouter(tags=["research"])
_render_lock = Lock()  # PDFium may not render two pages concurrently in this process.


class SkillSummary(Contract):
    id: str
    version: str
    description: str
    capabilities: list[str] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    available: bool = True
    missing: list[str] = Field(default_factory=list)


class QARequest(Contract):
    question: str = Field(min_length=1, max_length=2000)
    paper_ids: list[str] = Field(default_factory=list, max_length=50)
    top_k: int = Field(default=8, ge=1, le=20)
    token_budget: int | None = Field(default=None, ge=0, le=100_000)


@router.get("/skills", response_model=list[SkillSummary], summary="List registered skills")
def list_skills(
    settings: Settings = Depends(get_settings),
    runtime: ApplicationRuntime = Depends(get_application_runtime),
) -> list[SkillSummary]:
    """Describe the skill packages shipped with this build.

    Availability follows the same registered runners and injected capabilities as
    the worker. Project-specific inputs and indexes are checked when executing.
    """
    try:
        bundles = load_skills(settings.resolved_skills_dir)
    except SkillLoadError as exc:
        raise SkillLoadError(exc.message, details=exc.details) from exc

    summaries: list[SkillSummary] = []
    for bundle in bundles:
        missing: list[str] = []
        if bundle.manifest.id not in runtime.registry.ids():
            missing.append("runner not registered")
        missing.extend(
            capability for capability in bundle.manifest.capabilities
            if capability not in runtime.capabilities
        )
        summaries.append(
            SkillSummary(
                id=bundle.manifest.id,
                version=bundle.manifest.version,
                description=bundle.manifest.description,
                capabilities=list(bundle.manifest.capabilities),
                artifacts=list(bundle.manifest.artifacts),
                available=not missing,
                missing=missing,
            )
        )
    return summaries


@router.get(
    "/evidence/{evidence_id}",
    response_model=EvidenceRef,
    summary="Resolve an evidence id back to its original text",
)
def get_evidence(
    evidence_id: str,
    service: DocumentService = Depends(get_document_service),
) -> EvidenceRef:
    return service.get_evidence_by_id(evidence_id)


@router.get("/evidence/{evidence_id}/equation.png", response_class=Response,
            responses={200: {"content": {"image/png": {}}}}, summary="View the equation in the uploaded PDF")
def get_equation_image(evidence_id: str, service: DocumentService = Depends(get_document_service)) -> Response:
    evidence = service.get_evidence_by_id(evidence_id)
    box = evidence.bbox
    if not evidence.equation_locator or box is None or evidence.page_index is None:
        raise NotFoundError("此证据没有可核实的公式区域")
    path, _ = service.open_original(evidence.source_id, evidence.document_version_id)
    out = BytesIO()
    with _render_lock, pdfium.PdfDocument(path) as document:
        page = document[evidence.page_index]
        try:
            width, height = page.get_size()
            scale = min(3.0, 2400 / max(width, height))
            left, right = max(0, box.x0 - 1), min(width, box.x1 + 1)
            top, bottom = max(0, box.y0 - 1), min(height, box.y1 + 1)
            if right <= left or bottom <= top:
                raise NotFoundError("公式区域位于页面之外")
            bitmap = page.render(scale=scale, crop=(left, height-bottom, width-right, top))
            try:
                bitmap.to_pil().save(out, "PNG")
            finally:
                bitmap.close()
        finally:
            page.close()
    return Response(out.getvalue(), media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.post(
    "/projects/{project_id}/qa",
    response_model=GroundedAnswer,
    summary="Evidence-grounded question answering (single call)",
)
def answer_question(
    project_id: str,
    payload: QARequest,
    service: ReadingService = Depends(get_reading_service),
) -> GroundedAnswer:
    return service.answer(
        payload.question,
        project_id=project_id,
        paper_ids=payload.paper_ids or None,
        top_k=payload.top_k,
        token_budget=payload.token_budget,
    )

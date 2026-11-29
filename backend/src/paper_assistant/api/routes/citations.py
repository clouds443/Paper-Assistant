"""Version-scoped bibliography and citation navigation API."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import Field

from paper_assistant.api.deps import get_citation_service, get_job_service
from paper_assistant.citations.backfill import submit_citation_index as queue_citation_index
from paper_assistant.citations.corrections import CitationCorrections
from paper_assistant.citations.jobs import CITATION_LOCATE_OPERATION
from paper_assistant.citations.selection import select_citation_result
from paper_assistant.citations.service import CitationService
from paper_assistant.jobs.service import JobService
from paper_assistant.schemas.citation_tools import RunCitationSnapshot
from paper_assistant.schemas.citations import (
    CitationGraphResponse,
    CitationJobReceipt,
    CitationLinkView,
    CitationMappingCandidatePage,
    CitationMappingCorrection,
    CitationMatchCorrection,
    CitationMentionDetail,
    CitationPageResponse,
    CitationReferenceResponse,
    CitationReviewPage,
    CitationReviewResolution,
    CitationReviewView,
    CitationTargetLocationView,
    PaperMatchCandidate,
    ReferenceMatchView,
)
from paper_assistant.schemas.common import Contract

router = APIRouter(tags=["citations"])


@router.get("/projects/{project_id}/citation-snapshots/{snapshot_id}/mapping-candidates",response_model=CitationMappingCandidatePage)
def mapping_candidates(project_id: str,snapshot_id: str,limit: int=Query(default=50,ge=1,le=100),
                       cursor: str|None=Query(default=None,max_length=2048),
                       service: CitationService=Depends(get_citation_service)) -> CitationMappingCandidatePage:
    return CitationCorrections(service).mapping_candidates(project_id,snapshot_id,limit=limit,cursor=cursor)


@router.put("/projects/{project_id}/citation-links/{link_id}/mapping",response_model=CitationLinkView)
def correct_mapping(project_id: str,link_id: str,payload: CitationMappingCorrection,
                    service: CitationService = Depends(get_citation_service)) -> CitationLinkView:
    return CitationCorrections(service).correct_mapping(project_id,link_id,payload)


@router.get("/projects/{project_id}/citation-snapshots/{snapshot_id}/reviews", response_model=CitationReviewPage)
def read_reviews(project_id: str, snapshot_id: str, limit: int = Query(default=50,ge=1,le=100),
                 cursor: str | None = Query(default=None,max_length=2048),
                 service: CitationService = Depends(get_citation_service)) -> CitationReviewPage:
    return CitationCorrections(service).pending(project_id,snapshot_id,limit=limit,cursor=cursor)


@router.put("/projects/{project_id}/citation-reviews/{review_id}", response_model=CitationReviewView)
def resolve_review(project_id: str, review_id: str, payload: CitationReviewResolution,
                   service: CitationService = Depends(get_citation_service)) -> CitationReviewView:
    return CitationCorrections(service).resolve(project_id,review_id,payload)


@router.get("/projects/{project_id}/reference-entries/{reference_id}/match", response_model=ReferenceMatchView)
def read_reference_match(project_id: str, reference_id: str,
                         service: CitationService = Depends(get_citation_service)) -> ReferenceMatchView:
    reference,source = service.repository.reference(project_id,reference_id)
    service.checked_snapshot(project_id,source.paper_id,source.document_version_id,source.id)
    return service.match_reference(project_id,reference)


@router.get("/projects/{project_id}/runs/{run_id}/citations", response_model=RunCitationSnapshot)
def read_run_citations(
    project_id: str, run_id: str,
    step_id: str = Query(min_length=1, max_length=64),
    attempt: int = Query(ge=1), result_ref: str = Query(min_length=1, max_length=200),
    service: CitationService = Depends(get_citation_service),
) -> RunCitationSnapshot:
    return select_citation_result(service, project_id, run_id, step_id, attempt, result_ref)


class CitationIndexRequest(Contract):
    version_id: str = Field(min_length=1, max_length=64)
    force: bool = False
    retry_failed: bool = False


class CitationCandidateSearch(Contract):
    query: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=10, ge=1, le=20)


class CitationCandidateResponse(Contract):
    reference_entry_id: str
    items: list[PaperMatchCandidate]


class CitationLocationRequest(Contract):
    target_paper_id: str = Field(min_length=1, max_length=64)
    target_document_version_id: str = Field(min_length=1, max_length=64)


@router.get("/projects/{project_id}/papers/{paper_id}/citations",
            response_model=CitationPageResponse)
def read_citations(
    project_id: str, paper_id: str,
    version_id: str = Query(min_length=1), page_index: int = Query(ge=0),
    snapshot_id: str | None = None, cursor: str | None = Query(default=None, max_length=2048),
    limit: int = Query(default=200, ge=1, le=200),
    service: CitationService = Depends(get_citation_service),
) -> CitationPageResponse:
    return service.get_page(project_id, paper_id, version_id, page_index=page_index,
                            snapshot_id=snapshot_id, cursor=cursor, limit=limit)


@router.get("/projects/{project_id}/papers/{paper_id}/references",
            response_model=CitationReferenceResponse)
def read_references(
    project_id: str, paper_id: str, version_id: str = Query(min_length=1),
    snapshot_id: str | None = None, cursor: str | None = Query(default=None, max_length=2048),
    limit: int = Query(default=200, ge=1, le=200),
    service: CitationService = Depends(get_citation_service),
) -> CitationReferenceResponse:
    return service.get_references(project_id, paper_id, version_id,
                                  snapshot_id=snapshot_id, cursor=cursor, limit=limit)


@router.get("/projects/{project_id}/citation-mentions/{mention_id}",
            response_model=CitationMentionDetail)
def read_detail(
    project_id: str, mention_id: str, snapshot_id: str | None = None,
    service: CitationService = Depends(get_citation_service),
) -> CitationMentionDetail:
    return service.get_detail(project_id, mention_id, snapshot_id=snapshot_id)


@router.post("/projects/{project_id}/papers/{paper_id}/citation-index",
             response_model=CitationJobReceipt, status_code=status.HTTP_202_ACCEPTED)
def submit_citation_index(
    project_id: str, paper_id: str, payload: CitationIndexRequest, response: Response,
    service: CitationService = Depends(get_citation_service),
    jobs: JobService = Depends(get_job_service),
) -> CitationJobReceipt:
    run = queue_citation_index(service, jobs, project_id, paper_id, payload.version_id,
                               force=payload.force, retry_failed=payload.retry_failed)
    location = f"/api/v1/runs/{run.run_id}"
    response.headers["Location"] = location
    return CitationJobReceipt(run_id=run.run_id, location=location)


@router.post("/projects/{project_id}/reference-entries/{reference_id}/match-search",
             response_model=CitationCandidateResponse)
def search_matches(
    project_id: str, reference_id: str, payload: CitationCandidateSearch,
    service: CitationService = Depends(get_citation_service),
) -> CitationCandidateResponse:
    return CitationCandidateResponse(reference_entry_id=reference_id,
        items=service.search(project_id, reference_id, query=payload.query, limit=payload.limit))


@router.put("/projects/{project_id}/reference-entries/{reference_id}/match",
            response_model=ReferenceMatchView)
def correct_match(
    project_id: str, reference_id: str, payload: CitationMatchCorrection,
    service: CitationService = Depends(get_citation_service),
) -> ReferenceMatchView:
    return service.correct_match(project_id, reference_id, payload.target_paper_id,
                                  decision=payload.decision, revision=payload.revision,
                                  reason=payload.reason)


@router.get("/projects/{project_id}/citation-network", response_model=CitationGraphResponse)
def read_network(
    project_id: str, paper_id: str | None = None,
    depth: int = Query(default=1, ge=1, le=2),
    max_nodes: int = Query(default=100, ge=1, le=200),
    max_edges: int = Query(default=300, ge=1, le=500),
    service: CitationService = Depends(get_citation_service),
) -> CitationGraphResponse:
    return service.network(project_id, paper_id=paper_id, depth=depth,
                           max_nodes=max_nodes, max_edges=max_edges)


@router.post("/projects/{project_id}/citation-links/{link_id}/target-location",
             response_model=CitationJobReceipt, status_code=status.HTTP_202_ACCEPTED)
def request_location(
    project_id: str, link_id: str, payload: CitationLocationRequest, response: Response,
    service: CitationService = Depends(get_citation_service),
    jobs: JobService = Depends(get_job_service),
) -> CitationJobReceipt:
    detail, _, target = service.location_source(
        project_id, link_id, payload.target_paper_id, payload.target_document_version_id)
    run = jobs.submit(
        project_id=project_id, operation=CITATION_LOCATE_OPERATION, task_type="citation.locate",
        payload={"link_id": link_id, "source_snapshot_id": detail.source.id,
                 **payload.model_dump(), "target_parsed_artifact_id": target.parsed_artifact_id},
    )
    location = f"/api/v1/runs/{run.run_id}"
    response.headers["Location"] = location
    return CitationJobReceipt(run_id=run.run_id, location=location)


@router.get("/projects/{project_id}/citation-links/{link_id}/target-location",
            response_model=CitationTargetLocationView | None)
def read_location(
    project_id: str, link_id: str, target_paper_id: str, target_document_version_id: str,
    service: CitationService = Depends(get_citation_service),
) -> CitationTargetLocationView | None:
    return service.get_location(project_id, link_id, target_paper_id, target_document_version_id)

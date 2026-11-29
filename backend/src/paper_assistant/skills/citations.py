"""Registry adapter over the same citation service used by the PDF reader."""
from __future__ import annotations

from pathlib import Path

from paper_assistant.agent.input_protocol import snapshot_of
from paper_assistant.citations.access import CitationReadPolicy, validate_read_policy
from paper_assistant.citations.output import bound_result
from paper_assistant.citations.service import CitationService
from paper_assistant.core.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    ValidationFailedError,
)
from paper_assistant.infra.models import Run
from paper_assistant.schemas.citation_tools import (
    CitationChainInput,
    CitationChainResult,
    CitationListRequest,
    CitationLocateRequest,
    CitationResolveRequest,
    CitationSearchRequest,
    CitationTraverseRequest,
    MentionSelector,
)
from paper_assistant.schemas.common import ArtifactKind
from paper_assistant.schemas.evidence import ToolFailure, ToolResult
from paper_assistant.skills.loader import load_skill
from paper_assistant.skills.registry import SkillRegistry
from paper_assistant.skills.runner import SkillContext

SKILL_ID = "paper.citation_chain"


def register_citation_skills(registry: SkillRegistry, skills_dir: Path,
                             service: CitationService) -> None:
    bundle = load_skill(skills_dir/"paper-citation-chain")

    def execute_citation(ctx: SkillContext, payload: CitationChainInput) -> ToolResult[CitationChainResult]:
        ctx.ensure_not_cancelled()
        with service.database.session() as session:
            run = session.get(Run, ctx.run_id)
            if run is None or run.project_id != ctx.project_id:
                raise NotFoundError("citation tool run is unavailable")
            accepted = snapshot_of(run)
        allowed = set(accepted.get("paper_ids") or [])
        grants = None
        revoked_grants = False
        policy_truncated = False
        if accepted.get("_citation_policy") is not None:
            policy = CitationReadPolicy.model_validate(accepted["_citation_policy"])
            policy_truncated = policy.truncated
            grants = validate_read_policy(service, policy, ctx.project_id, allowed)
            revoked_grants = len(grants) != len(policy.grants)
            allowed = set(grants)
        if not allowed or payload.paper_id not in allowed:
            raise ValidationFailedError("citation source is outside selected resources")
        if grants is not None:
            grant = grants[payload.paper_id]
            if (grant.document_version_id != payload.document_version_id
                    or grant.snapshot_id != payload.snapshot_id):
                raise ValidationFailedError("citation source differs from the accepted read grant")
        source = service.checked_snapshot(ctx.project_id, payload.paper_id,
                                           payload.document_version_id, payload.snapshot_id)
        if source is None:
            raise ConflictError("citation snapshot is not ready")
        result = CitationChainResult(operation=payload.request.operation, source=source,
            limitations=["CITES records a bibliographic relationship, not semantic support, use or extension. "
                         "Recommended passages require independent reading and assessment."])
        request = payload.request
        warnings: list[str] = []
        if policy_truncated:
            result.truncated = True
            warnings.append("Citation authorization discovery reached its bounded scan or paper budget.")
        if revoked_grants:
            warnings.append("A linked paper changed or disappeared; its read grant was revoked.")
        evidence_ids: list[str] = []
        if isinstance(request, CitationListRequest):
            if request.page_index is None:
                items, cursor = service._page_slice(
                    service.repository.mentions(source.id), source.id, scope="tool:list",
                    limit=request.limit, cursor=request.cursor)
                result.mentions = items
                result.next_cursor = cursor
            else:
                page = service.get_page(ctx.project_id, payload.paper_id,
                    payload.document_version_id, page_index=request.page_index,
                    snapshot_id=source.id, limit=request.limit, cursor=request.cursor)
                result.mentions = page.mentions
                result.next_cursor = page.next_cursor
            result.truncated = result.truncated or result.next_cursor is not None
        elif isinstance(request, CitationResolveRequest):
            if isinstance(request.selector, MentionSelector):
                mention_id = request.selector.mention_id
            else:
                selectors = [(s.block_id, s.start_char, s.end_char) for s in request.selector.spans]
                matches = [m for m in service.repository.mentions(source.id)
                           if [(s.block_id, s.start_char, s.end_char) for s in m.source_spans] == selectors]
                if len(matches) != 1:
                    raise ValidationFailedError("citation selector is not unique")
                mention_id = matches[0].id
            detail = service.get_detail(ctx.project_id, mention_id, snapshot_id=source.id,
                                        include_paragraph=request.include_paragraph)
            result.detail = detail
            if len(detail.links) == 1 and detail.links[0].link.mapping_status == "resolved":
                result.selected_link_id = detail.links[0].link.id
                match = detail.links[0].match
                if match and match.match_status == "matched":
                    result.selected_target_paper_id = match.target_paper_id
                    if match.target_paper_id:
                        target = service.documents.get_paper(match.target_paper_id)
                        if target.project_id != ctx.project_id:
                            raise ValidationFailedError("citation target belongs to another project")
                        granted = grants.get(match.target_paper_id) if grants is not None else None
                        version = next((v for v in target.versions
                            if v.status not in {"deleted", "failed"}
                            and (granted is None or v.document_version_id == granted.document_version_id)), None)
                        if version is not None:
                            result.selected_target_document_version_id = version.document_version_id
                        else:
                            warnings.append("Matched paper has no available document version.")
            if any(item.link.mapping_status != "resolved" or
                   (item.match is not None and item.match.match_status == "ambiguous")
                   for item in detail.links):
                result.business_status = "ambiguous"
                warnings.append("Some bibliography mappings or paper identities need review.")
            for part in detail.mention.context_spans:
                evidence = service.documents.get_evidence_span(
                    payload.paper_id, version_id=payload.document_version_id,
                    block_id=part.block_id, start_char=part.start_char, end_char=part.end_char)
                evidence_ids.append(evidence.evidence_id)
        elif isinstance(request, CitationSearchRequest):
            _, owner = service.repository.reference(ctx.project_id, request.reference_entry_id)
            if owner.id != source.id:
                raise NotFoundError("reference is outside the pinned source snapshot")
            result.candidates = service.search(ctx.project_id, request.reference_entry_id,
                                               query=request.query, limit=request.limit)
            if not result.candidates:
                result.business_status = "not_found"
        elif isinstance(request, CitationLocateRequest):
            with service.database.session() as session:
                from paper_assistant.infra.citation_models import CitationLink
                row = session.get(CitationLink, request.link_id)
                if row is None:
                    raise NotFoundError("citation link is unavailable")
                mention_id = row.mention_id
            service.get_detail(ctx.project_id, mention_id, snapshot_id=source.id)
            # A missing scope is meaningful only for a real, related target
            # version. This check reads target metadata, never target text.
            service.location_identity(ctx.project_id, request.link_id,
                request.target_paper_id, request.target_document_version_id)
            if request.target_paper_id not in allowed:
                result.business_status = "requires_scope_extension"
                warnings.append("Target full text is outside the selected papers.")
            else:
                if (grants is not None and
                        grants[request.target_paper_id].document_version_id
                        != request.target_document_version_id):
                    raise ValidationFailedError("citation target version is outside its read grant")
                location = service.compute_location(ctx.project_id, request.link_id,
                    request.target_paper_id, request.target_document_version_id)
                if (len(location.candidate_locations) > request.max_candidates
                        or len(location.evidence_refs) > request.max_candidates):
                    location = location.model_copy(update={
                        "candidate_locations": location.candidate_locations[:request.max_candidates],
                        "evidence_refs": location.evidence_refs[:request.max_candidates],
                    })
                    result.truncated = True
                    result.limitations.append("Target recommendations were limited by max_candidates.")
                result.locations = [location]
                evidence_ids.extend(e.evidence_id for e in location.evidence_refs)
                if location.location_kind == "full_document":
                    warnings.append("No reliable passage: open the specified full document.")
        elif isinstance(request, CitationTraverseRequest):
            pinned = {payload.paper_id: source}
            if grants is not None:
                for paper, grant in grants.items():
                    if grant.snapshot_id:
                        snapshot = service.checked_snapshot(ctx.project_id, paper,
                            grant.document_version_id, grant.snapshot_id)
                        if snapshot is not None:
                            pinned[paper] = snapshot
            result.network = service.network(ctx.project_id, paper_id=payload.paper_id,
                depth=request.depth, max_nodes=request.max_papers, max_edges=request.max_edges,
                allowed_source_paper_ids=set(pinned),
                pinned_snapshots=pinned)
            result.truncated = result.truncated or result.network.truncated
        # Keep exact spans while bounding prompt-visible data. The result retains
        # explicit truncation rather than pretending the shortened list is complete.
        result = bound_result(result)
        if isinstance(request, CitationListRequest) and result.mentions:
            # Recompute the cursor using the RETURNED prefix, not the original
            # request limit. Otherwise trimming silently skips unseen mentions.
            scope = "tool:list" if request.page_index is None else f"page:{request.page_index}"
            _, result.next_cursor = service._page_slice(
                service.repository.mentions(source.id, request.page_index), source.id,
                scope=scope, limit=len(result.mentions), cursor=request.cursor)
            result.truncated = result.truncated or result.next_cursor is not None
        if result.truncated:
            warnings.append("Results were bounded by pagination, traversal, authorization or output limits.")
        ctx.ensure_not_cancelled()
        artifact = service.store.put_bytes(ctx.project_id, ArtifactKind.CITATION_CHAIN_JSON,
            result.model_dump_json().encode("utf-8"), run_id=ctx.run_id,
            metadata={"snapshot_id": source.id, "skill_version": bundle.manifest.version,
                      "schema_version": result.schema_version,
                      "source": source.model_dump(mode="json"),
                      "read_policy": accepted.get("_citation_policy")})
        return ToolResult[CitationChainResult](
            status="partial" if warnings else "ok", data=result,
            evidence_ids=list(dict.fromkeys(evidence_ids)), artifact_ids=[artifact.artifact_id],
            warnings=warnings)

    def citation_chain_runner(ctx: SkillContext, payload: CitationChainInput) -> ToolResult[CitationChainResult]:
        try:
            return execute_citation(ctx, payload)
        except AppError as exc:
            # Preserve the domain failure in the formal ToolResult/RunStep;
            # cancellation and lease exceptions are separate control flow.
            return ToolResult[CitationChainResult](status="error", error=ToolFailure(
                code=exc.code.value, message=exc.message, retryable=exc.retryable))

    registry.register(bundle.manifest, input_model=CitationChainInput,
                      output_model=CitationChainResult, runner=citation_chain_runner,
                      prompt=bundle.prompt)

"""Server-owned, version-pinned citation read grants; never model-authored scope."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from paper_assistant.citations.service import CitationService
from paper_assistant.core.errors import ConflictError, NotFoundError, ValidationFailedError
from paper_assistant.infra.models import Artifact
from paper_assistant.schemas.citation_tools import CitationLocateRequest, CitationNavigationRecipe
from paper_assistant.schemas.common import Contract


class CitationReadGrant(Contract):
    paper_id: str
    document_version_id: str
    snapshot_id: str | None
    parsed_artifact_id: str | None
    parsed_artifact_sha256: str | None
    depth: int = Field(ge=0, le=2)
    parent_paper_id: str | None = None
    via_link_id: str | None = None


class CitationReadPolicy(Contract):
    version: Literal["1"] = "1"
    project_id: str
    mode: Literal["selected_only", "project_citations"]
    root_paper_ids: list[str] = Field(min_length=1, max_length=100)
    grants: list[CitationReadGrant] = Field(max_length=20)
    truncated: bool = False


def _pin(service: CitationService, project_id: str, paper_id: str, *,
         version_id: str | None = None, snapshot_id: str | None = None,
         depth: int = 0, parent: str | None = None,
         link_id: str | None = None) -> CitationReadGrant:
    paper = service.documents.get_paper(paper_id)
    if paper.project_id != project_id:
        raise NotFoundError("citation grant is outside this project")
    if version_id is None:
        version = next((v for v in paper.versions if v.status not in {"failed", "deleted"}), None)
        if version is None:
            raise NotFoundError("citation target has no readable version")
        version_id = version.document_version_id
    _, row = service.source(project_id, paper_id, version_id)
    source = service.checked_snapshot(project_id, paper_id, version_id, snapshot_id)
    artifact_hash = None
    if row.parsed_artifact_id:
        with service.database.session() as session:
            artifact = session.get(Artifact, row.parsed_artifact_id)
            if artifact is None or artifact.project_id != project_id:
                raise ConflictError("citation grant artifact ownership is invalid")
            artifact_hash = artifact.sha256
    return CitationReadGrant(
        paper_id=paper_id, document_version_id=version_id,
        snapshot_id=source.id if source else None,
        parsed_artifact_id=row.parsed_artifact_id, parsed_artifact_sha256=artifact_hash,
        depth=depth, parent_paper_id=parent, via_link_id=link_id,
    )


def build_read_policy(service: CitationService, project_id: str, roots: list[str],
                      recipe: CitationNavigationRecipe) -> CitationReadPolicy:
    if not roots or recipe.paper_id not in roots or len(set(roots)) != len(roots):
        raise ValidationFailedError("citation navigation requires unique explicit roots")
    if len(roots) > 20:
        raise ValidationFailedError("citation navigation permits at most twenty read papers")
    grants = [_pin(service, project_id, recipe.paper_id,
                   version_id=recipe.document_version_id, snapshot_id=recipe.snapshot_id)]
    for root in roots:
        if root == recipe.paper_id:
            continue
        requested = recipe.request
        chosen = (requested.target_document_version_id
                  if isinstance(requested, CitationLocateRequest)
                  and requested.target_paper_id == root else None)
        grants.append(_pin(service, project_id, root, version_id=chosen))
    policy = CitationReadPolicy(project_id=project_id, mode=recipe.follow_mode,
                                 root_paper_ids=roots, grants=grants)
    if recipe.follow_mode == "selected_only":
        return policy
    seen = {grant.paper_id for grant in grants}
    requested = recipe.request
    details_read = 0
    for grant in grants:
        if grant.depth >= 2 or grant.snapshot_id is None:
            continue
        service.checked_snapshot(project_id, grant.paper_id,
                                  grant.document_version_id, grant.snapshot_id)
        for mention in service.repository.mentions(grant.snapshot_id):
            # Bound repeated/cyclic mentions as well as the number of grants.
            if details_read >= 100:
                return policy.model_copy(update={"grants": grants, "truncated": True})
            details_read += 1
            detail = service.get_detail(project_id, mention.id, snapshot_id=grant.snapshot_id)
            for item in detail.links:
                if (item.link.mapping_status != "resolved" or item.match is None
                        or item.match.match_status != "matched"
                        or item.match.target_paper_id is None):
                    continue
                target = item.match.target_paper_id
                chosen = None
                if (isinstance(requested, CitationLocateRequest)
                        and requested.target_paper_id == target):
                    # The requested version is authoritative only for the exact
                    # confirmed edge in the pinned recipe source snapshot.
                    if (grant.paper_id != recipe.paper_id
                            or item.link.id != requested.link_id):
                        continue
                    chosen = requested.target_document_version_id
                if target in seen:
                    continue
                if len(grants) >= 20:
                    return policy.model_copy(update={"grants": grants, "truncated": True})
                child = _pin(service, project_id, target, version_id=chosen, depth=grant.depth+1,
                             parent=grant.paper_id, link_id=item.link.id)
                grants.append(child)
                seen.add(target)
    # Pydantic validates list length on assignment; no caller receives the mutable
    # construction list or an authority inferred from arbitrary model selectors.
    return policy.model_copy(update={"grants": grants})


def existing_research_grants(
    service: CitationService, project_id: str, papers: list[dict[str, str]],
) -> CitationReadPolicy | None:
    """Expose only already indexed, verified versions to the question planner."""
    roots = [p["paper_id"] for p in papers]
    if len(roots) > 100 or len(set(roots)) != len(roots):
        return None
    grants = []
    truncated = False
    for paper in papers:
        pid, version = paper["paper_id"], paper["document_version_id"]
        snapshot = service.repository.snapshot(project_id, pid, version, None)
        if snapshot is None:
            continue
        try:
            grant = _pin(service, project_id, pid, version_id=version, snapshot_id=snapshot.id)
        except (ConflictError, NotFoundError):
            # A stale optional index must not prevent ordinary paper reading.
            continue
        if len(grants) == 20:
            truncated = True
            break
        grants.append(grant)
    if not grants:
        return None
    return CitationReadPolicy(
        project_id=project_id, mode="selected_only", root_paper_ids=roots,
        grants=grants, truncated=truncated,
    )


def validate_read_policy(service: CitationService, policy: CitationReadPolicy,
                         project_id: str, roots: set[str]) -> dict[str, CitationReadGrant]:
    if policy.project_id != project_id or set(policy.root_paper_ids) != roots:
        raise ValidationFailedError("citation policy does not match accepted run scope")
    verified: dict[str, CitationReadGrant] = {}
    seen: set[str] = set()
    revoked: set[str] = set()
    for grant in sorted(policy.grants, key=lambda item: item.depth):
        if grant.paper_id in seen:
            raise ValidationFailedError("duplicate citation grant")
        seen.add(grant.paper_id)
        if grant.parent_paper_id in revoked:
            revoked.add(grant.paper_id)
            continue
        try:
            _, version = service.source(project_id, grant.paper_id, grant.document_version_id)
            if version.parsed_artifact_id != grant.parsed_artifact_id:
                raise ConflictError("citation grant parsed version changed")
            if grant.parsed_artifact_id:
                with service.database.session() as session:
                    artifact = session.get(Artifact, grant.parsed_artifact_id)
                    if artifact is None or artifact.sha256 != grant.parsed_artifact_sha256:
                        raise ConflictError("citation grant artifact changed")
            if grant.snapshot_id:
                service.checked_snapshot(project_id, grant.paper_id,
                                          grant.document_version_id, grant.snapshot_id)
            if grant.paper_id in roots:
                if grant.depth != 0 or grant.parent_paper_id or grant.via_link_id:
                    raise ValidationFailedError("root citation grant is invalid")
            else:
                parent = verified.get(grant.parent_paper_id or "")
                if (policy.mode != "project_citations" or parent is None
                        or parent.snapshot_id is None or grant.depth != parent.depth+1
                        or not grant.via_link_id):
                    raise ValidationFailedError("citation grant lacks an authorized parent")
                from paper_assistant.infra.citation_models import CitationLink
                with service.database.session() as session:
                    link = session.get(CitationLink, grant.via_link_id)
                    if link is None:
                        raise ConflictError("citation grant link disappeared")
                    mention_id = link.mention_id
                detail = service.get_detail(project_id, mention_id, snapshot_id=parent.snapshot_id)
                linked = next((item for item in detail.links if item.link.id == grant.via_link_id), None)
                if (linked is None or linked.link.mapping_status != "resolved"
                        or linked.match is None or linked.match.match_status != "matched"
                        or linked.match.target_paper_id != grant.paper_id):
                    raise ConflictError("citation grant no longer has a confirmed reference edge")
        except (NotFoundError, ConflictError):
            if grant.paper_id in roots:
                raise
            revoked.add(grant.paper_id)
            continue
        verified[grant.paper_id] = grant
    return verified

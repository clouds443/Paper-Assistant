"""Public lookup receipts. Source text and browser-supplied search queries are excluded."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.runs import RunStatus

TASK = "paper.resources.lookup"
SKILL = "paper.external_resources"
STEP = "lookup_resources"


class ResourceIdentity(Contract):
    paper_id: str = Field(min_length=1, max_length=64)
    document_version_id: str = Field(min_length=1, max_length=64)


class ResourcePreview(ResourceIdentity):
    title: str
    authors: list[str]
    year: int | None
    doi: str | None
    arxiv_id: str | None
    source_urls: list[str]
    requires_confirmation: bool
    preview_token: str


class ResourceSubmit(Contract):
    document_version_id: str = Field(min_length=1, max_length=64)
    preview_token: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm_public_metadata: bool = Field(default=False, strict=True)
    public_url: str | None = Field(default=None, max_length=2048)


class ResourceResult(Contract):
    status: Literal["completed", "partial", "cancelled"]
    verdict: Literal["official", "likely", "third_party", "uncertain", "not_found"]
    availability: dict[str, Any]
    candidates: list[dict[str, Any]]
    calls: list[dict[str, Any]]
    warnings: list[str]
    checked_at: str


class ResourceSnapshot(ResourceIdentity):
    run_id: str
    status: RunStatus
    cancel_requested: bool
    progress: list[dict[str, Any]]
    result: ResourceResult | None

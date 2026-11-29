"""Freeze the native source spans shown to a reader when answer generation fails."""

from __future__ import annotations

from typing import Any

from paper_assistant.documents.service import DocumentService
from paper_assistant.research.context import reopen_source_spans, replay_digest

ANSWER_FORMAT_INVALID = "ANSWER_FORMAT_INVALID"


class ReaderAnswerFormatError(Exception):
    """Contains server-generated locators and metadata only; never a partial model draft."""

    def __init__(
        self, *, evidence_ids: list[str], question: str, gaps: list[str],
        diagnostics: list[dict[str, Any]], snapshot_id: str | None = None,
    ):
        super().__init__("答案格式校验失败")
        self.evidence_ids = evidence_ids
        self.question = question
        self.gaps = gaps
        self.diagnostics = diagnostics
        self.snapshot_id = snapshot_id

    def receipt(self, accepted: dict[str, Any], documents: DocumentService | None) -> dict[str, Any]:
        allowed = {p["document_version_id"]: p["paper_id"] for p in accepted.get("papers", [])}
        refs = reopen_source_spans(self.evidence_ids, allowed, documents)
        return {
            "kind": "reader_answer_format_failure",
            "diagnostics": self.diagnostics,
            "quotes": [
                {"evidence_id": ref.evidence_id, "quote": ref.quote,
                 "page": ref.page_index + 1, "document_version_id": ref.document_version_id}
                for ref in refs[:3] if ref.page_index is not None
            ],
            "replay": {
                "question": self.question, "gaps": self.gaps, "snapshot_id": self.snapshot_id,
                "evidence_ids": [ref.evidence_id for ref in refs],
                "hashes": {ref.evidence_id: replay_digest(ref) for ref in refs},
            },
        }

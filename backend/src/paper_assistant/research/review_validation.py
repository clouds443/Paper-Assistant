"""Revalidate saved reviews when presenting them, without rewriting history."""

from paper_assistant.documents.service import DocumentService
from paper_assistant.research.citations import CitationService, filter_supported_claims
from paper_assistant.research.comparison import regroup_matrix
from paper_assistant.research.presentation import claim_paragraphs, render_claims
from paper_assistant.schemas.evidence import Claim
from paper_assistant.schemas.review import ReviewDocument


def validate_saved_review(
    review: ReviewDocument, documents: DocumentService, source_by_version: dict[str, str],
) -> ReviewDocument:
    validator = CitationService(documents)
    sections = []
    invalid_evidence: set[str] = set()
    for index, section in enumerate(review.sections, start=1):
        check = validator.validate(section.claims, review.evidence,
                                   corpus_version_ids=set(source_by_version),
                                   source_by_version=source_by_version)
        claims = filter_supported_claims(check, section.claims)
        invalid_evidence.update(check.report.invalid_evidence_ids)
        # Old unbound prose/blueprints are draft material, never trusted display text.
        sections.append(section.model_copy(update={
            "title": f"主题 {index}",
            "text": render_claims(claims, limit=6000), "blueprint": [], "claims": claims,
            "paragraphs": claim_paragraphs(claims),
            "warnings": list(dict.fromkeys([*section.warnings, *check.report.findings])),
        }))
    matrix = []
    for row in review.matrix:
        cells = {}
        field_evidence_ids = {}
        for key, value in row.cells.items():
            ids = row.field_evidence_ids.get(key, [])
            claim = Claim(id="cell", text=value or "-", kind="reported_fact", evidence_ids=ids,
                          support_status="supported" if ids else "unsupported")
            checked = validator.validate([claim], [e for e in review.evidence if e.source_id == row.paper_id],
                                         corpus_version_ids=set(source_by_version), source_by_version=source_by_version)
            if checked.valid_claim_ids:
                cells[key] = value
                field_evidence_ids[key] = ids
            else:
                cells[key] = "-"
        matrix.append(row.model_copy(update={
            "cells": cells, "field_evidence_ids": field_evidence_ids,
        }))
    return review.model_copy(update={
        "sections": sections,
        "themes": [section.title for section in sections],
        "matrix": regroup_matrix(matrix),
        "evidence": [item for item in review.evidence if item.evidence_id not in invalid_evidence],
        "evidence_map": {claim.id: claim.evidence_ids for section in sections for claim in section.claims},
    })

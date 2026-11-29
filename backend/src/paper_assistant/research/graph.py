"""Knowledge graph building with evidence-constrained edge types.

Hard rules (design section 11.4):

* ``CITES`` comes from a reference relationship, never from semantic similarity;
* ``EXTENDS`` and every other relation needs a full-text quotation;
* nodes are de-duplicated by canonical key, and merging keeps the original label.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from paper_assistant.core.errors import AppError, ErrorCode
from paper_assistant.core.ids import new_id
from paper_assistant.core.logging import get_logger
from paper_assistant.documents.service import DocumentService
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.schemas.graph import (
    EdgeType,
    GraphEdge,
    GraphExtractionDraft,
    GraphNode,
    KnowledgeGraph,
    NodeType,
    SourceLevel,
)

logger = get_logger(__name__)

MAX_NODES = 200
SIMILARITY_LEVELS = {"similarity", "embedding", "sematic", "semantic"}
RELATIONS_REQUIRING_QUOTE: set[str] = {
    "PROPOSES",
    "EXTENDS",
    "USES",
    "EVALUATES_ON",
    "REPORTS_METRIC",
    "ADDRESSES",
}
CANONICAL_STRIP = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")


class DomainValidationError(AppError):
    code = ErrorCode.REQUEST_INVALID
    status_code = 400


def canonical_key(label: str) -> str:
    return CANONICAL_STRIP.sub("-", label.strip().lower()).strip("-")[:200] or "unnamed"


def validate_edge(
    edge_type: str,
    evidence_ids: list[str],
    source_level: str = "full_text",
) -> None:
    """Reject relations that the evidence cannot support.

    ``validate_edge("CITES", [], "similarity")`` must raise: similar text is not a
    citation, and no evidence means no edge.
    """
    if not evidence_ids:
        raise DomainValidationError(
            f"edge {edge_type} requires at least one evidence id",
            details={"edge_type": edge_type},
        )
    if source_level in SIMILARITY_LEVELS:
        raise DomainValidationError(
            f"edge {edge_type} cannot be derived from {source_level}",
            details={"edge_type": edge_type, "source_level": source_level},
        )
    if edge_type == "CITES" and source_level not in {"full_text", "metadata"}:
        raise DomainValidationError(
            "CITES requires a reference relationship (full text or metadata), not a quotation guess",
            details={"source_level": source_level},
        )
    if edge_type in RELATIONS_REQUIRING_QUOTE and source_level != "full_text":
        raise DomainValidationError(
            f"edge {edge_type} requires full-text evidence",
            details={"edge_type": edge_type, "source_level": source_level},
        )
    if edge_type not in {
        "PROPOSES",
        "USES",
        "EVALUATES_ON",
        "REPORTS_METRIC",
        "ADDRESSES",
        "CITES",
        "EXTENDS",
    }:
        raise DomainValidationError(
            f"unknown edge type {edge_type!r}", details={"edge_type": edge_type}
        )


@dataclass
class _NodeIndex:
    by_key: dict[tuple[str, str], GraphNode] = field(default_factory=dict)

    def add(
        self, node_type: NodeType, label: str, evidence_ids: list[str], paper_id: str | None = None
    ) -> GraphNode:
        key = (node_type, canonical_key(label))
        existing = self.by_key.get(key)
        if existing is not None:
            for evidence_id in evidence_ids:
                if evidence_id not in existing.evidence_ids:
                    existing.evidence_ids.append(evidence_id)
            return existing
        node = GraphNode(
            node_id=new_id(),
            type=node_type,
            label=label.strip(),
            canonical_key=key[1],
            evidence_ids=list(dict.fromkeys(evidence_ids)),
            paper_id=paper_id,
        )
        self.by_key[key] = node
        return node

    def get(self, node_type: NodeType, label: str) -> GraphNode | None:
        return self.by_key.get((node_type, canonical_key(label)))


class KnowledgeGraphService:
    def __init__(
        self,
        *,
        documents: DocumentService | None = None,
        retrieval: RetrievalService | None = None,
        strict: bool = False,
    ) -> None:
        self.documents = documents
        self.retrieval = retrieval
        self.strict = strict

    def build(
        self,
        project_id: str,
        extractions: list[tuple[str, GraphExtractionDraft]],
    ) -> KnowledgeGraph:
        """Turn per-paper extractions into one graph, rejecting unsupported edges."""
        index = _NodeIndex()
        edges: list[GraphEdge] = []
        warnings: list[str] = []
        truncated = False

        for paper_id, extraction in extractions:
            if self.strict:
                from paper_assistant.research.graph_extraction import validate_extraction

                extraction = validate_extraction(
                    extraction,
                    paper_id=paper_id,
                    project_id=project_id,
                    documents=self.documents,
                    retrieval=self.retrieval,
                )
            warnings.extend(extraction.warnings)
            paper_node = index.add("Paper", paper_id, [], paper_id=paper_id)

            for entity in extraction.entities:
                if len(index.by_key) >= MAX_NODES:
                    truncated = True
                    warnings.append(f"graph limited to {MAX_NODES} nodes")
                    break
                index.add(entity.type, entity.name, [], paper_id=paper_id)

            for relation in extraction.relations:
                try:
                    validate_edge(relation.type, relation.evidence_ids, relation.source_level)
                except DomainValidationError as exc:
                    warnings.append(
                        f"{relation.type} {relation.source}->{relation.target}: {exc.message}"
                    )
                    continue

                source = _resolve(index, relation.source, paper_node)
                target = _resolve(index, relation.target, paper_node)
                if source is None or target is None:
                    warnings.append(
                        f"{relation.type}: could not resolve an endpoint for "
                        f"{relation.source!r} -> {relation.target!r}"
                    )
                    continue
                if source.node_id == target.node_id:
                    warnings.append(f"{relation.type}: skipped a self relation on {source.label!r}")
                    continue

                for evidence_id in relation.evidence_ids:
                    if evidence_id not in source.evidence_ids:
                        source.evidence_ids.append(evidence_id)
                    if evidence_id not in target.evidence_ids:
                        target.evidence_ids.append(evidence_id)

                edges.append(
                    GraphEdge(
                        edge_id=new_id(),
                        source_id=source.node_id,
                        target_id=target.node_id,
                        type=relation.type,
                        evidence_ids=list(dict.fromkeys(relation.evidence_ids)),
                        source_level=relation.source_level,
                    )
                )

        if not edges:
            warnings.append("no usable relations survived evidence validation")
        graph = KnowledgeGraph(
            project_id=project_id,
            nodes=[node for node in index.by_key.values() if not self.strict or node.evidence_ids],
            edges=edges,
            warnings=warnings[:50],
            truncated=truncated,
        )
        logger.info(
            "graph_built",
            extra={"event_type": "graph.built", "tokens_in": len(graph.nodes)},
        )
        return graph


def _resolve(index: _NodeIndex, label: str, paper_node: GraphNode | None) -> GraphNode | None:
    for node_type in ("Method", "Dataset", "Metric", "Task", "Paper"):
        node = index.get(node_type, label)  # type: ignore[arg-type]
        if node is not None:
            return node
    if paper_node is not None and label in {paper_node.paper_id, paper_node.label}:
        return paper_node
    return None


def edge_types() -> list[EdgeType]:  # type: ignore[valid-type]
    return [
        "PROPOSES",
        "USES",
        "EVALUATES_ON",
        "REPORTS_METRIC",
        "ADDRESSES",
        "CITES",
        "EXTENDS",
    ]


def allowed_source_level(edge_type: str) -> set[SourceLevel]:  # type: ignore[valid-type]
    if edge_type == "CITES":
        return {"full_text", "metadata"}  # type: ignore[return-value]
    return {"full_text"}  # type: ignore[return-value]

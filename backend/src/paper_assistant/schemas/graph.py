"""Knowledge-graph contracts.

Every node and edge carries evidence ids; an edge without evidence is not a fact
(design section 11.4).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import EvidenceRef

NodeType = Literal["Paper", "Method", "Dataset", "Metric", "Task"]
EdgeType = Literal[
    "PROPOSES",
    "USES",
    "EVALUATES_ON",
    "REPORTS_METRIC",
    "ADDRESSES",
    "CITES",
    "EXTENDS",
]
SourceLevel = Literal["full_text", "abstract", "metadata", "user_data"]
NodeStatus = Literal["proposed", "confirmed", "merged"]


class GraphNode(Contract):
    node_id: str = Field(min_length=1, max_length=64)
    type: NodeType
    label: str = Field(min_length=1, max_length=200)
    canonical_key: str = Field(min_length=1, max_length=200)
    evidence_ids: list[str] = Field(default_factory=list)
    paper_id: str | None = Field(default=None, max_length=64)
    status: NodeStatus = "proposed"

    @model_validator(mode="after")
    def _check_locator(self) -> GraphNode:
        if self.type == "Paper" and not self.paper_id:
            raise ValueError("Paper nodes require paper_id")
        return self


class GraphEdge(Contract):
    edge_id: str = Field(min_length=1, max_length=64)
    source_id: str = Field(min_length=1, max_length=64)
    target_id: str = Field(min_length=1, max_length=64)
    type: EdgeType
    evidence_ids: list[str] = Field(min_length=1)
    source_level: SourceLevel = "full_text"
    status: NodeStatus = "proposed"

    @model_validator(mode="after")
    def _no_self_edge(self) -> GraphEdge:
        if self.source_id == self.target_id:
            raise ValueError("an edge may not connect a node to itself")
        return self


class KnowledgeGraph(Contract):
    project_id: str
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    truncated: bool = False

    @model_validator(mode="after")
    def _edges_reference_nodes(self) -> KnowledgeGraph:
        ids = {node.node_id for node in self.nodes}
        broken = [
            edge.edge_id
            for edge in self.edges
            if edge.source_id not in ids or edge.target_id not in ids
        ]
        if broken:
            raise ValueError(f"edges reference unknown nodes: {broken[:5]}")
        return self


class RunGraphSnapshot(Contract):
    project_id: str
    run_id: str
    step_id: str
    attempt: int = Field(ge=1)
    result_ref: str
    artifact_id: str | None = None
    graph: KnowledgeGraph


class EntityDraft(Contract):
    name: str = Field(min_length=1, max_length=200)
    type: NodeType


class RelationDraft(Contract):
    type: EdgeType
    source: str = Field(min_length=1, max_length=200)
    target: str = Field(min_length=1, max_length=200)
    evidence_ids: list[str] = Field(default_factory=list)
    source_level: SourceLevel = "full_text"


class GraphExtractionDraft(Contract):
    """What a model may propose for one paper; validated before it becomes a graph."""

    evidence: list[EvidenceRef] = Field(default_factory=list, max_length=100)
    warnings: list[str] = Field(default_factory=list)
    entities: list[EntityDraft] = Field(default_factory=list, max_length=1000)
    relations: list[RelationDraft] = Field(default_factory=list, max_length=100)

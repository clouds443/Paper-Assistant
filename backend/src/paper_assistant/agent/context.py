"""Dependencies and shared helpers for graph nodes."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from paper_assistant.agent.input_protocol import InputProtocol
from paper_assistant.agent.planner import Planner
from paper_assistant.agent.policy import AgentBudget, AgentScope, TaskPlan
from paper_assistant.agent.state import AgentState
from paper_assistant.infra.request_ledger import BudgetLedger
from paper_assistant.jobs.execution_guard import check_execution
from paper_assistant.providers.protocols import LLMProvider
from paper_assistant.retrieval.service import RetrievalService
from paper_assistant.skills.registry import SkillRegistry


@dataclass
class AgentDependencies:
    registry: SkillRegistry
    planner: Planner
    scope: AgentScope
    budget: AgentBudget
    capabilities: set[str]
    llm: LLMProvider | None = None
    retrieval: RetrievalService | None = None
    documents: Any = None
    events: Any = None
    invocations: Any = None
    steps: Any = None
    store: Any = None
    request_ledger: BudgetLedger | None = None
    request_history_available: bool = True
    inputs: InputProtocol | None = None
    research_context: dict[str, Any] | None = None
    full_document_read: bool = False
    reading_version: str | None = None

    def create_plan(self, state: AgentState) -> TaskPlan:
        if state.get("task_type") == "research.question":
            # A resumed checkpoint may retain a historical client excerpt.
            # Send the frozen/reopened original references through every planner.
            state = {**state, "options": {"research_context": self.research_context or {}}}
        plan = self.planner.create_plan(state, self.registry)
        if self.reading_version is not None:
            for step in plan.steps:
                step.input = {**step.input, "document_version_id": self.reading_version}
        return plan

    def emit(self, run_id: str, event_type: str, payload: dict[str, Any]) -> None:
        check_execution()
        append = getattr(self.events, "append", None)
        if append is not None:
            append(run_id, event_type, payload)


def args_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

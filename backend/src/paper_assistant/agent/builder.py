"""Graph assembly: deterministic edges, bounded loops, one execution point.

The graph is serial on purpose (design section 9.1): parallel fan-out would need
per-field reducers, and the first version must be debuggable.
"""

from __future__ import annotations

from functools import partial
from typing import Any

from langgraph.graph import END, START, StateGraph

from paper_assistant.agent.context import AgentDependencies
from paper_assistant.agent.nodes.classify import classify
from paper_assistant.agent.nodes.execute import execute, has_more_steps
from paper_assistant.agent.nodes.finalize import finalize
from paper_assistant.agent.nodes.plan import plan as plan_node
from paper_assistant.agent.nodes.research import extend_research, observe_research
from paper_assistant.agent.nodes.validate import validate_planned_plan
from paper_assistant.agent.state import AgentState

GRAPH_VERSION = "1.1.0"

TERMINAL_STATUSES = {"failed", "cancelled", "waiting_input"}


def build_graph(
    deps: AgentDependencies,
    checkpointer: Any | None = None,
) -> Any:
    graph: Any = StateGraph(AgentState)

    graph.add_node("classify", partial(classify, deps=deps))
    graph.add_node("plan", partial(plan_node, deps=deps))
    graph.add_node("validate_plan", partial(validate_planned_plan, deps=deps))
    graph.add_node("execute", partial(execute, deps=deps))
    graph.add_node("observe_research", partial(observe_research, deps=deps))
    graph.add_node("extend_research", partial(extend_research, deps=deps))
    graph.add_node("finalize", partial(finalize, deps=deps))

    graph.add_edge(START, "classify")
    graph.add_edge("classify", "plan")
    graph.add_edge("plan", "validate_plan")
    graph.add_conditional_edges(
        "validate_plan",
        _after_validation,
        {"plan": "plan", "execute": "execute", "finalize": "finalize"},
    )
    graph.add_conditional_edges(
        "execute",
        _after_execution,
        {"execute": "execute", "observe": "observe_research", "finalize": "finalize"},
    )
    graph.add_conditional_edges("observe_research", _after_observation,
                                {"extend": "extend_research", "finalize": "finalize"})
    graph.add_conditional_edges("extend_research", _after_extension,
                                {"execute": "execute", "finalize": "finalize"})
    graph.add_edge("finalize", END)

    return graph.compile(checkpointer=checkpointer)


def _after_validation(state: AgentState) -> str:
    status = str(state.get("status") or "running")
    if status in TERMINAL_STATUSES:
        return "finalize"
    if not state.get("plan"):
        return "plan"
    return "execute"


def _after_execution(state: AgentState) -> str:
    status = str(state.get("status") or "running")
    if state.get("research_status") == "checking" and status == "failed":
        return "observe"
    if status in TERMINAL_STATUSES:
        return "finalize"
    if has_more_steps(state):
        return "execute"
    if state.get("task_type") == "research.question":
        return "observe"
    return "finalize"


def _after_observation(state: AgentState) -> str:
    return "extend" if state.get("research_status") == "needs_review" else "finalize"


def _after_extension(state: AgentState) -> str:
    return "execute" if state.get("research_status") == "checking" else "finalize"


def graph_config(run_id: str, *, recursion_limit: int = 60) -> dict[str, Any]:
    """Checkpoint key is the run id, so a retry resumes the same thread."""
    return {
        "configurable": {"thread_id": run_id},
        "recursion_limit": recursion_limit,
    }

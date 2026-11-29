"""Observe committed reading results and permit one budgeted, targeted verification."""

# ruff: noqa: RUF001 -- user-facing research decisions use Chinese punctuation.
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from pydantic import ValidationError

from paper_assistant.agent.context import AgentDependencies, args_hash
from paper_assistant.agent.policy import PlanPolicyError, TaskPlan, validate_plan
from paper_assistant.agent.request_budget import agent_request_scope, request_usage
from paper_assistant.agent.state import AgentState
from paper_assistant.agent.step_repository import StepRecord
from paper_assistant.infra.request_ledger import RequestScope
from paper_assistant.jobs.execution_guard import check_execution
from paper_assistant.providers.protocols import ProviderError
from paper_assistant.research.gap_checks import recheck_sources, supported_gap_checks
from paper_assistant.schemas.research import GroundedAnswer
from paper_assistant.skills.builtin import GroundedQAInput


@dataclass
class Observation:
    step_id: str
    findings: list[tuple[str, list[str]]] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    papers: list[str] = field(default_factory=list)


def _observe(record: StepRecord) -> Observation:
    """Only publish claims linked by the reading service to this committed result's evidence."""
    data = record.result if isinstance(record.result, dict) else {}
    verified = set(record.evidence_ids)
    papers = record.input.get("paper_ids") or [record.input.get("paper_id")]
    out = Observation(record.step_id, papers=[p for p in papers if isinstance(p, str)])
    refs = {
        r["evidence_id"]
        for r in data.get("evidence", [])
        if isinstance(r, dict) and r.get("evidence_id") in verified
    }
    out.gaps.extend(str(g) for g in data.get("missing_information", []) if g)
    fields = (
        "claims",
        "experimental_findings",
        "contributions",
        "method_components",
        "author_limitations",
        "analyst_observations",
        "dimensions",
    )
    for key in fields:
        for claim in data.get(key, []):
            if not isinstance(claim, dict):
                continue
            ids = [e for e in claim.get("evidence_ids", []) if e in refs]
            complete = bool(ids) and len(ids) == len(claim.get("evidence_ids", []))
            supported = claim.get("support_status") == "supported" or (
                key == "dimensions" and claim.get("rating") in {"high", "medium", "low"}
            )
            text = claim.get("text") or claim.get("reason")
            if text and supported and complete:
                if claim.get("kind") == "interpretation" and not text.startswith("独立评议"):
                    text = f"独立评议：{text}"
                elif claim.get("kind") == "hypothesis" and not text.startswith("假设"):
                    text = f"假设：{text}"
                if claim.get("scope"):
                    text = f"{text}（适用范围：{claim['scope']}）"
                if len(out.findings) < 5:
                    out.findings.append((str(text), ids))
            elif text:
                out.gaps.extend(claim.get("limitations") or [f"尚缺足以核实此项描述的原文：{text}"])
    if (
        record.skill_id == "paper.citation_chain"
        and data.get("business_status") == "ready"
        and record.evidence_ids
    ):
        out.findings.append(
            ("已定位本次引用查询的原文位置，引用关系本身不能证明论断。", record.evidence_ids)
        )
    if (record.status == "partial" or data.get("insufficient")) and not out.gaps:
        out.gaps.extend(record.warnings or ["工具报告本次查阅的材料不完整。"])
    if not out.gaps and not out.findings:
        out.gaps.append("尚缺能够直接回答问题、并可回到原文的证据。")
    out.gaps = list(dict.fromkeys(out.gaps))
    return out


def _emit(
    state: AgentState,
    deps: AgentDependencies,
    decision_id: str,
    kind: str,
    summary: str,
    step_id: str,
    evidence_ids: list[str],
) -> None:
    check_execution()
    payload = {
        "decision_id": decision_id,
        "kind": kind,
        "summary": summary[:1800],
        "evidence_ids": list(dict.fromkeys(evidence_ids))[:20],
        "step_id": step_id,
    }
    if hasattr(deps.events, "append_research_decision"):
        deps.events.append_research_decision(state["run_id"], payload)
    else:
        deps.emit(state["run_id"], "research.decision", payload)


def _limit(
    state: AgentState, deps: AgentDependencies, gap: str, step: str, reason: str = ""
) -> dict[str, Any]:
    row = deps.steps.latest_for_step(state["run_id"], step) if deps.steps else None
    reviewed = []
    if row and row.status in {"succeeded", "partial"} and isinstance(row.result, dict):
        committed = set(row.evidence_ids)
        reviewed = [eid for eid in row.result.get("reviewed_source_ids", []) if eid in committed]
    checked = f"已重读本轮 {len(reviewed)} 处原文。" if reviewed else ""
    _emit(state, deps, "final", "limitation", f"{reason}{checked}仍待核实：{gap}", step, reviewed)
    return {"research_status": "partial"}


def _describe_gaps(gaps: list[str]) -> str:
    """Keep the tool's wording once, including when it reports the same gap after verification."""
    unique = dict.fromkeys(g.strip().rstrip("。.;；") for g in gaps if g.strip())
    return " ".join(g if g.endswith(("?", "？", "!", "！")) else g + "。" for g in unique if g)


def _remaining(state: AgentState, deps: AgentDependencies) -> tuple[int | None, int]:
    usage = state.get("usage") or {}
    if deps.request_ledger is not None:
        if not deps.request_history_available:
            return 0, 0
        usage = request_usage(
            deps.request_ledger, RequestScope(state["run_id"], state["project_id"], "planner")
        )
    limit = deps.budget.max_llm_calls
    remaining = None if limit is None else max(0, limit - usage.get("llm_calls", 0))
    return remaining, usage.get("planner_requests", 0)


def observe_research(state: AgentState, *, deps: AgentDependencies) -> dict[str, Any]:
    check_execution()
    plan = TaskPlan.model_validate(state["plan"])
    prior = state.get("research_review") or {}
    following = state.get("research_status") == "checking"
    accepted = deps.research_context or {}
    pinned = recheck_sources(accepted)
    replay = accepted.get("_answer_replay")
    required = prior["focus_gaps"] if following else (replay["gaps"] if replay else list(pinned))
    if following and state.get("status") == "failed":
        result = _limit(
            state,
            deps,
            prior["gap"],
            plan.steps[-1].id,
            "补查未完成（" + str(state.get("last_error_code") or "STEP_FAILED") + "）。",
        )
        # Preserve technical failures. A lack of remaining requests is an ordinary research limit.
        if state.get("last_error_code") in {"REQUEST_BUDGET_EXHAUSTED", "BUDGET_EXCEEDED"}:
            result["status"] = "running"
        return result
    steps = [plan.steps[-1]] if following else plan.steps
    observations = []
    verified = []
    for step in steps:
        row = deps.steps.latest_for_step(state["run_id"], step.id) if deps.steps else None
        if row is None or row.status not in {"succeeded", "partial"}:
            return _limit(state, deps, "未找到这一步可复核的已保存结果。", step.id)
        observed = _observe(row)
        if required:
            answer = GroundedAnswer.model_validate(row.result)
            refs = [e for e in answer.evidence if e.evidence_id in row.evidence_ids]
            verified = supported_gap_checks(required, answer.checks, answer.claims, refs, pinned)
            missing = [gap for gap in required if not any(c.gap == gap for c in verified)]
            observed.gaps = list(dict.fromkeys([*missing, *observed.gaps]))
            if pinned:
                observed.findings = [
                    (c.finding, [e.evidence_id for e in c.excerpts]) for c in verified
                ]
        for n, (summary, ids) in enumerate(observed.findings):
            _emit(state, deps, f"{step.id}:finding:{n}", "finding", summary, step.id, ids)
        observations.append(observed)
    turn = accepted.get("reader_turn") or {}
    qa_ids = {s.id for s in steps if s.skill_id == "paper.grounded_qa"}
    # A partial survey's unread sections are still visible in that tool result.
    # When the same reader question has an answering QA, follow up its factual gaps.
    answering = ([o for o in observations if o.step_id in qa_ids]
                 if turn and qa_ids else observations)
    gaps = [o for o in answering if o.gaps]
    findings = [(text, ids) for o in answering for text, ids in o.findings]
    if turn.get("mode") == "research" and all(
        s.skill_id in {"paper.screen", "paper.deep_read"} for s in steps
    ):
        # Workers may resume a survey-only plan accepted by an earlier version. Its section
        # findings and coverage warnings cannot establish that the reader's question was answered.
        gaps = [Observation(steps[-1].id, gaps=[turn.get("question") or state["message"]])]
    if following and prior["other_gaps"]:
        return _limit(
            state,
            deps,
            _describe_gaps([*prior["other_gaps"], *(g for o in gaps for g in o.gaps)]),
            steps[-1].id,
        )
    if not gaps and findings:
        if required:
            summary = "已依据原文核实：" + "；".join(c.finding for c in verified)
            ids = [e.evidence_id for c in verified for e in c.excerpts]
        elif len(observations) == 1 and len(findings) == 1:
            summary, ids = findings[0]
        else:
            summary = f"已核对 {len(observations)} 个步骤并整理 {len(findings)} 条有原文依据的发现，详见各项结果。"
            ids = [eid for _, evidence in findings for eid in evidence]
        _emit(state, deps, "final", "conclusion", summary, steps[-1].id, ids)
        return {"research_status": "succeeded"}
    focus = gaps[0]
    focus_gaps = [g if g in pinned else g[:1200] for g in focus.gaps[:4]]
    gap = _describe_gaps(focus_gaps)[:1800]
    if following or replay or turn.get("mode") == "quick":
        return _limit(state, deps, gap, focus.step_id)
    remaining, planner_calls = _remaining(state, deps)
    available = deps.budget.max_steps - len(plan.steps)
    qa = deps.registry.try_get("paper.grounded_qa")
    if qa is None:
        return _limit(state, deps, gap, focus.step_id, "当前缺少原文核验工具。")
    if (
        available < 1
        or (remaining is not None and remaining < 1 + qa.manifest.max_model_calls)
        or deps.budget.max_replans <= state.get("replan_count", 0)
    ):
        return _limit(state, deps, gap, focus.step_id, "已到本次任务的补查预算上限。")
    return {
        "research_status": "needs_review",
        "research_review": {
            "step_id": focus.step_id,
            "gap": gap,
            "focus_gaps": focus_gaps,
            "findings": [text[:500] for text, _ in findings][:8],
            "paper_ids": focus.papers,
            "other_gaps": [
                g[:500] for g in [*focus.gaps[4:], *(g for o in gaps[1:] for g in o.gaps)]
            ],
            "completed_steps": [s.id for s in plan.steps],
            "remaining_calls": remaining,
            "remaining_steps": available,
            "planner_requests": planner_calls,
        },
    }


def extend_research(state: AgentState, *, deps: AgentDependencies) -> dict[str, Any]:
    """Validate and append an extension; the completed plan and step identities stay immutable."""
    check_execution()
    review = state["research_review"]
    prior = TaskPlan.model_validate(state["plan"])
    remaining, planner_calls = _remaining(state, deps)
    review_key = args_hash({"review": review, "original": state["plan"]})
    receipt = getattr(deps.events, "research_extension", None)
    saved = receipt(state["run_id"], review_key) if receipt else None
    if saved is None and (
        (remaining is not None and remaining < 2) or planner_calls != review["planner_requests"]
    ):
        # If the worker crashed after dispatch but before a checkpoint, the ledger
        # already records that request. Do not buy another review plan on takeover.
        return _limit(state, deps, review["gap"], review["step_id"], "本次补查请求额度已占用。")
    try:
        if saved is not None:
            extension = TaskPlan.model_validate(saved)
        else:
            with agent_request_scope(
                deps.request_ledger,
                RequestScope(state["run_id"], state["project_id"], "planner"),
                history_available=deps.request_history_available,
                uncapped_reader_eval=deps.budget.max_llm_calls is None,
                provider=getattr(deps.planner, "provider", None),
            ):
                extension = deps.create_plan(state)
        if len(extension.steps) != 1:
            raise PlanPolicyError("补查仅接受一次有针对性的原文核验。")
        step = extension.steps[0]
        if (
            step.skill_id != "paper.grounded_qa"
            or step.id in review["completed_steps"]
            or step.depends_on
        ):
            raise PlanPolicyError("补查必须使用新的步骤标识并直接核验原文。")
        query = GroundedQAInput.model_validate(step.input)
        expected_papers = review["paper_ids"] or list(deps.scope.paper_ids)
        if query.paper_ids and expected_papers and set(query.paper_ids) != set(expected_papers):
            raise PlanPolicyError("补查的论文范围与待核实的发现不符。")
        step.input["paper_ids"] = expected_papers or query.paper_ids
        if saved is None:
            step.input["question"] = (
                f"待核实：{review['gap'][:750]}\n原问题：{state['message'][:620]}"
                f"\n查阅原文时请核对：{query.question[:590]}"
            )
        calls_after, _ = _remaining(state, deps)
        valid = validate_plan(
            extension,
            registry=deps.registry,
            scope=deps.scope,
            capabilities=deps.capabilities,
            budget=replace(deps.budget, max_steps=1, max_llm_calls=calls_after),
        )
    except ValidationError:
        return _limit(state, deps, review["gap"], review["step_id"], "补查请求参数不符合工具要求。")
    except (ProviderError, PlanPolicyError) as exc:
        return _limit(
            state, deps, review["gap"], review["step_id"], f"无法执行补查（{exc.code}）。"
        )
    updated = prior.model_copy(update={"steps": [*prior.steps, *valid.plan.steps]}).model_dump(mode="json")
    if saved is None and receipt:
        receipt(state["run_id"], review_key, valid.plan.model_dump(mode="json"), accepted_plan=updated)
    _emit(state, deps, "follow-up", "follow_up", "回到原文补查：" + review["gap"], step.id, [])
    return {
        "plan": updated,
        "research_status": "checking",
        "replan_count": state.get("replan_count", 0) + 1,
    }

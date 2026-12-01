"""Freeze the source of a reader question or a single-finding recheck at submission."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import Field, ValidationError
from sqlalchemy import select

from paper_assistant.agent.input_protocol import snapshot_of
from paper_assistant.agent.reader_recall import matching_older_turns
from paper_assistant.agent.recovery import IncompatibleCheckpointError
from paper_assistant.core.errors import AppError, NotFoundError, ValidationFailedError
from paper_assistant.documents.service import DocumentService
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import DocumentVersion, Paper, Run, RunEvent
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.documents import BBox
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.runs import CreateRunRequest

if TYPE_CHECKING:
    from paper_assistant.application import ApplicationRuntime


class ResearchDecision(Contract):
    decision_id: str
    kind: Literal["finding", "follow_up", "limitation", "conclusion"]
    summary: str
    step_id: str
    evidence_ids: list[str]


class DecisionList(Contract):
    items: list[ResearchDecision]


class ReaderContext(Contract):
    paper_id: str
    document_version_id: str
    page_index: int = Field(ge=0, strict=True)
    block_id: str | None = None
    source_bbox: BBox | None = None
    selected_text: str | None = Field(default=None, max_length=2000)


class RecheckContext(Contract):
    parent_run_id: str = Field(min_length=1)
    decision_id: str = Field(min_length=1)


class ReaderTurn(Contract):
    mode: Literal["research", "quick"]
    previous_run_id: str | None = Field(default=None, min_length=1, max_length=64)


def decisions(
    database: Database, run_id: str, *, project_id: str | None = None
) -> list[ResearchDecision]:
    with database.session() as session:
        row = session.get(Run, run_id)
        if row is None or (project_id is not None and row.project_id != project_id):
            raise NotFoundError("研究任务不存在")
        if row.task_type != "research.question" or row.operation != "agent.run":
            return []
        rows = session.scalars(
            select(RunEvent.payload_json)
            .where(RunEvent.run_id == run_id, RunEvent.event_type == "research.decision")
            .order_by(RunEvent.seq)
        )
        return [ResearchDecision.model_validate_json(payload) for payload in rows if payload]


def _papers(
    runtime: ApplicationRuntime, project_id: str, paper_ids: list[str], versions: list[str]
) -> list[dict[str, str]]:
    stmt = (
        select(Paper.id, Paper.title, DocumentVersion.id)
        .join(DocumentVersion, DocumentVersion.paper_id == Paper.id)
        .where(
            Paper.project_id == project_id,
            Paper.deleted_at.is_(None),
            DocumentVersion.parsed_artifact_id.is_not(None),
            DocumentVersion.status.not_in(["deleted", "failed"]),
        )
        .order_by(Paper.id, DocumentVersion.created_at.desc(), DocumentVersion.id.desc())
    )
    if paper_ids:
        stmt = stmt.where(Paper.id.in_(paper_ids))
    if versions:
        stmt = stmt.where(DocumentVersion.id.in_(versions))
    with runtime.database.session() as session:
        papers = []
        seen = set()
        for paper, title, version in session.execute(stmt):
            if paper not in seen or versions:
                papers.append({"paper_id": paper, "title": title, "document_version_id": version})
                seen.add(paper)
    if set(paper_ids) - seen or set(versions) - {p["document_version_id"] for p in papers}:
        raise NotFoundError("所选论文或版本在当前项目中不可用")
    if not papers:
        raise ValidationFailedError("请先在项目中准备至少一篇已解析的论文。")
    return papers


def _hint_pattern(hint: str) -> re.Pattern[str]:
    left = r"(?<![\d.,+\u2212-])" if hint[0].isdecimal() else ""
    right = r"(?!\d|[.,]\d)" if hint[-1].isdecimal() else ""
    return re.compile(left + re.escape(hint) + right)


def _selected_evidence(documents: DocumentService, ctx: ReaderContext) -> list[EvidenceRef]:
    parsed = documents.get_parsed_document(ctx.paper_id, ctx.document_version_id)
    page = next((p for p in parsed.pages if p.page_index == ctx.page_index), None)
    if page is None:
        raise ValidationFailedError("页码超过所选版本的范围")
    box = ctx.source_bbox
    if box and (box.x1 > page.width + 0.02 or box.y1 > page.height + 0.02):
        raise ValidationFailedError("选区超出了原文页面")
    blocks = parsed.blocks_for_page(ctx.page_index)
    if ctx.block_id:
        blocks = [b for b in blocks if b.block_id == ctx.block_id]
        if not blocks:
            raise ValidationFailedError("选中的内容不属于当前版本的这一页")
    if box:
        blocks = [
            b
            for b in blocks
            if b.bbox.x0 < box.x1
            and box.x0 < b.bbox.x1
            and b.bbox.y0 < box.y1
            and box.y0 < b.bbox.y1
        ]
        if ctx.block_id and not blocks:
            raise ValidationFailedError("选区与原文块的位置不符")
    # PDF text is only a hint for finding a span. A substring must not split a
    # numeric value ("5 s" in "0.5 s"). Otherwise quote the bounded source block.
    hint = ctx.selected_text
    matches: dict[str, re.Match[str]] = {}
    if hint:
        pattern = _hint_pattern(hint)
        matches = {b.block_id: match for b in blocks if (match := pattern.search(b.text))}
        if matches and not box and not ctx.block_id:
            blocks = [b for b in blocks if b.block_id in matches]
    refs = []
    for block in blocks:
        if not block.text.strip():
            continue
        match = matches.get(block.block_id)
        start, end = match.span() if match else (0, min(len(block.text), 1600))
        refs.append(
            documents.get_evidence_span(
                ctx.paper_id,
                version_id=ctx.document_version_id,
                block_id=block.block_id,
                start_char=start,
                end_char=end,
            )
        )
        if len(refs) == 8:
            break
    return refs


def worker_research_context(
    frozen: dict[str, Any] | None, documents: DocumentService | None
) -> dict[str, Any] | None:
    """Rebuild old reader selections without altering receipts or saved checkpoint bytes."""
    if frozen is None or "selected_text" not in frozen:
        return frozen
    if documents is None:
        raise ValidationFailedError("重新核对历史选区需要原文版本")
    reader = ReaderContext.model_validate(
        {k: frozen[k] for k in ReaderContext.model_fields if k in frozen}
    )
    if not any(
        p["paper_id"] == reader.paper_id and p["document_version_id"] == reader.document_version_id
        for p in frozen.get("papers", [])
    ):
        raise ValidationFailedError("历史选区与已固定的论文版本不符")
    refs = _selected_evidence(documents, reader)
    return {
        **{k: v for k, v in frozen.items() if k != "selected_text"},
        "evidence": [r.model_dump(mode="json") for r in refs],
        "evidence_ids": [r.evidence_id for r in refs],
    }


def check_legacy_reader_plan(
    payload: dict[str, Any],
    canonical: dict[str, Any] | None,
    checkpoint: Any,
) -> None:
    """A plan saved by an older planner can copy an unmatched selection into future inputs."""
    hint = (payload.get("_research_context") or {}).get("selected_text")
    if not hint or any(r["quote"] == hint for r in (canonical or {}).get("evidence", [])):
        return
    pattern = _hint_pattern(hint)
    if pattern.search(payload.get("message", "")):
        return  # Independently present in the user's actual question.

    def contains_hint(value: Any) -> bool:
        if isinstance(value, dict):
            return any(contains_hint(v) for v in value.values())
        if isinstance(value, list):
            return any(contains_hint(v) for v in value)
        return isinstance(value, str) and pattern.search(value) is not None

    channels = {"plan", "research_review", "last_error_message"}
    values = checkpoint.checkpoint.get("channel_values", {})
    if any(contains_hint(values.get(key)) for key in channels) or any(
        contains_hint(value) for _, key, value in checkpoint.pending_writes or [] if key in channels
    ):
        raise IncompatibleCheckpointError("历史计划使用了无法在原文定位的选区。请从原文重新提问。")


def _prior_outcome(
    runtime: ApplicationRuntime,
    reader: ReaderContext,
    events: list[str],
) -> tuple[str, str, dict[str, EvidenceRef]]:
    """Keep short findings and reopen their actual spans; the prose is only dialogue."""
    conclusions: list[str] = []
    limitation = ""
    refs: dict[str, EvidenceRef] = {}
    for event in events:
        decision = ResearchDecision.model_validate_json(event)
        if decision.kind == "limitation":
            limitation = limitation or decision.summary[:400]
            continue
        if decision.kind not in {"finding", "conclusion"} or decision.summary[:400] in conclusions:
            continue
        ids = list(dict.fromkeys(decision.evidence_ids))
        if not ids or len(conclusions) >= 2 or len(ids) > 20:
            continue
        try:
            spans = [refs.get(eid) or runtime.documents.get_evidence_by_id(eid) for eid in ids]
        except (AppError, ValidationError):
            continue
        if any(
            r.source_id != reader.paper_id or r.document_version_id != reader.document_version_id
            for r in spans
        ):
            continue
        # Preserve formula identity in the bounded conversation memory even when the
        # decision listed several prose definitions before its original display.
        for ref in sorted(spans, key=lambda r: r.equation_locator is None):
            if len(refs) == 3:
                break
            refs[ref.evidence_id] = ref
        conclusions.append(decision.summary[:400])
    return "\n".join(conclusions), limitation, refs


def _turn_outcome(
    runtime: ApplicationRuntime, reader: ReaderContext, run_id: str
) -> tuple[str, str, dict[str, EvidenceRef]]:
    with runtime.database.session() as session:
        events = session.scalars(
            select(RunEvent.payload_json)
            .where(RunEvent.run_id == run_id, RunEvent.event_type == "research.decision")
            .order_by(RunEvent.seq.desc())
            .limit(6)
        )
        payloads = [payload for payload in events if payload]
    return _prior_outcome(runtime, reader, payloads)


def _freeze_reader_turn(
    runtime: ApplicationRuntime,
    project_id: str,
    reader: ReaderContext,
    turn: ReaderTurn,
    question: str,
) -> dict[str, Any]:
    """Follow database parent links only. Never copy a predecessor's nested history."""
    rid = turn.previous_run_id
    history: list[dict[str, Any]] = []
    recalled: dict[str, EvidenceRef] = {}
    seen: set[str] = set()
    conversation = None
    while rid and len(history) < 3:
        with runtime.database.session() as session:
            row = session.get(Run, rid)
            if row is None or row.project_id != project_id:
                raise NotFoundError("此前的阅读问答不存在")
            saved = snapshot_of(row)
            source = saved.get("_research_context") or {}
            previous = source.get("reader_turn") or {}
            if (
                row.operation != "agent.run"
                or row.task_type != "research.question"
                or row.status not in {"succeeded", "partial"}
                or source.get("paper_id") != reader.paper_id
                or source.get("document_version_id") != reader.document_version_id
                or previous.get("mode") not in {"research", "quick"}
                or not row.conversation_id
                or previous.get("conversation_id") != row.conversation_id
                or (conversation is not None and conversation != row.conversation_id)
                or row.parent_run_id != previous.get("previous_run_id")
            ):
                raise ValidationFailedError("仅可继续同一项目、论文和版本中已完成的阅读问答")
            conversation = row.conversation_id
            parent = row.parent_run_id
            seen.add(rid)
            if parent in seen:
                raise ValidationFailedError("阅读问答的来源链无效")
        conclusion, limitation, refs = _turn_outcome(runtime, reader, rid)
        history.append(
            {
                "run_id": rid,
                "question": saved["message"][:800],
                "conclusion": conclusion,
                "limitation": limitation,
                "evidence_ids": list(refs),
            }
        )
        recalled.update(refs)
        rid = parent
    recall = []
    clarification = None
    if rid and conversation:
        older, clarification = matching_older_turns(
            runtime.database,
            rid,
            (project_id, reader.paper_id, reader.document_version_id, conversation),
            question,
            history,
        )
        for item in older:
            conclusion, limitation, refs = _turn_outcome(runtime, reader, item.run_id)
            if not refs:
                limitation = "这一轮没有可重新核对的原文证据。请在当前版本重新查阅。"
            summary = {
                "run_id": item.run_id,
                "question": item.question[:800],
                "evidence_ids": list(refs),
            }
            recall.append(summary)
            history.append(
                {**summary, "recalled": True, "conclusion": conclusion, "limitation": limitation}
            )
            recalled.update(refs)
    return {
        "reader_turn": {
            **turn.model_dump(exclude_none=True),
            "conversation_id": conversation or str(uuid4()),
            "question": question,
            "history": list(reversed(history)),
            **({"recall": recall} if recall else {}),
            **({"clarification": clarification} if clarification else {}),
        },
        "history_evidence": [r.model_dump(mode="json") for r in recalled.values()],
    }


def freeze_research_question(
    request: CreateRunRequest,
    project_id: str,
    runtime: ApplicationRuntime,
) -> dict[str, Any] | None:
    if request.task_type != "research.question":
        if "reader_turn" in request.options:
            raise ValidationFailedError("仅阅读器研究问答支持对话轮次")
        return None
    if request.dataset_ids or request.options.keys() - {"research_context", "reader_turn"}:
        raise ValidationFailedError("论文研究任务仅接受所选论文与阅读位置")
    raw = request.options.get("research_context")
    papers = list(dict.fromkeys(request.paper_ids))
    versions: list[str] = []
    refs: list[EvidenceRef] = []
    context: dict[str, Any] = {}
    reader: ReaderContext | None = None
    turn: ReaderTurn | None = None
    try:
        if "reader_turn" in request.options:
            if not isinstance(raw, dict) or "parent_run_id" in raw:
                raise ValidationFailedError("阅读器对话需要当前论文的阅读位置")
            turn = ReaderTurn.model_validate(request.options["reader_turn"])
            if turn.mode == "quick" and len(request.message) > 2000:
                raise ValidationFailedError(
                    "快速问答最多支持 2000 个字符。可缩短问题或使用研究模式。"
                )
        if isinstance(raw, dict) and "parent_run_id" in raw:
            recheck = RecheckContext.model_validate(raw)
            found = next(
                (
                    d
                    for d in decisions(
                        runtime.database, recheck.parent_run_id, project_id=project_id
                    )
                    if d.decision_id == recheck.decision_id
                ),
                None,
            )
            if (
                found is None
                or found.kind not in {"finding", "conclusion"}
                or not found.evidence_ids
            ):
                raise ValidationFailedError("请选择一条带原文证据的研究发现进行复查")
            refs = [
                runtime.documents.get_evidence_by_id(i) for i in dict.fromkeys(found.evidence_ids)
            ]
            evidence_papers = list(dict.fromkeys(r.source_id for r in refs))
            if papers and set(papers) != set(evidence_papers):
                raise ValidationFailedError("复查范围应与这条发现的证据一致")
            papers = evidence_papers
            versions = [r.document_version_id for r in refs if r.document_version_id]
            context = {**recheck.model_dump(), "finding": found.summary}
        elif raw is not None:
            reader = ReaderContext.model_validate(raw)
            if papers and set(papers) != {reader.paper_id}:
                raise ValidationFailedError("阅读位置与所选论文不符")
            papers, versions = [reader.paper_id], [reader.document_version_id]
            context = reader.model_dump(exclude_none=True, exclude={"selected_text"})
    except ValidationError as exc:
        raise ValidationFailedError("研究问题的阅读位置或复查来源无效") from exc
    context["papers"] = _papers(runtime, project_id, papers, versions)
    if reader:
        if turn:
            context.update(_freeze_reader_turn(runtime, project_id, reader, turn, request.message))
        refs = _selected_evidence(runtime.documents, reader)
    context["evidence"] = [r.model_dump(mode="json") for r in refs]
    context["evidence_ids"] = [r.evidence_id for r in refs]
    return context

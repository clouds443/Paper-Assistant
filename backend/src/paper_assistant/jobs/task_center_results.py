"""Project task summaries derived from receipts for just the selected groups."""

# ruff: noqa: RUF001 -- Chinese user-facing punctuation.
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import ValidationError
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from paper_assistant.agent.step_repository import MAX_INLINE_RESULT_BYTES
from paper_assistant.infra.models import (
    Artifact,
    DocumentVersion,
    FullReadCheckpoint,
    Paper,
    RunEvent,
    RunStep,
)
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.research.answer_failure import ANSWER_FORMAT_INVALID
from paper_assistant.schemas.research import ReadingCoverage
from paper_assistant.schemas.runs import ReaderAnswerFormatFailure
from paper_assistant.schemas.task_center import TaskCenterAction


class AttemptResult(NamedTuple):
    summary: str
    action: TaskCenterAction
    has_answer: bool = False
    needs_attention: bool = False
    reading_coverage: ReadingCoverage | None = None


def _object(value: str | bytes | None) -> dict[str, Any]:
    try:
        obj = json.loads(value or "{}")
    except (ValueError, UnicodeError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _file(base: Path, artifact: Artifact | None, kind: str) -> Path | None:
    if artifact is None or artifact.kind != kind:
        return None
    try:
        path = (base / artifact.relative_key).resolve()
        if (
            path.is_relative_to(base)
            and path.is_file()
            and path.stat().st_size == artifact.size_bytes
        ):
            return path
    except (ValueError, OSError, RuntimeError):
        pass
    return None


def _publications(session: Session, project: str, identifiers: set[str]) -> dict[str, Artifact]:
    if not identifiers:
        return {}
    return {
        a.id: a
        for a in session.scalars(
            select(Artifact).where(Artifact.project_id == project, Artifact.id.in_(identifiers))
        )
    }


def _reader_available(row: dict[str, Any]) -> bool:
    page = row.get("page")
    count = row.get("page_count")
    question = row.get("turn_question")
    return (
        row["operation"] == "agent.run"
        and row.get("valid_version") is True
        and row.get("raw_paper") == row.get("paper")
        and row.get("raw_version") == row.get("version")
        and row.get("mode") in ("quick", "research")
        and bool(row.get("conversation_id"))
        and row["conversation_id"] == row.get("turn_conversation")
        and isinstance(question, str)
        and bool(question.strip())
        and row.get("page_type") == "integer"
        and type(page) is int
        and page >= 0
        and (count is None or page < count)
    )


def _valid_failure(result: dict[str, Any], row: dict[str, Any]) -> bool:
    if result.get("kind") != "reader_answer_format_failure" or not isinstance(
        result.get("replay"), dict
    ):
        return False
    if not (
        row.get("pinned_paper") == row["paper"] and row.get("pinned_version") == row["version"]
    ):
        return False
    try:
        receipt = ReaderAnswerFormatFailure(
            run_id=row["id"], quotes=result.get("quotes"), diagnostics=result.get("diagnostics")
        )
    except ValidationError:
        return False
    replay = result["replay"]
    return (
        isinstance(replay.get("question"), str)
        and isinstance(replay.get("evidence_ids"), list)
        and isinstance(replay.get("hashes"), dict)
        and all(q.document_version_id == row["version"] for q in receipt.quotes)
    )


def _answer_state(
    decisions: list[dict[str, Any]], qa_steps: dict[str, tuple[str, set[str]]]
) -> tuple[bool, bool]:
    final: dict[str, Any] = next(
        (d for d in reversed(decisions) if d.get("decision_id") == "final"), {}
    )
    incomplete_check = final.get("kind") == "limitation" and "补查" in str(final.get("summary", ""))
    for item in decisions:
        ids = item.get("evidence_ids")
        if (
            item.get("kind") not in {"conclusion", "finding"}
            or not item.get("summary")
            or not isinstance(ids, list)
            or not ids
        ):
            continue
        if not all(isinstance(i, str) for i in ids):
            continue
        step = qa_steps.get(str(item.get("step_id")))
        if item.get("kind") == "finding" and not qa_steps and not final:
            continue
        if qa_steps and (
            step is None or step[0] not in {"succeeded", "partial"} or not set(ids) <= step[1]
        ):
            continue
        if item.get("kind") == "finding" and final.get("kind") == "conclusion":
            final_ids = final.get("evidence_ids")
            if not isinstance(final_ids, list) or not all(i in final_ids for i in ids):
                continue
        return True, incomplete_check
    # An explicit final limitation with a completed QA step is itself a readable
    # reply to a question whose evidence was insufficient.
    final_step = qa_steps.get(str(final.get("step_id")))
    return bool(
        final.get("kind") == "limitation"
        and final.get("summary")
        and final_step
        and final_step[0] in {"succeeded", "partial"}
    ), incomplete_check


def _result_for(
    row: dict[str, Any],
    output: dict[str, Any],
    decisions: list[dict[str, Any]],
    qa_steps: dict[str, tuple[str, set[str]]],
    files: dict[str, Artifact],
    base: Path,
) -> AttemptResult:
    rid, status = row["id"], row["status"]
    detail = TaskCenterAction(kind="detail", label="查看详情", run_id=rid)
    if row["task_type"] in {"deep_read", "paper.deep_read"} and row["operation"] == "agent.run":
        if row.get("valid_version"):
            detail = detail.model_copy(update={"paper_id": row["paper"], "document_version_id": row["version"]})
        try:
            progress = ReadingCoverage.model_validate(output["coverage_details"])
        except (KeyError, ValidationError):
            progress = None
        if progress is not None:
            return AttemptResult(
                f"已完整读完 {progress.processed_sections}/{progress.total_sections} 节",
                detail.model_copy(update={"label": "查看进度" if status in {"running", "queued"} else "查看精读"}),
                reading_coverage=progress,
            )
    if (row["task_type"] == "paper.resources.lookup" and row["operation"] == "agent.run"
            and row.get("valid_version") and row.get("paper") == row.get("resource_paper")
            and row.get("version") == row.get("resource_version")):
        summary = {"queued": "资料查找排队中", "running": "正在查找公开资料",
                   "succeeded": "资料查找已完成", "partial": "资料查找部分完成",
                   "failed": "资料查找失败", "cancelled": "资料查找已取消"}.get(status, "查看资料查找记录")
        return AttemptResult("正在取消" if row["cancel_requested"] and status in {"queued","running"} else summary,
                             TaskCenterAction(kind="resources", label="查看资料", run_id=rid,
                                              paper_id=row["paper"], document_version_id=row["version"]))
    if status == "waiting_input":
        return AttemptResult(
            "等待补充信息",
            TaskCenterAction(kind="input", label="补充信息", run_id=rid),
            needs_attention=True,
        )
    if status in {"queued", "running"}:
        summary = "任务排队中" if status == "queued" else "任务执行中"
        return AttemptResult(
            "正在取消" if row["cancel_requested"] else summary,
            detail.model_copy(update={"label": "查看进度"}),
        )

    if row["task_type"] == "research.question":
        reader = (
            TaskCenterAction(
                kind="reader",
                label="查看回答",
                run_id=rid,
                paper_id=row.get("paper"),
                document_version_id=row.get("version"),
            )
            if _reader_available(row)
            else None
        )
        if status == "failed" and row["error_code"] == ANSWER_FORMAT_INVALID:
            if reader and _valid_failure(output, row):
                return AttemptResult(
                    "答案格式校验失败，可重新生成回答",
                    reader.model_copy(update={"label": "查看原文与重试"}),
                    needs_attention=True,
                )
            return AttemptResult("答案格式校验失败，本次未生成回答", detail)
        answered, incomplete = _answer_state(decisions, qa_steps)
        if answered:
            summary = (
                "已生成回答，后续补查未完成"
                if incomplete or status == "failed"
                else "已生成回答，部分内容仍待核实"
                if status == "partial"
                else "已生成回答"
            )
            return AttemptResult(summary, reader or detail, has_answer=True)
        if row["error_code"] == "MODEL_UNAVAILABLE" or (
            row["error_code"] == "STEP_FAILED"
            and "connection failed" in (row["error_message"] or "")
        ):
            return AttemptResult("连接模型失败，本次未生成回答", detail)
        return AttemptResult(
            "本次未生成回答" if status == "failed" else "未找到已保存的回答", detail
        )

    if row["task_type"] in {"translate", "paper.translate"}:
        pdf_id, alignment_id = output.get("pdf_artifact_id"), output.get("alignment_artifact_id")
        pdf = files.get(pdf_id) if isinstance(pdf_id, str) else None
        mapping = files.get(alignment_id) if isinstance(alignment_id, str) else None
        if (
            pdf
            and mapping
            and row.get("valid_version")
            and pdf.run_id == rid
            and mapping.run_id == rid
        ):
            meta = _object(mapping.provenance_json)
            if (
                meta.get("pdf_artifact_id") == pdf_id
                and meta.get("paper_id") == output.get("paper_id") == row["paper"]
                and meta.get("document_version_id")
                == output.get("document_version_id")
                == row["version"]
                and _file(base, pdf, "translated_pdf")
                and _file(base, mapping, "translation_alignment")
            ):
                return AttemptResult(
                    "已发布译文 PDF",
                    TaskCenterAction(
                        kind="translation",
                        label="下载中文 PDF"
                        if meta.get("target_language") in ("zh", "zh-CN", "zh-Hans")
                        else "下载译文 PDF",
                        run_id=rid,
                        paper_id=row["paper"],
                        document_version_id=row["version"],
                        pdf_artifact_id=pdf_id,
                    ),
                )
        return AttemptResult(
            "已保存译文片段，尚无已发布 PDF"
            if output.get("segments")
            else "本次没有可下载的译文 PDF",
            detail,
        )
    return AttemptResult(
        {
            "succeeded": "任务已完成",
            "partial": "任务部分完成",
            "failed": "任务执行失败",
            "cancelled": "任务已取消",
        }.get(status, "查看任务记录"),
        detail,
    )


def attempt_result(
    session: Session, store: ArtifactStore, project: str, rows: list[dict[str, Any]]
) -> dict[str, AttemptResult]:
    # PDF and alignment are registered together, before the step payload is
    # serialized. Large translations can legitimately omit that payload.
    translations = {r["id"] for r in rows if r["task_type"] in {"translate", "paper.translate"}}
    published: dict[str, dict[str, Any]] = {}
    if translations:
        metadata = case((func.json_valid(Artifact.provenance_json), Artifact.provenance_json))
        for rid, aid, paper, version, pdf in session.execute(
            select(
                Artifact.run_id,
                Artifact.id,
                func.json_extract(metadata, "$.paper_id"),
                func.json_extract(metadata, "$.document_version_id"),
                func.json_extract(metadata, "$.pdf_artifact_id"),
            )
            .where(
                Artifact.project_id == project,
                Artifact.run_id.in_(translations),
                Artifact.kind == "translation_alignment",
            )
            .order_by(Artifact.created_at, Artifact.id)
        ):
            if rid and all(isinstance(v, str) and v for v in (paper, version, pdf)):
                published[rid] = {
                    "paper_id": paper,
                    "document_version_id": version,
                    "pdf_artifact_id": pdf,
                    "alignment_artifact_id": aid,
                }
        for r in rows:
            publication = published.get(r["id"])
            if publication:
                r["paper"] = r.get("paper") or publication["paper_id"]
                r["version"] = r.get("version") or publication["document_version_id"]
    paper_ids = {r["paper"] for r in rows if isinstance(r.get("paper"), str)}
    papers = {
        row.id: row.title
        for row in session.execute(
            select(Paper.id, Paper.title).where(
                Paper.id.in_(paper_ids), Paper.project_id == project, Paper.deleted_at.is_(None)
            )
        )
    }
    versions = {
        v.id: (v.paper_id, v.page_count)
        for v in session.execute(
            select(DocumentVersion.id, DocumentVersion.paper_id, DocumentVersion.page_count).where(
                DocumentVersion.paper_id.in_(papers),
                DocumentVersion.status.not_in(["deleted", "failed"]),
                DocumentVersion.id.in_(
                    {r["version"] for r in rows if isinstance(r.get("version"), str)}
                ),
            )
        )
    }
    research = {
        r["id"]
        for r in rows
        if r["task_type"] == "research.question"
        and r["status"] not in {"queued", "running", "waiting_input"}
    }
    for r in rows:
        r["paper_title"] = (
            papers.get(r["paper"]) if isinstance(r.get("paper"), str) else None
        ) or (r.get("frozen_title") if isinstance(r.get("frozen_title"), str) else None)
        version = versions.get(r["version"]) if isinstance(r.get("version"), str) else None
        r["valid_version"] = bool(version and version[0] == r.get("paper"))
        r["page_count"] = version[1] if version else None

    events: dict[str, list[dict[str, Any]]] = {}
    if research:
        for rid, payload in session.execute(
            select(RunEvent.run_id, RunEvent.payload_json)
            .where(RunEvent.run_id.in_(research), RunEvent.event_type == "research.decision")
            .order_by(RunEvent.seq)
        ):
            events.setdefault(rid, []).append(_object(payload))

    qa_steps: dict[str, dict[str, tuple[str, set[str]]]] = {}
    selected: dict[str, tuple[str | None, str | None]] = {}
    reading_ids = {r["id"] for r in rows if r["task_type"] in {"deep_read", "paper.deep_read"}}
    checkpoints = {}
    if reading_ids:
        readers = {r["id"]: r for r in rows if r["id"] in reading_ids and r.get("valid_version")}
        for rid, paper, version, saved in session.execute(select(
            FullReadCheckpoint.run_id, FullReadCheckpoint.paper_id,
            FullReadCheckpoint.document_version_id, FullReadCheckpoint.coverage_json,
        ).where(FullReadCheckpoint.run_id.in_(readers))):
            reader = readers[rid]
            if reader["paper"] == paper and reader["version"] == version:
                checkpoints[rid] = {"coverage_details": _object(saved)}
    historical_reads = reading_ids - checkpoints.keys()
    if research or translations or historical_reads:
        result_needed = or_(
            RunStep.skill_id.in_(["paper.deep_read", "paper.translate"]), RunStep.error_code == ANSWER_FORMAT_INVALID
        )
        steps = session.execute(
            select(
                RunStep.run_id,
                RunStep.step_id,
                RunStep.skill_id,
                RunStep.status,
                RunStep.error_code,
                RunStep.evidence_ids_json,
                RunStep.result_artifact_id,
                case((result_needed, RunStep.result_json)),
            )
            .where(
                RunStep.project_id == project,
                RunStep.run_id.in_(research | historical_reads | (translations - published.keys())),
                RunStep.skill_id.in_(["paper.grounded_qa", "paper.translate", "paper.deep_read"]),
            )
            .order_by(RunStep.seq, RunStep.attempt)
        )
        for rid, sid, skill, status, code, evidence, artifact, inline in steps:
            if skill == "paper.grounded_qa":
                try:
                    ids = json.loads(evidence)
                except ValueError:
                    ids = []
                qa_steps.setdefault(rid, {})[sid] = (
                    status,
                    {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set(),
                )
                if status == "failed" and code == ANSWER_FORMAT_INVALID:
                    selected[rid] = (artifact, inline)
            elif status in {"succeeded", "partial"} and rid not in published:
                selected[rid] = (artifact, inline)
    base = store.artifacts_root(project).resolve()
    files = _publications(session, project, {a for a, _ in selected.values() if a})
    outputs = {**published, **checkpoints}
    for rid, (aid, inline) in selected.items():
        if aid:
            path = _file(base, files.get(aid), "run_step_result")
            try:
                output = (
                    _object(path.read_bytes())
                    if path and path.stat().st_size <= MAX_INLINE_RESULT_BYTES
                    else {}
                )
            except OSError:
                output = {}
        else:
            output = _object(inline)
        outputs[rid] = output
    publication_ids = {
        v[k]
        for v in outputs.values()
        for k in ("pdf_artifact_id", "alignment_artifact_id")
        if isinstance(v.get(k), str)
    }
    files.update(_publications(session, project, publication_ids))
    return {
        r["id"]: _result_for(
            r,
            outputs.get(r["id"], {}),
            events.get(r["id"], []),
            qa_steps.get(r["id"], {}),
            files,
            base,
        )
        for r in rows
    }

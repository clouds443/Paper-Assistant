"""Read-only, project-wide grouping with keyset pagination over canonical tasks."""

# ruff: noqa: RUF001 -- Chinese user-facing punctuation.
from __future__ import annotations

import base64
import json
from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from paper_assistant.core.errors import NotFoundError, ValidationFailedError
from paper_assistant.core.time import as_utc
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Project
from paper_assistant.infra.storage import ArtifactStore
from paper_assistant.jobs.task_center_results import attempt_result
from paper_assistant.schemas.runs import RUN_TERMINAL_STATUSES
from paper_assistant.schemas.task_center import (
    TaskCenterAttempt,
    TaskCenterItem,
    TaskCenterResponse,
)

HISTORY_SIZE = 30

TASK_LABELS = {
    "paper.resources.lookup": "查找论文公开资料",
    "research.question": "研究问答",
    "translate": "论文翻译",
    "paper.translate": "论文翻译",
    "deep_read": "论文精读",
    "paper.deep_read": "论文精读",
    "screen": "论文初筛",
    "paper.screen": "论文初筛",
    "citation.explore": "引用链探索",
    "citation.navigate": "引用导航",
    "document.ingest": "论文解析",
    "document.ocr": "论文文字识别",
    "index.build": "项目索引构建",
    "delivery.review": "生成文献综述",
    "delivery.review_export": "导出文献综述",
    "delivery.graph": "生成知识图谱",
}

# Keep the project-wide portion slim. Neither step payloads, event streams nor
# full snapshots cross into Python to find the first page of canonical tasks.
_GROUPS = """
WITH RECURSIVE scoped AS (
    SELECT id, created_at, updated_at, status, task_type, error_code,
           CASE WHEN operation = 'agent.run' AND task_type = 'research.question'
                AND json_valid(input_snapshot_json)
                THEN coalesce(json_extract(input_snapshot_json,'$._research_context._answer_replay.failed_run_id'),
                    CASE WHEN json_extract(input_snapshot_json,'$._research_context.decision_id') != ''
                        AND json_extract(input_snapshot_json,'$._research_context.parent_run_id') = parent_run_id
                        THEN parent_run_id END) END AS source_id
    FROM runs WHERE project_id = :project
), links AS (
    SELECT r.id, p.id AS parent FROM scoped r
    LEFT JOIN scoped p ON p.id = r.source_id AND p.id != r.id AND p.task_type = 'research.question'
), tree(id, root, depth) AS (
    SELECT id, id, 0 FROM links WHERE parent IS NULL
    UNION ALL SELECT l.id, t.root, t.depth+1 FROM tree t JOIN links l ON l.parent = t.id
), members AS (
    SELECT s.*, coalesce(t.root,s.id) AS root, coalesce(t.depth,0) AS depth
    FROM scoped s LEFT JOIN tree t ON t.id=s.id
), ranked AS (
    SELECT m.*, row_number() OVER (PARTITION BY root ORDER BY created_at DESC, depth DESC, id DESC) AS newest,
        max(CASE WHEN root=id THEN created_at END) OVER (PARTITION BY root) AS root_created,
        max(updated_at) OVER (PARTITION BY root) AS changed
    FROM members m
)
"""
# Only inspect full questions/paper titles before LIMIT when the user is searching.
# json_each permits matches on the second or later paper of a multi-paper task.
_SEARCH = """
AND EXISTS (SELECT 1 FROM members matched JOIN runs raw ON raw.id=matched.id
    WHERE matched.root=ranked.root AND (
        instr(lower(CASE WHEN json_valid(raw.input_snapshot_json)
              THEN json_extract(raw.input_snapshot_json,'$.message') END), lower(:q)) > 0
        OR instr(lower(coalesce((SELECT value FROM json_each(:labels) WHERE key=matched.task_type),
                         '项目任务')),lower(:q)) > 0
        OR EXISTS (SELECT 1 FROM papers p WHERE p.project_id=:project
            AND instr(lower(p.title),lower(:q)) > 0 AND p.id IN (
                SELECT value FROM json_each(CASE WHEN json_valid(raw.input_snapshot_json)
                    THEN raw.input_snapshot_json END,'$.paper_ids')
                UNION SELECT CASE WHEN json_valid(raw.input_snapshot_json)
                    THEN json_extract(raw.input_snapshot_json,'$.paper_id') END
                UNION SELECT CASE WHEN json_valid(raw.input_snapshot_json)
                    THEN json_extract(raw.input_snapshot_json,'$._research_context.paper_id') END
            ))
        OR EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(raw.input_snapshot_json)
                    THEN raw.input_snapshot_json END,'$._research_context.papers') jp
            WHERE jp.type='object' AND instr(lower(json_extract(jp.value,'$.title')),lower(:q))>0)
    ))
"""

_SELECTED = """
, chosen AS (
    SELECT root, changed, root_created FROM ranked
    WHERE newest=1 AND (:status IS NULL OR status=:status) AND (:task IS NULL OR task_type=:task)
    {search} {section}
    ORDER BY root_created DESC, root DESC {limit}
)
SELECT chosen.root, chosen.changed, chosen.root_created, r.id, r.status, r.task_type, r.operation, r.error_code,
       substr(r.error_message,1,400) AS error_message, r.cancel_requested, r.created_at,
       r.conversation_id, r.parent_run_id,
       CASE WHEN json_valid(r.input_snapshot_json) THEN json_object(
           'message', substr(json_extract(r.input_snapshot_json,'$.message'),1,500),
           'paper', coalesce(json_extract(r.input_snapshot_json,'$._research_context.paper_id'),
                json_extract(r.input_snapshot_json,'$.paper_id'),json_extract(r.input_snapshot_json,'$.paper_ids[0]')),
           'version', coalesce(json_extract(r.input_snapshot_json,'$._research_context.document_version_id'),
                json_extract(r.input_snapshot_json,'$._reading_request.document_version_id'),
                json_extract(r.input_snapshot_json,'$.document_version_id')),
           'frozen_title', coalesce(json_extract(r.input_snapshot_json,'$._research_context.papers[0].title'),
               json_extract(r.input_snapshot_json,'$._resource_request.metadata.local_title')),
           'resource_paper', json_extract(r.input_snapshot_json,'$._resource_request.paper_id'),
           'resource_version', json_extract(r.input_snapshot_json,'$._resource_request.document_version_id'),
           'target_language', coalesce(json_extract(r.input_snapshot_json,'$._reading_request.target_language'),
               json_extract(r.input_snapshot_json,'$.options.target_language'),'zh-CN'),
           'mode', json_extract(r.input_snapshot_json,'$._research_context.reader_turn.mode'),
           'turn_question', substr(json_extract(r.input_snapshot_json,'$._research_context.reader_turn.question'),1,500),
           'raw_paper',json_extract(r.input_snapshot_json,'$._research_context.paper_id'),
           'raw_version',json_extract(r.input_snapshot_json,'$._research_context.document_version_id'),
           'page',json_extract(r.input_snapshot_json,'$._research_context.page_index'),
           'page_type',json_type(r.input_snapshot_json,'$._research_context.page_index'),
           'turn_conversation', json_extract(r.input_snapshot_json,'$._research_context.reader_turn.conversation_id'),
           'previous', json_extract(r.input_snapshot_json,'$._research_context.reader_turn.previous_run_id'),
           'pinned_paper',json_extract(r.input_snapshot_json,'$._research_context.papers[0].paper_id'),
           'pinned_version',json_extract(r.input_snapshot_json,'$._research_context.papers[0].document_version_id')
       ) END AS facts
FROM chosen JOIN members m ON m.root=chosen.root JOIN runs r ON r.id=m.id
ORDER BY chosen.root_created DESC, chosen.root DESC, r.created_at DESC, m.depth DESC, r.id DESC
"""


def _cursor(value: str | None, scope: list[str | None]) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    try:
        marker, stamp, root = json.loads(base64.urlsafe_b64decode(value))
        if marker != scope or not isinstance(stamp, str) or not isinstance(root, str) or not root:
            raise ValueError
        datetime.fromisoformat(stamp)
        return stamp, root
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ValidationFailedError("历史任务分页位置无效") from exc


def _items(
    session: Session, store: ArtifactStore, params: dict[str, Any], section: str, limit: str = ""
) -> tuple[list[TaskCenterItem], dict[str, str], set[str]]:
    sql = _GROUPS + _SELECTED.format(
        search=_SEARCH if params["q"] else "", section=section, limit=limit
    )
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    stamps: dict[str, str] = {}
    for rec in session.execute(text(sql), params).mappings():
        row = dict(rec)
        row.update(json.loads(row.pop("facts") or "{}"))
        groups[row["root"]].append(row)
        stamps[row["root"]] = row["root_created"]
    if not groups:
        return [], stamps, set()
    rows = [r for group in groups.values() for r in group]
    results = attempt_result(session, store, params["project"], rows)
    items = []
    attention: set[str] = set()
    for root, group in groups.items():
        latest = group[0]
        title_row = next((r for r in group if r["id"] == root), latest)
        title = title_row.get("message")
        if title_row["task_type"] in {"translate", "paper.translate"} and title_row.get(
            "paper_title"
        ):
            language = "中文" if title_row["target_language"] in ("zh", "zh-CN", "zh-Hans") else ""
            title = f"《{title_row['paper_title']}》的{language}译本"
        elif title_row["task_type"] == "paper.resources.lookup" and title_row.get("paper_title"):
            title = f"查找《{title_row['paper_title']}》的公开资料"
        elif not isinstance(title, str) or not title.strip():
            title = TASK_LABELS.get(title_row["task_type"], "项目任务")
        outcome = results[latest["id"]]
        summary, action = outcome.summary, outcome.action
        if latest["status"] in RUN_TERMINAL_STATUSES and not (
            outcome.has_answer and action.kind == "reader"
        ):
            prior_answers = [results[r["id"]] for r in group[1:] if results[r["id"]].has_answer]
            answer = next((a for a in prior_answers if a.action.kind == "reader"), None)
            if not answer and not outcome.has_answer and prior_answers:
                answer = prior_answers[0]
            if answer:
                summary = (
                    "已生成回答，后续补查已完成"
                    if latest["status"] == "succeeded"
                    else "已生成回答，后续补查未完成"
                )
                action = answer.action
                outcome = answer
        if outcome.needs_attention:
            attention.add(root)
        items.append(
            TaskCenterItem(
                group_id=root,
                run_id=latest["id"],
                title=title,
                paper_title=title_row.get("paper_title"),
                task_type=latest["task_type"],
                status=latest["status"],
                updated_at=as_utc(datetime.fromisoformat(latest["changed"])),
                cancel_requested=bool(latest["cancel_requested"]),
                summary=summary,
                reading_coverage=outcome.reading_coverage,
                action=action,
                attempts=[
                    TaskCenterAttempt(
                        run_id=r["id"],
                        status=r["status"],
                        created_at=as_utc(datetime.fromisoformat(r["created_at"])),
                        action=results[r["id"]].action,
                    )
                    for r in group
                ],
            )
        )
    return items, stamps, attention


def task_center(
    database: Database,
    store: ArtifactStore,
    project: str,
    *,
    q: str = "",
    status: str | None = None,
    task_type: str | None = None,
    cursor: str | None = None,
) -> TaskCenterResponse:
    q = q.strip()
    scope = [project, q, status, task_type]
    stamp, root = _cursor(cursor, scope)
    params = {
        "project": project,
        "q": q,
        "status": status,
        "task": task_type,
        "stamp": stamp,
        "root": root,
        "labels": json.dumps(TASK_LABELS, ensure_ascii=False),
    }
    with database.session() as session:
        # SQLite's legacy transaction mode does not BEGIN on SELECT. Pin all
        # statements to one read snapshot even if a worker finishes concurrently.
        session.execute(text("BEGIN"))
        if session.scalar(select(Project.id).where(Project.id == project)) is None:
            raise NotFoundError("项目不存在")
        pending, _, attention_ids = _items(
            session,
            store,
            params,
            """
            AND (status IN ('running','queued','waiting_input') OR
                 (status='failed' AND error_code='ANSWER_FORMAT_INVALID'))
        """,
        )
        active = [i for i in pending if i.status in {"running", "queued"}]
        attention = [i for i in pending if i.group_id in attention_ids]
        history, stamps, _ = _items(
            session,
            store,
            {**params, "excluded": json.dumps([i.group_id for i in attention])},
            """AND status NOT IN ('running','queued','waiting_input')
               AND root NOT IN (SELECT value FROM json_each(:excluded))
               AND (:stamp IS NULL OR (root_created, root) < (:stamp, :root))""",
            f"LIMIT {HISTORY_SIZE + 1}",
        )
    next_cursor = None
    if len(history) > HISTORY_SIZE:
        history = history[:HISTORY_SIZE]
        last = history[-1].group_id
        next_cursor = base64.urlsafe_b64encode(
            json.dumps([scope, stamps[last], last], ensure_ascii=False).encode()
        ).decode()
    return TaskCenterResponse(
        project_id=project,
        active=active,
        attention=attention,
        history=history,
        next_cursor=next_cursor,
    )

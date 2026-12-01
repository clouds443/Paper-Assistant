"""Select earlier questions from the current reader branch using source identifiers."""

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select

from paper_assistant.core.errors import ValidationFailedError
from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Run, RunEvent
from paper_assistant.retrieval.academic_query import academic_anchors

_FIRST = re.compile(
    r"最开始|最早|第一个问题|第一轮|最初|\b(?:very first|original question|first question)\b", re.I
)
_BACK = re.compile(r"之前|当时|先前|那个|刚才|前面|再说|\b(?:earlier|previously|original)\b", re.I)
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)*")
_PERCENT = re.compile(r"(?<![\d.])\d+(?:\.\d+)?\s*%")


def _keys(text: str) -> tuple[set[str], set[str], set[str]]:
    normalized = unicodedata.normalize("NFKC", text)
    names = {
        s.casefold()
        for s in _WORD.findall(normalized)
        if any(c.isdigit() for c in s)
        or "-" in s
        or (len(s) > 1 and any(c.isupper() for c in s[1:]))
    }
    # Roman numerals identify labels; on their own they also match unrelated sections.
    names = {s for s in names if not re.fullmatch(r"[ivxlcdm]+", s)}
    return (
        academic_anchors(normalized),
        names,
        {str(Decimal(x[:-1].strip()).normalize()) for x in _PERCENT.findall(normalized)},
    )


@dataclass(frozen=True)
class EarlierTurn:
    run_id: str
    question: str
    parent: str | None
    findings: str


def matching_older_turns(
    db: Database,
    parent: str | None,
    scope: tuple[str, str, str, str],
    question: str,
    recent: list[dict[str, Any]],
) -> tuple[list[EarlierTurn], str | None]:
    """Inspect compact, scoped ancestor receipts. Candidate answer text never becomes evidence."""
    if not parent:
        return [], None
    labels, names, values = _keys(question)
    first = bool(_FIRST.search(question))
    if not first and not (labels or names or values):
        return [], None
    if not first and not _BACK.search(question):
        for receipt in recent:
            keys = _keys(receipt["question"] + " " + receipt["conclusion"])
            if all(
                wanted <= got for wanted, got in zip((labels, names, values), keys, strict=True)
            ):
                return [], None

    project, paper, version, conversation = scope

    # Expand only through ancestors whose own scope, saved parent and conversation
    # validate. UNION also terminates on a corrupt cyclic branch.
    def value(path: str) -> Any:
        valid_json = case(
            (func.json_valid(Run.input_snapshot_json) == 1, Run.input_snapshot_json), else_="{}"
        )
        return func.json_extract(valid_json, "$._research_context." + path)

    valid = (
        Run.project_id == project,
        Run.conversation_id == conversation,
        Run.task_type == "research.question",
        Run.operation == "agent.run",
        Run.status.in_(("succeeded", "partial")),
        value("paper_id") == paper,
        value("document_version_id") == version,
        value("reader_turn.conversation_id") == conversation,
        value("reader_turn.mode").in_(("quick", "research")),
        Run.parent_run_id.is_not_distinct_from(value("reader_turn.previous_run_id")),
    )
    columns = (Run.id, Run.parent_run_id, value("reader_turn.question").label("question"))
    chain = select(*columns).where(Run.id == parent, *valid).cte("reader_ancestors", recursive=True)
    chain = chain.union(select(*columns).join(chain, Run.id == chain.c.parent_run_id).where(*valid))
    summary = func.json_extract(RunEvent.payload_json, "$.summary")
    kind = func.json_extract(RunEvent.payload_json, "$.kind")
    with db.session() as session:
        ancestors = session.execute(select(chain)).all()
        # Use only the reported result when matching a numeric value, not text
        # copied from a reply, plan or a sibling run's snapshot.
        findings: dict[str, str] = {}
        if values:
            findings = dict(
                session.execute(
                    select(RunEvent.run_id, func.group_concat(summary, " "))
                    .join(chain, chain.c.id == RunEvent.run_id)
                    .where(
                        RunEvent.event_type == "research.decision",
                        kind.in_(("finding", "conclusion")),
                    )
                    .group_by(RunEvent.run_id)
                ).all()
            )
    indexed = {
        r.id: EarlierTurn(r.id, r.question, r.parent_run_id, findings.get(r.id, ""))
        for r in ancestors
    }
    ordered = []
    seen = set()
    head: str | None = parent
    while head:
        item = indexed.get(head)
        if item is None or head in seen:
            raise ValidationFailedError("阅读问答的来源链无效")
        ordered.append(item)
        seen.add(head)
        head = item.parent
    if first and not (labels or names or values):
        return [ordered[-1]], None
    ranked = []
    for item in ordered:
        refs, terms, nums = _keys(item.question + " " + item.findings)
        if (
            (labels and not (labels & refs))
            or (names and not (names & terms))
            or (values and not (values & nums))
        ):
            continue
        score = (len(labels & refs), len(names & terms), len(values & nums))
        ranked.append((score, refs, item))
    if not ranked:
        return [], None
    if first:
        return [ranked[-1][2]], None
    best = max(score for score, _, _ in ranked)
    matches = [(refs, item) for score, refs, item in ranked if score == best]
    # A vague method/value may match two different experiments. Recent turns
    # are possible antecedents too, even though they already fit in the prompt.
    competing = [(refs, item.question) for refs, item in matches]
    for receipt in recent:
        refs, terms, nums = _keys(receipt["question"] + " " + receipt["conclusion"])
        if all(
            wanted <= got
            for wanted, got in zip((labels, names, values), (refs, terms, nums), strict=True)
        ):
            competing.append((refs, receipt["question"]))
    if (
        not labels
        and len(competing) > 1
        and (
            len({tuple(sorted(refs)) for refs, _ in competing}) > 1
            or (not any(refs for refs, _ in competing) and len({q for _, q in competing}) > 1)
        )
    ):
        options = list(dict.fromkeys(q for _, q in competing))
        return [], "之前有多处可能对应这次追问。请指明下列哪一处。 " + " / ".join(options[:3])
    return [item for _, item in matches[:2]], None

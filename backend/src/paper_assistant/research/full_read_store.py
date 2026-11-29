"""Transactional checkpoint persistence and explicit additional full-read grants."""

from __future__ import annotations

from sqlalchemy import func, select

from paper_assistant.agent.input_protocol import save_snapshot, snapshot_of
from paper_assistant.core.errors import ConflictError, NotFoundError
from paper_assistant.infra.models import (
    FullReadCheckpoint,
    Job,
    ProviderRequest,
    RequestBudget,
    Run,
)
from paper_assistant.jobs.publication import publication
from paper_assistant.jobs.service import to_run_summary
from paper_assistant.research.full_read import FULL_READ_LIMIT, ReadManifest, ReadState, coverage
from paper_assistant.schemas.common import Contract
from paper_assistant.schemas.evidence import EvidenceRef
from paper_assistant.schemas.research import ReadingCoverage


class ReadingProgress(Contract):
    run_id: str
    project_id: str
    paper_id: str
    document_version_id: str
    status: str
    can_continue: bool
    continuation_token: str | None
    coverage_details: ReadingCoverage


class ContinueReading(Contract):
    continuation_token: str


class ReadingTables(Contract):
    run_id: str
    project_id: str
    paper_id: str
    document_version_id: str
    evidence: list[EvidenceRef]


def reading_tables(database, documents, run_id):
    from collections import defaultdict

    from paper_assistant.research.full_read import source_hash
    from paper_assistant.research.table_sources import original_table_sources

    with database.session() as session:
        run = session.get(Run, run_id)
        checkpoint = session.get(FullReadCheckpoint, run_id)
        if not run or not checkpoint:
            raise NotFoundError("全文精读清单不可用")
        project, paper, version = (
            run.project_id,
            checkpoint.paper_id,
            checkpoint.document_version_id,
        )
        manifest = ReadManifest.model_validate_json(checkpoint.manifest_json)
        state = ReadState.model_validate_json(checkpoint.state_json)
    parsed = documents.get_parsed_document(paper, version)
    if source_hash(parsed) != manifest.source_hash:
        raise ConflictError("解析版本已变化，无法重建原表定位")
    covered = defaultdict(list)
    for batch in manifest.batches:
        if batch.batch_id in state.results:
            for span in batch.ranges:
                covered[span.block_id].append((span.start_char, span.end_char))
    refs = {}
    for ref in original_table_sources(documents, parsed, paper):
        if ref.table_locator and (
            ref.support_status == "unverified"
            or any(
                ref.start_char is not None
                and ref.end_char is not None
                and start <= ref.start_char < ref.end_char <= end
                for start, end in covered.get(ref.block_id, [])
            )
        ):
            refs[ref.evidence_id] = ref
    return ReadingTables(
        run_id=run_id,
        project_id=project,
        paper_id=paper,
        document_version_id=version,
        evidence=list(refs.values()),
    )


def install_checkpoint(session, run_id, paper_id, manifest, limit):
    row = session.get(FullReadCheckpoint, run_id)
    if row is not None:
        return
    state = ReadState()
    details = coverage(
        manifest, state, 0, limit, "no_sections" if not manifest.batches else "pending"
    )
    session.add(
        FullReadCheckpoint(
            run_id=run_id,
            paper_id=paper_id,
            document_version_id=manifest.document_version_id,
            manifest_json=manifest.model_dump_json(),
            state_json=state.model_dump_json(),
            coverage_json=details.model_dump_json(),
            generation=0,
        )
    )


def _used(session, run_id):
    return (
        session.scalar(
            select(func.count())
            .select_from(ProviderRequest)
            .where(ProviderRequest.run_id == run_id)
        )
        or 0
    )


def full_read_progress(session, run):
    row = session.get(FullReadCheckpoint, run.id)
    if row is None:
        return None
    details = ReadingCoverage.model_validate_json(row.coverage_json)
    details.calls_used = _used(session, run.id)
    if run.status == "cancelled":
        details.stop_reason = "cancelled"
    enabled = (
        bool(details.total_batches)
        and run.status in {"cancelled", "failed", "partial"}
        and (details.synthesis_status != "completed" or run.status in {"cancelled", "failed"})
    )
    return ReadingProgress(
        run_id=run.id,
        project_id=run.project_id,
        paper_id=row.paper_id,
        document_version_id=row.document_version_id,
        status=run.status,
        can_continue=enabled,
        continuation_token=f"{run.id}:{row.generation}" if enabled else None,
        coverage_details=details,
    )


class FullReadStore:
    def __init__(self, database, run_id, project_id):
        self.database, self.run_id, self.project_id = database, run_id, project_id
        self.generation = None

    def load(self):
        with self.database.session() as session:
            row = session.get(FullReadCheckpoint, self.run_id)
            run = session.get(Run, self.run_id)
            if row is None or not run or run.project_id != self.project_id:
                raise NotFoundError("全文精读清单不可用")
            self.generation = row.generation
            return (
                ReadManifest.model_validate_json(row.manifest_json),
                ReadState.model_validate_json(row.state_json),
                ReadingCoverage.model_validate_json(row.coverage_json).call_limit,
            )

    def calls_used(self):
        with self.database.session() as session:
            return _used(session, self.run_id)

    def usage(self):
        from dataclasses import asdict

        from paper_assistant.infra.request_ledger import BudgetLedger

        totals = BudgetLedger(self.database).totals(self.run_id, self.project_id)
        return {
            **asdict(totals),
            "llm_calls": totals.occupied,
            "requests_occupied": totals.occupied,
            "requests_returned": totals.returned,
            "requests_failed": totals.failed,
            "requests_unknown": totals.unknown + totals.reserved,
        }

    def save(self, state, details):
        with publication(self.database, run_id=self.run_id, project_id=self.project_id) as session:
            row = session.get(FullReadCheckpoint, self.run_id)
            if row is None or row.generation != self.generation:
                raise ConflictError("全文精读批次已切换")
            row.state_json = state.model_dump_json()
            row.coverage_json = details.model_dump_json()


def continue_reading(database, run_id, token):
    from paper_assistant.jobs.events import EventRepository

    with publication(database, run_id=run_id) as session:
        run = session.get(Run, run_id)
        row = session.get(FullReadCheckpoint, run_id)
        if run is None or row is None:
            raise NotFoundError("全文精读清单不可用")
        expected = f"{run_id}:{row.generation}"
        if token != expected:
            base, sep, number = token.rpartition(":")
            if base == run_id and sep and number.isdigit() and 0 <= int(number) < row.generation:
                return to_run_summary(run)
            raise ConflictError("请刷新全文精读进度")
        progress = full_read_progress(session, run)
        if not progress.can_continue:
            raise ConflictError("当前精读状态无需续读")
        details = progress.coverage_details
        allowance = session.get(RequestBudget, run_id)
        used = details.calls_used
        if allowance is None:
            if used:
                raise ConflictError("请求账本与进度不一致")
            allowance = RequestBudget(
                run_id=run_id, project_id=run.project_id, request_limit=details.call_limit
            )
            session.add(allowance)
        if details.synthesis_status != "completed" and (
            details.stop_reason == "call_budget" or allowance.request_limit - used <= 1
        ):
            allowance.request_limit = used + FULL_READ_LIMIT
        details.call_limit = allowance.request_limit
        row.generation += 1
        row.coverage_json = details.model_dump_json()
        accepted = snapshot_of(run)
        accepted["_reading_generation"] = row.generation
        # A synthesis committed immediately before cancellation needs final publication only.
        # A spent run ledger still admits zero dispatches on that replay.
        accepted["_reading_grant"] = max(1, min(FULL_READ_LIMIT, allowance.request_limit - used))
        save_snapshot(run, accepted)
        run.cancel_requested = False
        run.error_code = run.error_message = None
        run.status = "queued"
        job = session.scalar(select(Job).where(Job.run_id == run_id))
        job.status = "queued"
        job.lease_owner = job.lease_until = job.next_attempt_at = None
        job.last_error = None
        EventRepository(database).append_in_session(
            session,
            run_id,
            "run.queued",
            {
                "operation": "agent.run",
                "task_type": "deep_read",
                "reading_generation": row.generation,
                "calls_used": used,
                "call_limit": details.call_limit,
            },
        )
        session.flush()
        return to_run_summary(run)

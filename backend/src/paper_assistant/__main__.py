"""Command line entry point.

    python -m paper_assistant worker            # run the durable worker loop
    python -m paper_assistant worker --once     # process at most one job and exit

``--demo`` additionally registers the ``diagnostics.echo`` operation, which only
emits real persisted progress events. It never fabricates research results and is
used to smoke-test the queue end to end.
"""

from __future__ import annotations

import argparse
import sys

from paper_assistant.agent.planner import DeterministicPlanner, ModelPlanner, Planner
from paper_assistant.agent.runner import AgentRunner
from paper_assistant.agent.worker_handler import AGENT_OPERATION, make_agent_handler
from paper_assistant.application import ApplicationRuntime, build_application_runtime
from paper_assistant.core.config import Settings
from paper_assistant.core.logging import configure_logging, get_logger
from paper_assistant.documents.ingest import INGEST_OPERATION, make_ingest_handler
from paper_assistant.infra.database import Database
from paper_assistant.jobs.events import EventRepository
from paper_assistant.retrieval.index_job import INDEX_BUILD_OPERATION, make_index_handler
from paper_assistant.worker import JobContext, JobOutcome, Worker

logger = get_logger(__name__)


def demo_echo_handler(ctx: JobContext) -> JobOutcome:
    """Emit persisted progress events; harmless and clearly labelled."""
    ctx.emit("step.started", {"step_id": "echo", "message": "diagnostics.echo started"})
    ctx.ensure_not_cancelled()
    ctx.ensure_lease()
    ctx.emit("step.progress", {"step_id": "echo", "message": "diagnostics.echo half way"})
    ctx.ensure_not_cancelled()
    message = str(ctx.payload.get("message", ""))
    return JobOutcome(
        status="succeeded",
        output_refs={"diagnostic_echo": message},
        usage={"llm_calls": 0},
        message="diagnostics.echo finished",
    )


def build_worker(settings: Settings, *, demo: bool = False, worker_id: str | None = None,
                 runtime: ApplicationRuntime | None = None) -> Worker:
    runtime = runtime or build_application_runtime(settings)
    database = runtime.database
    llm = runtime.llm
    worker = Worker(database, settings, worker_id=worker_id)
    worker.register(INGEST_OPERATION, make_ingest_handler(runtime.documents, citations=runtime.citations))
    worker.register(INDEX_BUILD_OPERATION, make_index_handler(runtime.index, database))
    if runtime.citations is not None:
        from paper_assistant.citations.jobs import (
            CITATION_EXTRACT_OPERATION,
            CITATION_LOCATE_OPERATION,
            make_citation_handler,
            make_location_handler,
        )
        worker.register(CITATION_EXTRACT_OPERATION, make_citation_handler(runtime.citations))
        worker.register(CITATION_LOCATE_OPERATION, make_location_handler(runtime.citations))

    planner: Planner = (
        ModelPlanner(provider=llm, max_steps=settings.max_plan_steps)
        if llm is not None
        else DeterministicPlanner(steps=[], goal="no planner available")
    )
    from paper_assistant.agent.delivery_recipes import DeliveryRecipePlanner
    planner = DeliveryRecipePlanner(planner, settings.max_plan_steps, settings.llm_max_calls)
    from paper_assistant.agent.citation_recipes import CitationRecipePlanner
    planner = CitationRecipePlanner(planner)
    agent_runner = AgentRunner(
        database,
        settings,
        registry=runtime.registry,
        planner=planner,
        provider=llm,
        retrieval=runtime.retrieval,
        documents=runtime.documents,
        capabilities=set(runtime.capabilities),
        events=EventRepository(database),
        store=runtime.store,
    )
    worker.register(AGENT_OPERATION, make_agent_handler(agent_runner))

    if demo:
        worker.register("diagnostics.echo", demo_echo_handler)
        worker.register("demo", demo_echo_handler)
    from paper_assistant.documents.ocr_job import OCRJobHandler
    from paper_assistant.documents.ocr_publish import OCRExportPublisher

    worker.register("document.ocr", OCRJobHandler(
        database=database, documents=runtime.documents, store=runtime.store,
        publisher=OCRExportPublisher(database=database, store=runtime.store,
                                     documents=runtime.documents)))
    return worker


def _cmd_worker(args: argparse.Namespace) -> int:
    settings = Settings()
    configure_logging(settings.log_level)
    worker = build_worker(settings, demo=args.demo, worker_id=args.worker_id)
    if args.once:
        executed = worker.run_once()
        logger.info("worker_once", extra={"event_type": "worker.once", "job_id": None})
        return 0 if executed else 1 if args.fail_when_idle else 0
    try:
        worker.run_forever(poll_interval=args.poll_interval)
    except KeyboardInterrupt:  # pragma: no cover - interactive
        worker.stop()
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    settings = Settings()
    settings.ensure_directories()
    database = Database.from_settings(settings)
    try:
        database.ping()
    finally:
        database.dispose()
    print(f"ok: database reachable at {settings.resolved_database_url}")
    return 0


def _cmd_citations_backfill(args: argparse.Namespace) -> int:
    from paper_assistant.citations.backfill import backfill_page
    from paper_assistant.citations.service import CitationService
    from paper_assistant.core.errors import AppError, ValidationFailedError
    from paper_assistant.documents.service import DocumentService
    from paper_assistant.infra.artifact_registry import SqlArtifactRegistry
    from paper_assistant.infra.storage import ArtifactStore
    from paper_assistant.jobs.service import JobService

    settings = Settings()
    database = Database.from_settings(settings)
    try:
        if not settings.citation_nav_enabled:
            raise ValidationFailedError("citation navigation is disabled")
        store = ArtifactStore(settings.paths, SqlArtifactRegistry(database))
        jobs = JobService(database, settings)
        documents = DocumentService(database, settings, store, jobs=jobs)
        service = CitationService(database, settings, store, documents)
        result = backfill_page(service, jobs, args.project_id, dry_run=not args.submit,
            all_versions=args.all_versions, limit=args.limit, cursor=args.cursor,
            force=args.force, retry_failed=args.retry_failed)
        print(result.model_dump_json(indent=2))
        return 2 if any(item.action == "error" for item in result.items) else 0
    except AppError as exc:
        import json
        print(json.dumps({"error": {"code": exc.code.value, "message": exc.message}}), file=sys.stderr)
        return 2
    finally:
        database.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="paper-assistant", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    worker_parser = subparsers.add_parser("worker", help="run the durable job worker")
    worker_parser.add_argument("--once", action="store_true", help="process at most one job")
    worker_parser.add_argument(
        "--fail-when-idle",
        action="store_true",
        help="with --once, exit non-zero when the queue is empty",
    )
    worker_parser.add_argument("--demo", action="store_true", help="register diagnostics.echo")
    worker_parser.add_argument("--worker-id", default=None)
    worker_parser.add_argument("--poll-interval", type=float, default=0.5)
    worker_parser.set_defaults(func=_cmd_worker)

    check_parser = subparsers.add_parser("check", help="verify database connectivity")
    check_parser.set_defaults(func=_cmd_check)

    backfill_parser = subparsers.add_parser("citations-backfill", help="preview or queue old-paper citations")
    backfill_parser.add_argument("--project-id", required=True)
    backfill_parser.add_argument("--limit", type=int, default=50, help="one page, at most 100 versions")
    backfill_parser.add_argument("--cursor", default=None, help="next_cursor from the previous page")
    backfill_parser.add_argument("--all-versions", action="store_true", help="include older readable versions")
    backfill_parser.add_argument("--force", action="store_true", help="rebuild even current snapshots")
    backfill_parser.add_argument("--retry-failed", action="store_true", help="explicitly replace failed/cancelled jobs")
    mode = backfill_parser.add_mutually_exclusive_group()
    mode.add_argument("--submit", action="store_true", help="queue durable jobs; default only previews")
    mode.add_argument("--dry-run", dest="submit", action="store_false")
    backfill_parser.set_defaults(func=_cmd_citations_backfill, submit=False)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())

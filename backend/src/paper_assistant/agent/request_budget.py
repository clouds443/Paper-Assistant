"""Agent scopes and the durable provider observer; no provider I/O here."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict

from paper_assistant.infra.request_ledger import (
    BudgetExceeded,
    BudgetLedger,
    Phase,
    RequestScope,
    RequestSource,
    TokenUsage,
)
from paper_assistant.providers.request_budget import (
    RequestAccountingError,
    RequestBudgetExceeded,
    RequestMetadata,
    RequestOutcome,
    request_budget_scope,
    supports_request_budget,
)


class RequestHistoryUnavailable(RequestAccountingError):
    code = "REQUEST_HISTORY_UNAVAILABLE"


class DurableRequestObserver:
    def __init__(self, ledger: BudgetLedger, scope: RequestScope, *, history_available: bool,
                 uncapped_reader_eval: bool = False) -> None:
        self.ledger = ledger
        self.scope = scope
        self.history_available = history_available
        self.uncapped_reader_eval = uncapped_reader_eval

    def reserve(self, request_id: str, metadata: RequestMetadata) -> None:
        if not self.history_available:
            raise RequestHistoryUnavailable("prior request history is unavailable; new requests denied")
        try:
            self.ledger.reserve(
                self.scope, request_id=request_id, provider=metadata.provider,
                model=metadata.model, endpoint_hostname=metadata.endpoint_host, source=metadata.source,
                uncapped_reader_eval=self.uncapped_reader_eval,
            )
        except BudgetExceeded:
            raise RequestBudgetExceeded("durable request budget exhausted") from None
        except Exception:
            raise RequestAccountingError("request reservation could not be persisted") from None

    def finish(self, request_id: str, outcome: RequestOutcome) -> None:
        try:
            self.ledger.finish(
                self.scope, request_id, outcome=outcome.status,
                usage=TokenUsage(**asdict(outcome.usage)), status_code=outcome.http_status,
            )
        except Exception:
            raise RequestAccountingError("request outcome could not be persisted") from None


@contextmanager
def agent_request_scope(
    ledger: BudgetLedger | None, scope: RequestScope, *, history_available: bool = True,
    step_limit: int | None = None, provider: object | None = None, uncapped_reader_eval: bool = False,
) -> Iterator[None]:
    if ledger is None:
        yield
        return
    if provider is not None and not supports_request_budget(provider):
        raise RequestAccountingError("provider does not support request accounting")
    if history_available and scope.phase == "step":
        try:
            limits = ledger.limits(scope)
            if limits.step_limit is None:
                ledger.declare(scope, run_limit=limits.run_limit, step_limit=step_limit)
        except Exception:
            raise RequestAccountingError("step budget could not be persisted") from None
    with request_budget_scope(observer=DurableRequestObserver(
        ledger, scope, history_available=history_available, uncapped_reader_eval=uncapped_reader_eval,
    )):
        yield


def request_usage(ledger: BudgetLedger, scope: RequestScope) -> dict[str, int]:
    """One authoritative snapshot. A step snapshot covers only its durable attempt."""
    step_id = scope.step_id if scope.phase == "step" else None
    step_attempt = scope.step_attempt if scope.phase == "step" else None
    totals = ledger.totals(scope.run_id, scope.project_id,
                           step_id=step_id, step_attempt=step_attempt)
    usage = {"accounting_version": 1, **asdict(totals),
             "llm_calls": totals.occupied, "request_attempts": totals.occupied}
    sources: tuple[RequestSource, ...] = ("http", "fake")
    for source in sources:
        usage[f"{source}_requests"] = ledger.totals(
            scope.run_id, scope.project_id, source=source,
            step_id=step_id, step_attempt=step_attempt,
        ).occupied
    if scope.phase == "planner":
        phases: tuple[Phase, ...] = ("planner", "step")
        for phase in phases:
            usage[f"{phase}_requests"] = ledger.totals(
                scope.run_id, scope.project_id, phase=phase,
            ).occupied
    return usage

"""Committed, conservative admission for each physical provider request.

Only a successful *new* ``reserve`` grants permission to dispatch. Reusing an
identity always raises, even after a crash or completed response. No slot is ever
refunded. SQLite's write lock covers admission only, never provider I/O.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal, cast

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from paper_assistant.infra.database import Database
from paper_assistant.infra.models import ProviderRequest, RequestBudget, Run, StepRequestBudget

Phase = Literal["planner", "step"]
Outcome = Literal["reserved", "returned", "failed", "unknown"]
FinalOutcome = Literal["returned", "failed", "unknown"]
RequestSource = Literal["http", "fake"]


class BudgetError(RuntimeError):
    """Base for ledger admission/consistency errors; safe static messages only."""


class BudgetExceeded(BudgetError):
    pass


class BudgetLimitConflict(BudgetError):
    pass


class BudgetOwnershipError(BudgetError):
    pass


class BudgetNotDeclared(BudgetError):
    pass


class RequestIdentityConflict(BudgetError):
    pass


class FinalizationConflict(BudgetError):
    pass


def _integer(value: int, field: str, *, minimum: int = 0) -> None:
    if type(value) is not int or value < minimum or value > 2**63 - 1:
        raise ValueError(f"{field} must be a bounded nonnegative integer")


def _identifier(value: str, field: str, maximum: int, *, model: bool = False) -> None:
    pattern = r"[A-Za-z0-9_.:/-]+" if model else r"[A-Za-z0-9_.:-]+"
    if not isinstance(value, str) or len(value) > maximum or not re.fullmatch(pattern, value):
        raise ValueError(f"invalid {field}")


def _budget_metadata(run: Run) -> dict[str, object]:
    # Old allowances were wholly independent of this optional metadata.
    # Unrecognized historical content grants no exemption.
    try:
        value = json.loads(run.budget_json or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class RequestScope:
    run_id: str
    project_id: str
    phase: Phase
    step_id: str | None = None
    step_attempt: int | None = None

    def __post_init__(self) -> None:
        _identifier(self.run_id, "run_id", 36)
        _identifier(self.project_id, "project_id", 36)
        if self.phase == "planner":
            if self.step_id is not None or self.step_attempt is not None:
                raise ValueError("planner scope cannot have a step or attempt")
        elif self.phase == "step":
            if self.step_id is None or self.step_attempt is None:
                raise ValueError("step scope requires step_id and step_attempt")
            _identifier(self.step_id, "step_id", 32)
            _integer(self.step_attempt, "step_attempt", minimum=1)
        else:
            raise ValueError("invalid phase")


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None

    def __post_init__(self) -> None:
        for field in ("input_tokens", "output_tokens", "total_tokens"):
            value = getattr(self, field)
            if value is not None:
                _integer(value, field)
        if self.total_tokens is None and self.input_tokens is not None and self.output_tokens is not None:
            total = self.input_tokens + self.output_tokens
            _integer(total, "total_tokens")
            object.__setattr__(self, "total_tokens", total)


@dataclass(frozen=True)
class BudgetLimits:
    """Frozen numeric allowances and the run's eligibility for an uncapped evaluation.

    An admission skips the numeric checks only when its current worker also opts in.
    """

    run_limit: int
    step_limit: int | None = None
    uncapped_reader_eval: bool = False


@dataclass(frozen=True)
class RequestRecord:
    request_id: str
    scope: RequestScope
    seq: int
    provider: str
    model: str
    endpoint_hostname: str | None
    source: RequestSource
    outcome: Outcome
    usage: TokenUsage
    status_code: int | None


@dataclass(frozen=True)
class UsageTotals:
    occupied: int = 0
    reserved: int = 0
    returned: int = 0
    failed: int = 0
    unknown: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    input_tokens_known_requests: int = 0
    output_tokens_known_requests: int = 0
    total_tokens_known_requests: int = 0


def _hostname(value: str | None) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not value or len(value) > 253:
        raise ValueError("invalid endpoint hostname")
    try:
        ipaddress.ip_address(value)
        return
    except ValueError:
        pass
    if not all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in value.removesuffix(".").split(".")
    ):
        raise ValueError("endpoint_hostname must contain only a hostname")


class BudgetLedger:
    def __init__(self, database: Database) -> None:
        if database.engine.dialect.name != "sqlite":
            raise ValueError("request ledger requires SQLite admission semantics")
        self._database = database

    @contextmanager
    def _write(self) -> Iterator[Session]:
        with self._database.session() as session:
            # Acquire the SQLite reserved write lock BEFORE reading counters or caps.
            # Separate engines/processes serialize here; commit occurs before return.
            session.execute(text("BEGIN IMMEDIATE"))
            yield session

    @staticmethod
    def _owner(session: Session, run_id: str, project_id: str) -> Run:
        run = session.get(Run, run_id)
        if run is None or run.project_id != project_id:
            raise BudgetOwnershipError("run does not belong to the project")
        return run

    @staticmethod
    def _limits(session: Session, scope: RequestScope, owner: Run) -> BudgetLimits:
        run = session.get(RequestBudget, scope.run_id)
        if run is None:
            raise BudgetNotDeclared("run budget is not declared")
        step = (
            session.get(StepRequestBudget, (scope.run_id, scope.step_id))
            if scope.step_id is not None else None
        )
        policy = _budget_metadata(owner).get("request_count_policy")
        return BudgetLimits(run.request_limit, step.request_limit if step is not None else None,
                            policy == "reader_eval_uncapped" and owner.task_type == "research.question")

    def limits(self, scope: RequestScope) -> BudgetLimits:
        """Read canonical caps; an undeclared step has ``step_limit=None``."""
        with self._database.session() as session:
            owner = self._owner(session, scope.run_id, scope.project_id)
            return self._limits(session, scope, owner)

    def declare(
        self, scope: RequestScope, *, run_limit: int, step_limit: int | None = None,
        uncapped_reader_eval: bool = False,
    ) -> BudgetLimits:
        """Persist exact original caps. Later cap changes (higher OR lower) fail."""
        _integer(run_limit, "run_limit")
        if scope.phase == "step":
            if step_limit is None:
                raise ValueError("step scope requires step_limit")
            _integer(step_limit, "step_limit")
        elif step_limit is not None:
            raise ValueError("planner scope cannot declare step_limit")
        with self._write() as session:
            owner = self._owner(session, scope.run_id, scope.project_id)
            run = session.get(RequestBudget, scope.run_id)
            if run is None:
                if uncapped_reader_eval and (scope.phase != "planner" or owner.task_type != "research.question"):
                    raise BudgetLimitConflict("evaluation policy requires a reader research run declaration")
                # Freeze the worker decision with the canonical allowance in one
                # transaction. An earlier submitted budget cannot opt a run in.
                metadata = _budget_metadata(owner)
                if uncapped_reader_eval or "request_count_policy" in metadata:
                    if uncapped_reader_eval:
                        metadata["request_count_policy"] = "reader_eval_uncapped"
                    else:
                        del metadata["request_count_policy"]
                    owner.budget_json = json.dumps(metadata, ensure_ascii=False, sort_keys=True)
                session.add(RequestBudget(
                    run_id=scope.run_id, project_id=scope.project_id, request_limit=run_limit,
                ))
                session.flush()
            elif run.request_limit != run_limit:
                raise BudgetLimitConflict("run limit differs from canonical declaration")
            elif (scope.phase == "planner"
                  and self._limits(session, scope, owner).uncapped_reader_eval != uncapped_reader_eval):
                raise BudgetLimitConflict("run policy differs from canonical declaration")
            if scope.step_id is not None:
                step = session.get(StepRequestBudget, (scope.run_id, scope.step_id))
                if step is None:
                    assert step_limit is not None
                    session.add(StepRequestBudget(
                        run_id=scope.run_id, step_id=scope.step_id, request_limit=step_limit,
                    ))
                elif step.request_limit != step_limit:
                    raise BudgetLimitConflict("step limit differs from canonical declaration")
            session.flush()
            return self._limits(session, scope, owner)

    def reserve(
        self, scope: RequestScope, *, request_id: str, provider: str, model: str,
        endpoint_hostname: str | None = None, source: RequestSource = "http",
        uncapped_reader_eval: bool = False,
    ) -> RequestRecord:
        """Commit one slot, or raise without granting a dispatch permit.

        The caller must use a fresh identity for each physical retry. A repeated
        identity raises regardless of the original outcome or available quota.
        """
        _identifier(request_id, "request_id", 128)
        _identifier(provider, "provider", 64)
        _identifier(model, "model", 200, model=True)
        _hostname(endpoint_hostname)
        if source not in ("http", "fake"):
            raise ValueError("invalid request source")
        with self._write() as session:
            owner = self._owner(session, scope.run_id, scope.project_id)
            if session.get(ProviderRequest, request_id) is not None:
                raise RequestIdentityConflict("request identity has already been reserved")
            caps = self._limits(session, scope, owner)
            enforce_limits = not (uncapped_reader_eval and caps.uncapped_reader_eval)
            if scope.phase == "step" and caps.step_limit is None:
                raise BudgetNotDeclared("step budget is not declared")
            count = session.scalar(select(func.count()).select_from(ProviderRequest).where(
                ProviderRequest.run_id == scope.run_id,
            )) or 0
            if enforce_limits and count >= caps.run_limit:
                raise BudgetExceeded("run request budget exhausted")
            if enforce_limits and scope.step_id is not None:
                step_count = session.scalar(select(func.count()).select_from(ProviderRequest).where(
                    ProviderRequest.run_id == scope.run_id, ProviderRequest.step_id == scope.step_id,
                )) or 0
                if caps.step_limit is not None and step_count >= caps.step_limit:
                    raise BudgetExceeded("step request budget exhausted")
            row = ProviderRequest(
                request_id=request_id, run_id=scope.run_id, project_id=scope.project_id,
                phase=scope.phase, step_id=scope.step_id, step_attempt=scope.step_attempt,
                seq=count + 1, provider=provider, model=model, endpoint_hostname=endpoint_hostname,
                source=source, outcome="reserved",
            )
            session.add(row)
            session.flush()
            return self._record(row)

    def finish(
        self, scope: RequestScope, request_id: str, *, outcome: FinalOutcome,
        usage: TokenUsage | None = None, status_code: int | None = None,
    ) -> RequestRecord:
        """Finalize idempotently; unknown may reconcile to returned/failed.

        A known returned/failed outcome cannot change. Known usage and status
        cannot be overwritten by conflicting values or erased by missing values.
        """
        if outcome not in ("returned", "failed", "unknown"):
            raise ValueError("invalid final outcome")
        if status_code is not None:
            _integer(status_code, "status_code", minimum=100)
            if status_code > 599:
                raise ValueError("invalid HTTP status code")
        with self._write() as session:
            self._owner(session, scope.run_id, scope.project_id)
            row = session.get(ProviderRequest, request_id)
            if row is None or self._record(row).scope != scope:
                raise RequestIdentityConflict("request identity does not match the scope")
            if row.outcome not in ("reserved", "unknown", outcome):
                raise FinalizationConflict("known request outcome cannot change")
            merged: dict[str, int | None] = {}
            incoming = usage or TokenUsage()
            for field in ("input_tokens", "output_tokens", "total_tokens"):
                old, new = getattr(row, field), getattr(incoming, field)
                if old is not None and new is not None and old != new:
                    raise FinalizationConflict("known request usage cannot change")
                merged[field] = old if old is not None else new
            if row.status_code is not None and status_code is not None and row.status_code != status_code:
                raise FinalizationConflict("known HTTP status cannot change")
            known = TokenUsage(**merged)
            row.input_tokens, row.output_tokens, row.total_tokens = (
                known.input_tokens, known.output_tokens, known.total_tokens,
            )
            row.status_code = row.status_code if row.status_code is not None else status_code
            row.outcome = outcome
            session.flush()
            return self._record(row)

    def totals(
        self, run_id: str, project_id: str, *, phase: Phase | None = None,
        step_id: str | None = None, step_attempt: int | None = None,
        source: RequestSource | None = None,
    ) -> UsageTotals:
        if phase is not None and phase not in ("planner", "step"):
            raise ValueError("invalid phase")
        if step_id is not None:
            _identifier(step_id, "step_id", 32)
            if phase == "planner":
                raise ValueError("planner totals cannot filter a step")
        if step_attempt is not None:
            _integer(step_attempt, "step_attempt", minimum=1)
            if step_id is None:
                raise ValueError("attempt totals require a step")
        if source is not None and source not in ("http", "fake"):
            raise ValueError("invalid request source")
        with self._database.session() as session:
            self._owner(session, run_id, project_id)
            query = select(ProviderRequest).where(ProviderRequest.run_id == run_id)
            if phase is not None:
                query = query.where(ProviderRequest.phase == phase)
            if step_id is not None:
                query = query.where(ProviderRequest.step_id == step_id)
            if step_attempt is not None:
                query = query.where(ProviderRequest.step_attempt == step_attempt)
            if source is not None:
                query = query.where(ProviderRequest.source == source)
            rows = session.scalars(query).all()
            return UsageTotals(
                occupied=len(rows), reserved=sum(row.outcome == "reserved" for row in rows),
                returned=sum(row.outcome == "returned" for row in rows),
                failed=sum(row.outcome == "failed" for row in rows),
                unknown=sum(row.outcome == "unknown" for row in rows),
                input_tokens=sum(row.input_tokens or 0 for row in rows),
                output_tokens=sum(row.output_tokens or 0 for row in rows),
                total_tokens=sum(row.total_tokens or 0 for row in rows),
                input_tokens_known_requests=sum(row.input_tokens is not None for row in rows),
                output_tokens_known_requests=sum(row.output_tokens is not None for row in rows),
                total_tokens_known_requests=sum(row.total_tokens is not None for row in rows),
            )

    @staticmethod
    def _record(row: ProviderRequest) -> RequestRecord:
        return RequestRecord(
            request_id=row.request_id,
            scope=RequestScope(
                row.run_id, row.project_id, cast(Phase, row.phase), row.step_id, row.step_attempt,
            ),
            seq=row.seq, provider=row.provider, model=row.model,
            endpoint_hostname=row.endpoint_hostname, source=cast(RequestSource, row.source),
            outcome=cast(Outcome, row.outcome),
            usage=TokenUsage(row.input_tokens, row.output_tokens, row.total_tokens),
            status_code=row.status_code,
        )

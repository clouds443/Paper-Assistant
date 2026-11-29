"""Context-local accounting at physical provider dispatch boundaries.

Observers may persist reservations, but never hold a transaction over dispatch.
An unfinished reservation remains occupied and unknown; it is never a permit
that can be reused for another request. Token fields are independently known.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import RLock
from typing import Literal, Protocol
from uuid import uuid4

from paper_assistant.jobs.execution_guard import check_execution
from paper_assistant.providers.protocols import ProviderError


class RequestBudgetExceeded(ProviderError):
    code = "REQUEST_BUDGET_EXHAUSTED"


class RequestAccountingError(ProviderError):
    code = "REQUEST_ACCOUNTING_FAILED"


@dataclass(frozen=True)
class RequestMetadata:
    provider: str
    model: str
    endpoint_host: str | None
    source: Literal["http", "fake"]


@dataclass(frozen=True)
class RequestUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True)
class RequestOutcome:
    status: Literal["returned", "failed", "unknown"]
    usage: RequestUsage = field(default_factory=RequestUsage)
    http_status: int | None = None


class RequestObserver(Protocol):
    def reserve(self, request_id: str, metadata: RequestMetadata) -> None: ...

    def finish(self, request_id: str, outcome: RequestOutcome) -> None: ...


@dataclass(frozen=True)
class RequestStats:
    occupied: int
    returned: int
    failed: int
    unknown: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    input_tokens_known_requests: int
    output_tokens_known_requests: int
    total_tokens_known_requests: int


_lock = RLock()
_scopes: ContextVar[tuple[RequestBudgetScope, ...]] = ContextVar(
    "request_budget_scopes", default=()
)


class RequestBudgetScope:
    def __init__(self, observer: RequestObserver | None, max_requests: int | None) -> None:
        self.observer = observer
        self.max_requests = max_requests
        self._attempts: dict[str, RequestOutcome | None] = {}

    def snapshot(self) -> RequestStats:
        with _lock:
            outcomes = list(self._attempts.values())
        return RequestStats(
            occupied=len(outcomes),
            returned=sum(o is not None and o.status == "returned" for o in outcomes),
            failed=sum(o is not None and o.status == "failed" for o in outcomes),
            unknown=sum(o is None or o.status == "unknown" for o in outcomes),
            input_tokens=sum(o.usage.input_tokens or 0 for o in outcomes if o is not None),
            output_tokens=sum(o.usage.output_tokens or 0 for o in outcomes if o is not None),
            total_tokens=sum(o.usage.total_tokens or 0 for o in outcomes if o is not None),
            input_tokens_known_requests=sum(
                o is not None and o.usage.input_tokens is not None for o in outcomes
            ),
            output_tokens_known_requests=sum(
                o is not None and o.usage.output_tokens is not None for o in outcomes
            ),
            total_tokens_known_requests=sum(
                o is not None and o.usage.total_tokens is not None for o in outcomes
            ),
        )


@contextmanager
def request_budget_scope(
    *, observer: RequestObserver | None = None, max_requests: int | None = None
) -> Iterator[RequestBudgetScope]:
    if max_requests is not None and (type(max_requests) is not int or max_requests < 0):
        raise ValueError("max_requests must be a nonnegative integer")
    scope = RequestBudgetScope(observer, max_requests)
    token = _scopes.set((*_scopes.get(), scope))
    try:
        yield scope
    finally:
        _scopes.reset(token)


class RequestAttempt:
    def __init__(
        self,
        request_id: str,
        scopes: tuple[RequestBudgetScope, ...],
        observers: list[RequestObserver],
    ) -> None:
        self.request_id = request_id
        self._scopes = scopes
        self._observers = observers
        self._finished = False

    def finish(self, outcome: RequestOutcome) -> None:
        with _lock:
            if self._finished:
                return
            self._finished = True
            for scope in self._scopes:
                scope._attempts[self.request_id] = RequestOutcome(
                    status="unknown", usage=outcome.usage, http_status=outcome.http_status
                )
            try:
                for observer in self._observers:
                    observer.finish(self.request_id, outcome)
            except Exception as exc:
                # No second finish/send can reuse this reservation. Local stats
                # also remain unknown if the durable outcome could not commit.
                raise RequestAccountingError("request outcome could not be recorded") from exc
            for scope in self._scopes:
                scope._attempts[self.request_id] = outcome
        # Accounting always completes, even if ownership/cancellation changed
        # while the request was in flight. Only subsequent execution is denied.
        check_execution()


def begin_request(metadata: RequestMetadata) -> RequestAttempt:
    check_execution()
    scopes = _scopes.get()
    request_id = str(uuid4())
    observers: list[RequestObserver] = []
    with _lock:
        # Check every local cap BEFORE reserving persistently. This lock covers
        # shared scopes inherited by concurrent tasks/threads, never network I/O.
        for scope in scopes:
            if scope.max_requests is not None and len(scope._attempts) >= scope.max_requests:
                raise RequestBudgetExceeded("provider request budget exhausted")
        for scope in scopes:
            if scope.observer is not None and all(scope.observer is not o for o in observers):
                try:
                    scope.observer.reserve(request_id, metadata)
                except ProviderError:
                    raise
                except Exception as exc:
                    raise RequestAccountingError(
                        "request reservation could not be recorded"
                    ) from exc
                observers.append(scope.observer)
        for scope in scopes:
            scope._attempts[request_id] = None
    # A durable reservation can race with cancellation/takeover. Keep any
    # occupied reservation, but recheck before returning permission to dispatch.
    check_execution()
    return RequestAttempt(request_id, scopes, observers)


def supports_request_budget(provider: object) -> bool:
    return getattr(provider, "supports_request_budget", False) is True

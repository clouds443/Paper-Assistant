"""Durable dispatch admission: real SQLite transactions, no provider mocks."""

from __future__ import annotations

import importlib
import importlib.util
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from sqlalchemy.exc import IntegrityError

from paper_assistant.infra.database import Database
from paper_assistant.infra.models import Project, Run


def api():  # type: ignore[no-untyped-def]
    name = "paper_assistant.infra.request_ledger"
    assert importlib.util.find_spec(name) is not None, "durable request ledger is missing"
    return importlib.import_module(name)


def test_public_api_exists() -> None:
    assert api().BudgetLedger is not None


@pytest.fixture
def scope(database: Database, project_id: str):  # type: ignore[no-untyped-def]
    with database.session() as session:
        run = Run(project_id=project_id, task_type="agent.run", operation="agent.run")
        session.add(run)
        session.flush()
        run_id = run.id
    return api().RequestScope(run_id, project_id, "step", "read", 1)


def reserve(ledger, scope, request_id: str):  # type: ignore[no-untyped-def]
    return ledger.reserve(
        scope, request_id=request_id, provider="deepseek", model="deepseek-chat",
        endpoint_hostname="api.deepseek.com",
    )


def test_run_boundary_counts_planner_failed_unknown_and_reserved(database, scope) -> None:
    module = api()
    ledger = module.BudgetLedger(database)
    ledger.declare(scope, run_limit=4, step_limit=4)
    planner = replace(scope, phase="planner", step_id=None, step_attempt=None)
    ledger.declare(planner, run_limit=4)
    reserve(ledger, planner, "plan")
    ledger.finish(planner, "plan", outcome="returned", usage=module.TokenUsage(9, 3))
    reserve(ledger, scope, "failed")
    ledger.finish(scope, "failed", outcome="failed")
    reserve(ledger, scope, "unknown")
    ledger.finish(scope, "unknown", outcome="unknown")
    reserve(ledger, scope, "crashed")
    with pytest.raises(module.BudgetExceeded, match="run"):
        reserve(ledger, scope, "forbidden")
    total = ledger.totals(scope.run_id, scope.project_id)
    assert (total.occupied, total.returned, total.failed, total.unknown, total.reserved) == (
        4, 1, 1, 1, 1,
    )
    assert (total.input_tokens, total.output_tokens) == (9, 3)
    assert ledger.totals(scope.run_id, scope.project_id, phase="planner").occupied == 1
    assert ledger.totals(scope.run_id, scope.project_id, step_id="read").occupied == 3


def test_restart_keeps_step_allowance_across_attempts_and_crash_windows(database, scope) -> None:
    module = api()
    ledger = module.BudgetLedger(database)
    ledger.declare(scope, run_limit=9, step_limit=2)
    first = reserve(ledger, scope, "before-dispatch-crash")
    assert first.seq == 1
    # A separately constructed engine observes the committed reservation immediately.
    restarted = Database(database.url)
    try:
        resumed = module.BudgetLedger(restarted)
        with pytest.raises(module.RequestIdentityConflict):
            reserve(resumed, scope, "before-dispatch-crash")
        attempt2 = replace(scope, step_attempt=2)
        resumed.declare(attempt2, run_limit=9, step_limit=2)
        second = reserve(resumed, attempt2, "response-before-finalize-crash")
        assert second.seq == 2
        with pytest.raises(module.RequestIdentityConflict):
            reserve(resumed, attempt2, second.request_id)
        with pytest.raises(module.BudgetExceeded, match="step"):
            reserve(resumed, replace(scope, step_attempt=3), "third-physical-request")
        total = resumed.totals(scope.run_id, scope.project_id, step_id="read")
        assert total.occupied == total.reserved == 2
    finally:
        restarted.dispose()


def test_declared_zero_caps_survive_restart_and_cannot_change(database, scope) -> None:
    module = api()
    ledger = module.BudgetLedger(database)
    assert ledger.declare(scope, run_limit=0, step_limit=0) == module.BudgetLimits(0, 0)
    restarted = Database(database.url)
    try:
        ledger = module.BudgetLedger(restarted)
        assert ledger.limits(scope) == module.BudgetLimits(0, 0)
        for run_limit, step_limit in [(1, 0), (0, 1)]:
            with pytest.raises(module.BudgetLimitConflict):
                ledger.declare(scope, run_limit=run_limit, step_limit=step_limit)
        with pytest.raises(module.BudgetExceeded):
            reserve(ledger, scope, "not-dispatched")
        assert ledger.totals(scope.run_id, scope.project_id).occupied == 0
    finally:
        restarted.dispose()


@pytest.mark.parametrize("outcome", ["reserved", "returned", "failed", "unknown"])
def test_every_outcome_retains_run_quota_across_restart(database, scope, outcome):
    module = api()
    ledger = module.BudgetLedger(database)
    ledger.declare(scope, run_limit=1, step_limit=2)
    reserve(ledger, scope, "physical-attempt")
    if outcome != "reserved":
        ledger.finish(scope, "physical-attempt", outcome=outcome)
    restarted = Database(database.url)
    try:
        ledger = module.BudgetLedger(restarted)
        ledger.declare(scope, run_limit=1, step_limit=2)
        with pytest.raises(module.RequestIdentityConflict):
            reserve(ledger, scope, "physical-attempt")
        with pytest.raises(module.BudgetExceeded, match="run"):
            reserve(ledger, scope, "fresh-physical-attempt")
        totals = ledger.totals(scope.run_id, scope.project_id)
        assert totals.occupied == 1
        assert getattr(totals, outcome) == 1
    finally:
        restarted.dispose()


def test_step_zero_persists_without_any_request_and_other_steps_have_own_caps(database, scope):
    module = api()
    ledger = module.BudgetLedger(database)
    ledger.declare(scope, run_limit=5, step_limit=0)
    with pytest.raises(module.BudgetExceeded, match="step"):
        reserve(ledger, scope, "zero")
    with pytest.raises(module.BudgetLimitConflict):
        ledger.declare(scope, run_limit=5, step_limit=1)
    other = replace(scope, step_id="other")
    ledger.declare(other, run_limit=5, step_limit=1)
    reserve(ledger, other, "other")
    with pytest.raises(module.BudgetExceeded, match="step"):
        reserve(ledger, other, "other-2")
    with pytest.raises(module.BudgetLimitConflict):
        ledger.declare(other, run_limit=4, step_limit=1)
    with pytest.raises(module.BudgetLimitConflict):
        ledger.declare(other, run_limit=5, step_limit=0)


def test_finish_is_idempotent_and_preserves_known_response_after_business_failure(database, scope):
    module = api()
    ledger = module.BudgetLedger(database)
    ledger.declare(scope, run_limit=3, step_limit=3)
    reserve(ledger, scope, "response")
    result = ledger.finish(
        scope, "response", outcome="returned", usage=module.TokenUsage(7, 4), status_code=200,
    )
    assert ledger.finish(scope, "response", outcome="returned") == result
    assert ledger.finish(
        scope, "response", outcome="returned", usage=module.TokenUsage(7, 4),
    ) == result
    with pytest.raises(module.FinalizationConflict):
        ledger.finish(scope, "response", outcome="failed")
    with pytest.raises(module.FinalizationConflict):
        ledger.finish(scope, "response", outcome="returned", usage=module.TokenUsage(8, 4))
    assert ledger.totals(scope.run_id, scope.project_id).input_tokens == 7
    with pytest.raises(module.RequestIdentityConflict):
        reserve(ledger, scope, "response")
    assert ledger.totals(scope.run_id, scope.project_id).occupied == 1


def test_provider_total_only_and_http_failure_status_are_preserved(database, scope):
    module = api()
    ledger = module.BudgetLedger(database)
    planner = replace(scope, phase="planner", step_id=None, step_attempt=None)
    ledger.declare(planner, run_limit=2)
    assert ledger.limits(scope) == module.BudgetLimits(2, None)
    ledger.declare(scope, run_limit=2, step_limit=2)
    reserve(ledger, scope, "http-failure")
    record = ledger.finish(
        scope, "http-failure", outcome="failed", usage=module.TokenUsage(total_tokens=17),
        status_code=429,
    )
    assert record.status_code == 429
    assert record.usage == module.TokenUsage(None, None, 17)
    assert ledger.finish(scope, "http-failure", outcome="failed") == record
    with pytest.raises(module.FinalizationConflict):
        ledger.finish(scope, "http-failure", outcome="failed", status_code=500)
    totals = ledger.totals(scope.run_id, scope.project_id)
    assert (totals.input_tokens, totals.output_tokens, totals.total_tokens) == (0, 0, 17)
    assert module.TokenUsage(7, 4).total_tokens == 11


def test_unknown_can_reconcile_to_known_response_without_freeing_or_double_counting(database, scope):
    module = api()
    ledger = module.BudgetLedger(database)
    ledger.declare(scope, run_limit=1, step_limit=1)
    reserve(ledger, scope, "response")
    ledger.finish(scope, "response", outcome="unknown")
    ledger.finish(scope, "response", outcome="returned", usage=module.TokenUsage(6, None))
    final = ledger.finish(scope, "response", outcome="returned", usage=module.TokenUsage(None, 2))
    assert final.usage == module.TokenUsage(6, 2)
    with pytest.raises(module.FinalizationConflict):
        ledger.finish(scope, "response", outcome="unknown")
    assert ledger.totals(scope.run_id, scope.project_id).occupied == 1


def test_owner_and_identity_attribution_are_validated(database, scope):
    module = api()
    ledger = module.BudgetLedger(database)
    with database.session() as session:
        project = Project(name="other")
        session.add(project)
        session.flush()
        wrong_project = project.id
    with pytest.raises(module.BudgetOwnershipError):
        ledger.declare(replace(scope, project_id=wrong_project), run_limit=3, step_limit=3)
    with pytest.raises(module.BudgetOwnershipError):
        ledger.declare(replace(scope, run_id="missing"), run_limit=3, step_limit=3)
    ledger.declare(scope, run_limit=3, step_limit=3)
    reserve(ledger, scope, "request")
    for wrong_scope in [replace(scope, step_attempt=2), replace(scope, step_id="other")]:
        with pytest.raises(module.RequestIdentityConflict):
            ledger.finish(wrong_scope, "request", outcome="failed")
        with pytest.raises(module.RequestIdentityConflict):
            reserve(ledger, wrong_scope, "request")
    with pytest.raises(module.BudgetOwnershipError):
        ledger.totals(scope.run_id, wrong_project)
    with pytest.raises(module.BudgetOwnershipError):
        ledger.finish(replace(scope, project_id=wrong_project), "request", outcome="failed")
    assert ledger.totals(scope.run_id, scope.project_id).reserved == 1


def test_no_implicit_unlimited_budget_and_no_undeclared_step(database, scope):
    module = api()
    ledger = module.BudgetLedger(database)
    with pytest.raises(module.BudgetNotDeclared):
        reserve(ledger, scope, "not-declared")
    planner = replace(scope, phase="planner", step_id=None, step_attempt=None)
    ledger.declare(planner, run_limit=2)
    with pytest.raises(module.BudgetNotDeclared):
        reserve(ledger, scope, "step-not-declared")
    assert ledger.totals(scope.run_id, scope.project_id).occupied == 0


@pytest.mark.parametrize("dimension", ["run", "step"])
def test_independent_engines_race_for_final_slot(database, scope, dimension):
    module = api()
    ledger = module.BudgetLedger(database)
    ledger.declare(scope, run_limit=1 if dimension == "run" else 9, step_limit=1)
    independent = Database(database.url)
    barrier = Barrier(2, timeout=5)

    def contend(db, identity):  # type: ignore[no-untyped-def]
        barrier.wait()
        try:
            return reserve(module.BudgetLedger(db), scope, identity).request_id
        except module.BudgetExceeded:
            return None

    try:
        # Initialize the second engine before the barrier; actual admission uses distinct engines.
        independent.ping()
        assert independent.engine is not database.engine
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(contend, database, "worker-a")
            b = pool.submit(contend, independent, "worker-b")
            results = [a.result(timeout=10), b.result(timeout=10)]
        assert sum(result is not None for result in results) == 1
        assert ledger.totals(scope.run_id, scope.project_id).occupied == 1
    finally:
        independent.dispose()


@pytest.mark.parametrize("field,value", [
    ("phase", "other"), ("step_id", None), ("step_id", "x" * 33),
    ("step_attempt", 0), ("step_attempt", True), ("run_id", ""),
])
def test_invalid_scope_is_rejected(database, scope, field, value):
    with pytest.raises(ValueError):
        api().BudgetLedger(database).declare(replace(scope, **{field: value}), run_limit=2, step_limit=2)


@pytest.mark.parametrize("metadata", [
    {"request_id": ""}, {"provider": "secret bearer token"}, {"model": "x" * 201},
    {"endpoint_hostname": "https://host/path?secret=value"},
    {"endpoint_hostname": "user:password@host"}, {"source": "prompt content"},
])
def test_metadata_is_bounded_and_hostname_only(database, scope, metadata):
    module = api()
    ledger = module.BudgetLedger(database)
    ledger.declare(scope, run_limit=2, step_limit=2)
    arguments = {
        "request_id": "safe", "provider": "fake", "model": "fake-v1", "endpoint_hostname": None,
    }
    arguments.update(metadata)
    with pytest.raises(ValueError):
        ledger.reserve(scope, **arguments)
    assert ledger.totals(scope.run_id, scope.project_id).occupied == 0


def test_usage_and_caps_are_nonnegative_integers(database, scope):
    module = api()
    ledger = module.BudgetLedger(database)
    for bad in [-1, True, 1.5]:
        with pytest.raises(ValueError):
            ledger.declare(scope, run_limit=bad, step_limit=2)
    ledger.declare(scope, run_limit=2, step_limit=2)
    reserve(ledger, scope, "usage")
    for bad in [-1, True, 1.5]:
        with pytest.raises(ValueError):
            ledger.finish(scope, "usage", outcome="returned", usage=module.TokenUsage(bad, None))
    assert ledger.totals(scope.run_id, scope.project_id).reserved == 1


def test_database_rejects_step_request_with_missing_attempt(database, scope):
    from paper_assistant.infra.models import ProviderRequest

    module = api()
    ledger = module.BudgetLedger(database)
    ledger.declare(scope, run_limit=2, step_limit=2)
    with pytest.raises(IntegrityError), database.session() as session:
        session.add(ProviderRequest(
            request_id="malformed-scope", run_id=scope.run_id, project_id=scope.project_id,
            phase="step", step_id="read", step_attempt=None, seq=1,
            provider="fake", model="fake", source="fake", outcome="reserved",
        ))
    assert ledger.totals(scope.run_id, scope.project_id).occupied == 0

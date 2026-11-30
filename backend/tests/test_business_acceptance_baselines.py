from types import SimpleNamespace
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.modules.qa.eval import baseline_checks as checks
from app.modules.qa.eval.baseline_contracts import BaselineIn, CrossSourceCase, MetricCase
from app.modules.qa.eval.baselines import check_budget, show_run


@pytest.mark.asyncio
async def test_timeout_needs_actual_claim_mismatch_is_not_a_pass(monkeypatch):
    from app.modules.dynamic import catalog, service
    from app.modules.dynamic.models import ActionStatus
    from app.modules.integration.models import ReconcileState

    actor = SimpleNamespace(ontology_id=3, func={"action-center":"view"})
    run = SimpleNamespace(id=91, code="R", action_type_code="a", status=ActionStatus.unknown,
                          is_seed=False, data_purpose=None, sys_code="site", result_code="EXTERNAL_TIMEOUT")
    write = SimpleNamespace(id=1, code="c", http_status=504, elapsed_ms=800)
    task = SimpleNamespace(assignee_code=None, assigned_at=None, state=ReconcileState.manual,
                           reconciler=None, manual=True, resolved_at=None, next_at=None)
    session = SimpleNamespace(info={}, scalar=AsyncMock(return_value=task),
                              scalars=AsyncMock(side_effect=[[write], [write], [write], []]))
    monkeypatch.setattr(catalog, "get_list_catalog", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "ActionService", lambda *_: SimpleNamespace(get=AsyncMock(return_value=run)))
    case = SimpleNamespace(action_id="a", kind="timeout", reconciliation_owner="owner")
    assert (await checks.action_case(session, actor, case, "R"))["status"] == "missing"
    task.assignee_code, task.assigned_at = "owner", datetime.now(timezone.utc)
    assert (await checks.action_case(session, actor, case, "R"))["status"] == "passed"
    case.reconciliation_owner = "different"
    observed = await checks.action_case(session, actor, case, "R")
    assert observed["status"] == "failed" and observed["actual"]["reconciliationOwner"] == "owner"


@pytest.mark.asyncio
async def test_reconcile_assignment_reserves_claim_and_preserves_operator_on_conflict(monkeypatch):
    from app.core.errors import AppError
    from app.modules.integration import reconcile_assignment as assignment

    run = SimpleNamespace(id=91, sys_code="site", is_seed=False)
    task = SimpleNamespace(assignee_code=None, assigned_at=None)
    user = SimpleNamespace(id="first", ontology_role="editor", is_service_account=False, api_key_prefix=None, api_scopes=None)
    svc = SimpleNamespace(session=SimpleNamespace(flush=AsyncMock()), user=user, _log=AsyncMock())
    monkeypatch.setattr(assignment, "locked_unknown", AsyncMock(return_value=run))
    monkeypatch.setattr(assignment, "DatabaseReconcileScheduler", lambda _: SimpleNamespace(ensure=AsyncMock(return_value=task)))
    body = SimpleNamespace(expected_owner=None, to=None)
    await assignment.assign(svc, "R", body)
    stamp = task.assigned_at
    await assignment.assign(svc, "R", body)
    assert task.assignee_code == "first" and task.assigned_at == stamp and svc._log.await_count == 1
    user.id = "second"
    with pytest.raises(AppError, match="负责人已变化"):
        await assignment.assign(svc, "R", body)
    with pytest.raises(AppError, match="其他成员认领"):
        await assignment.accept_manual_work(svc, run)
    assert task.assignee_code == "first"


def test_immutable_fixture_roundtrip_preserves_snapshot_query_input_and_decimal_precision():
    original = {"code": "purchase-check", "expectedVersion": 0, "name": "采购验收", "cases": [
        {"id": "rate", "name": "准时率", "kind": "metric", "metricId": "on_time",
         "query": {"metricVersion": "v1", "snapshot": True}, "expected": {"rows": [{"value": 0.20}]}}]}
    model = BaselineIn.model_validate(original)
    canonical = model.model_dump(by_alias=True, mode="json", exclude_unset=True)
    assert canonical == original
    restored = BaselineIn.model_validate(canonical).cases[0]
    assert isinstance(restored, MetricCase)
    for actual, expected in [("0.200000000000", "pass"), ("0.20000000000000000001", "fail")]:
        normalized = checks.numeric_rows([{"value": actual}], restored.expected, {"value"})
        assert checks.rows_score(restored.expected, normalized).status == expected


def test_deep_paging_requires_shared_scope_and_real_expected_page_rows():
    expression = {"kind": "base", "objectType": "P"}
    data = {"id": "d", "name": "跨源", "kind": "crossSource",
        "aggregateQuery": {"expression": expression, "aggregates": [{"op": "count"}]},
        "pageQuery": {"expression": expression, "sort": "id", "size": 1, "page": 2},
        "pageExpected": {"rows": [{"id": "b"}]}, "aggregateExpected": {"rows": [{"value": 2}]}, "expectedTotal": 2}
    case = CrossSourceCase.model_validate(data)
    assert case.page_query.page == 2
    with pytest.raises(ValidationError):
        CrossSourceCase.model_validate({**data, "pageQuery": {**data["pageQuery"], "expression": {"kind": "base", "objectType": "Q"}}})


def test_lookup_time_cannot_certify_missing_latency_or_change_stored_scope():
    c = SimpleNamespace(max_latency_ms=50)
    assert check_budget(c, checks.result("passed", "ok"))["status"] == "missing"
    assert check_budget(c, checks.result("passed", "ok", elapsed=51, basis="sagaRun"))["status"] == "failed"
    assert check_budget(c, checks.result("passed", "ok", elapsed=48, basis="sagaRun"))["status"] == "passed"
    saved = SimpleNamespace(receipt={"scopeDigest": "before", "cases": [{"id": "q", "actual": {"runId": "private"}}]})
    assert show_run(saved, "after")["cases"][0]["actual"] == {}
    assert show_run(saved, "before")["cases"][0]["actual"] == {"runId": "private"}


@pytest.mark.asyncio
async def test_saga_needs_a_failed_forward_step_and_a_confirmed_compensation(monkeypatch):
    from app.modules.automation import service
    now = datetime.now(timezone.utc)
    evidence = {"automationId": "Saga", "state": "compensated", "steps": []}

    async def detail(*_):
        return evidence

    async def row(*_):
        return SimpleNamespace(started_at=now, finished_at=now + timedelta(seconds=1), data_purpose=None)

    monkeypatch.setattr(service, "detail", detail)
    monkeypatch.setattr(service, "get_run", row)
    case = SimpleNamespace(automation_id="Saga", expected_outcome="compensated")
    session = SimpleNamespace(info={})
    assert (await checks.saga_case(session, None, case, "R"))["status"] == "missing"
    evidence["steps"] = [{"id": "fail", "phase": "forward", "state": "failed", "attempts": 1},
                         {"id": "undo", "phase": "compensation", "state": "succeeded", "attempts": 1}]
    observed = await checks.saga_case(session, None, case, "R")
    assert (observed["status"], observed["elapsedMs"]) == ("passed", 1000)
    case.expected_outcome = "compensation_incomplete"
    assert (await checks.saga_case(session, None, case, "R"))["status"] == "failed"
    evidence["state"] = "compensation_incomplete"
    evidence["steps"][-1].update(kind="action", state="compensation_incomplete", errorCode="REMOTE_REJECTED")
    assert (await checks.saga_case(session, None, case, "R"))["status"] == "missing"
    evidence["steps"][-1]["action"] = {"id": "actual-reversal"}
    assert (await checks.saga_case(session, None, case, "R"))["status"] == "passed"
    evidence["steps"][-1].update(kind="foreach", action=None, errorCode=None,
        result={"children": [{"id": "child-reversal", "state": "compensation_incomplete"}]})
    assert (await checks.saga_case(session, None, case, "R"))["status"] == "passed"
    session.info["data_purpose"] = "different"
    assert (await checks.saga_case(session, None, case, "R"))["status"] == "missing"


@pytest.mark.asyncio
@pytest.mark.parametrize("ctx", [{"ver":"v9"}, {"preview_as":"member"}])
async def test_baseline_writers_refuse_readonly_context_before_creating_receipts(ctx):
    from app.common.context import ViewContext
    from app.core.errors import AppError
    from app.modules.qa.eval.baselines import run_baseline, save_baseline
    view = ViewContext(**ctx)
    with pytest.raises(AppError) as saving:
        await save_baseline(None, None, None, view)
    with pytest.raises(AppError) as running:
        await run_baseline("a", None, None, None, view, uuid4())
    assert saving.value.status_code == running.value.status_code == 403


@pytest.mark.asyncio
async def test_reconciled_success_uses_original_dispatched_write_and_real_external_receipt(monkeypatch):
    from app.modules.dynamic import catalog, service
    from app.modules.dynamic.models import ActionStatus, ReconcileResult
    from app.modules.integration import reconcile
    from app.modules.integration.models import CallResult
    user = SimpleNamespace(ontology_id=1, func={"action-center":"view"})
    run = SimpleNamespace(code="run", id=1, action_type_code="a", sys_code="site", datum=None, data_purpose=None,
        status=ActionStatus.reconciled, reconcile_result=ReconcileResult.succeeded, is_seed=False, idem_key="key")
    write = SimpleNamespace(result=CallResult.unknown, idem_key="key")
    session = SimpleNamespace(info={}, scalars=AsyncMock(return_value=[write]))
    monkeypatch.setattr(service, "ActionService", lambda *_: SimpleNamespace(get=AsyncMock(return_value=run)))
    monkeypatch.setattr(catalog, "get_list_catalog", AsyncMock())
    proof = AsyncMock(return_value=True)
    monkeypatch.setattr(reconcile, "success_evidence", proof)
    capture = AsyncMock(return_value=checks.result("passed","matched"))
    monkeypatch.setattr(checks, "cdc_case", capture)
    case = SimpleNamespace(action_id="a", kind="writebackCdc")
    assert (await checks.action_case(session, user, case, "run"))["status"] == "passed"
    assert capture.await_args.args[4] is write
    proof.return_value = False
    assert (await checks.action_case(session, user, case, "run"))["status"] == "missing"


@pytest.mark.asyncio
@pytest.mark.parametrize("new_dispatch", [False, True])
async def test_cdc_convergence_uses_destination_apply_time_and_decimal_type(new_dispatch, monkeypatch):
    from sqlalchemy import column, select
    from sqlalchemy.dialects import postgresql
    from app.modules.data.models import ExternalCdcChange, ExternalCdcSubscription
    from app.modules.governance import policy
    from app.modules.qa import explore_api
    start = datetime(2026, 11, 28, 10, 0, 0, 521100, tzinfo=timezone.utc)
    applied = start + timedelta(milliseconds=35)
    at = start.replace(microsecond=0)
    after = {"file":"mysql.000001","position":88}
    sub = SimpleNamespace(installed=True, binding_signature="sig", capture={"generation":"g1"})
    application = {"generation":"g1","cursor":after,"bindingSignature":"sig","at":applied.isoformat(),
                   "visibleAtCheckpoint":True,"appliedCount":11}
    event = SimpleNamespace(event_key="evt", source_position={**after, "application":application}, captured_at=at)
    user = SimpleNamespace(ontology_id=1)
    queries = []

    async def scalar(stmt):
        entity = stmt.column_descriptions[0]["entity"]
        if entity is ExternalCdcSubscription:
            return sub
        if entity is ExternalCdcChange:
            queries.append(stmt.compile(dialect=postgresql.dialect()))
            return event
        return None

    rec = {"amount":Decimal("2.0000")}
    @asynccontextmanager
    async def read(_):
        yield SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda:[rec]))))

    session = SimpleNamespace(info={}, scalar=scalar)
    binding = SimpleNamespace(out=["amount"], id_col=column("id"), id_value=str, use_pending=AsyncMock(),
        stmt=AsyncMock(return_value=select(column("amount"))), read=read, pending_fields=lambda _:[],
        props={"amount":SimpleNamespace(data_type="decimal", source_column="physical_amount")})
    metadata = {"bindingSignature":"sig", "mirrorCompleteness":"full", "dataVersion":2, "deletionsAligned":True, "baselinePending":False}
    monkeypatch.setattr(explore_api, "_bind", AsyncMock(return_value=(None,binding)))
    monkeypatch.setattr(explore_api, "_governance_access", AsyncMock())
    monkeypatch.setattr(explore_api, "_read_source_metadata", lambda *_: metadata)
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    proposal = {"objectType":"item","objectId":"001","fields":{"amount":"2.00"},"baseFields":{"amount":"1.2500"}}
    if new_dispatch:
        proposal["cdcBefore"] = {"generation":"g1","bindingSignature":"sig","appliedCount":10,
                                 "sourceHead":{"file":"mysql.000001","position":80}}
    case = SimpleNamespace(object_type="item", expected_fields={"amount":2})
    call = SimpleNamespace(code="w", at=start, pending_overlay=[proposal])
    run = SimpleNamespace(ext_ref="receipt")
    got = await checks.cdc_case(session, user, case, run, call, {})
    assert got["status"] == "passed" and got["elapsedMs"] == 35
    assert got["actual"]["observedFields"] == {"amount":"2.0000"}
    assert Decimal("2.00") in queries[0].params.values()
    if new_dispatch:
        assert "captured_at >=" not in str(queries[0])
        proposal["cdcBefore"]["sourceHead"]["position"] = 100
        assert (await checks.cdc_case(session, user, case, run, call, {}))["status"] == "missing"
    else:
        assert at in queries[0].params.values()
    binding.pending_fields = lambda _: ["amount"]
    if new_dispatch:
        proposal["cdcBefore"]["sourceHead"]["position"] = 80
    assert (await checks.cdc_case(session, user, case, run, call, {}))["status"] == "failed"

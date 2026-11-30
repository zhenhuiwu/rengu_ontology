"""Offline HTTP lifecycle regressions. Authoring these checks never calls an external service."""

from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Boolean, Column, Integer, MetaData, String, Table

from app.contracts.actions import SubmitStatus
from app.core.errors import AppError
from app.modules.integration import http_lifecycle as lifecycle
from app.modules.integration.http_endpoints import HttpEndpoint, require_selected_endpoint
from app.modules.integration.http_mapping import request_body, validate_mapping


def configuration():
    return {"v": 1, "objectType": "Device", "lifecycleVersion": 3,
            "to": {"param": "next_state"}, "concurrency": {"mode": "state"}}


def mapping():
    return {"request": [{"target": "device", "source": "objId"}],
            "response": {"status": "status", "receiptId": "receiptId", "reason": "", "code": "",
                         "success": "SUCCESS", "failed": "FAILED", "unknown": "UNKNOWN"},
            "lifecycle": configuration()}


def envelope(*, etag=False):
    value = {"v": 1, "ontologyId": 8, "runId": "ACT-1", "idempotencyKey": "act-1",
             "actionType": "approve", "actionVersion": "v2", "objectType": "Device", "objectId": "2",
             "lifecycleVersion": 3, "field": "phase", "transitionId": "approve_transition",
             "expectedState": "draft", "to": "approved", "effects": {"checked": True},
             "guard": [{"field": "score", "op": "gte", "value": 40}]}
    if etag:
        value["expectedETag"] = '"revision-7"'
    return {**value, "contractDigest": lifecycle.digest(value)}


def receipt(saved, outcome="SUCCESS"):
    value = {key: saved[key] for key in ("v", "runId", "idempotencyKey", "contractDigest", "lifecycleVersion")}
    value.update(outcome=outcome,
                 before={"phase": "draft", "score": 42} if outcome == "SUCCESS" else None,
                 after={"phase": "approved", "checked": True} if outcome == "SUCCESS" else None)
    if "expectedETag" in saved:
        value["expectedETag"] = saved["expectedETag"]
    return {lifecycle.RECEIPT_FIELD: value}


def test_endpoint_contract_parameter_binding_and_drift():
    value = mapping()
    endpoint = HttpEndpoint.model_validate({"id": "approve", "name": "Approve", "purpose": "action",
                                          "method": "PATCH", "path": "/approve", "httpMapping": value})
    system = NS(http_endpoints=[endpoint.model_dump(by_alias=True)])
    validate_mapping(value, {"next_state"})
    require_selected_endpoint(system, "approve", "PATCH /approve", value, {"next_state"})
    with pytest.raises(AppError):
        validate_mapping(value, set())
    changed = deepcopy(value)
    changed["lifecycle"]["lifecycleVersion"] = 4
    with pytest.raises(AppError):
        require_selected_endpoint(system, "approve", "PATCH /approve", changed, {"next_state"})
    value["request"].append({"target": lifecycle.REQUEST_FIELD, "value": "override"})
    with pytest.raises(AppError):
        validate_mapping(value, {"next_state"})


@pytest.mark.parametrize("bad", [None, {}, {**configuration(), "v": True},
    {**configuration(), "concurrency": {"mode": "etag", "versionProperty": "revision\r\nHeader"}},
    {**configuration(), "to": {"param": "undeclared"}}])
def test_config_fails_closed(bad):
    with pytest.raises(AppError):
        lifecycle.validate_config(bad, {"next_state"})


def test_original_receipt_survives_configuration_changes_without_current_plan():
    saved = envelope(etag=True)
    saved["requestHash"] = "retained-body-hash"
    body = receipt(saved)
    assert lifecycle.validate_receipt(saved, body, "SUCCESS") == body[lifecycle.RECEIPT_FIELD]
    run = NS(code="ACT-1", idem_key="act-1", ontology_id=8, action_type_code="approve", type_version="v2",
             obj_kind="Device", obj_id="2", review_snapshot={"httpLifecycle": saved})
    assert lifecycle.retained_contract(run) == saved
    run.idem_key = "different-run"
    with pytest.raises(ValueError):
        lifecycle.retained_contract(run)


@pytest.mark.parametrize("field,value", [("runId", "ACT-other"), ("idempotencyKey", "different"),
    ("contractDigest", "stale"), ("lifecycleVersion", 4), ("v", True), ("expectedETag", '"other"'),
    ("before", {"phase": "cancelled", "score": 42}), ("before", {"phase": "draft", "score": 39}),
    ("after", {"phase": "approved", "checked": 1})])
def test_success_requires_exact_original_binding_guards_and_typed_effects(field, value):
    saved = envelope(etag=True)
    body = receipt(saved)
    body[lifecycle.RECEIPT_FIELD][field] = value
    with pytest.raises(ValueError):
        lifecycle.validate_receipt(saved, body, "SUCCESS")


@pytest.mark.parametrize("status", [409, 412])
def test_conflict_needs_explicit_durable_non_execution_receipt(status):
    saved = envelope()
    failed = NS(status=SubmitStatus.FAILED, receipt_id="REC-failed")
    assert lifecycle.response_receipt(saved, receipt(saved, "NOT_EXECUTED"), status, failed)["outcome"] == "NOT_EXECUTED"
    with pytest.raises(ValueError):
        lifecycle.response_receipt(saved, {}, status, failed)
    with pytest.raises(ValueError):
        lifecycle.response_receipt(saved, receipt(saved), status, NS(status=SubmitStatus.SUCCESS, receipt_id="REC"))
    with pytest.raises(ValueError):
        lifecycle.response_receipt(saved, receipt(saved, "NOT_EXECUTED"), status, NS(status=SubmitStatus.FAILED, receipt_id=None))


def test_success_without_lifecycle_proof_is_unknown_and_old_mapping_stays_compatible():
    with pytest.raises(ValueError):
        lifecycle.response_receipt(envelope(), {}, 200, NS(status=SubmitStatus.SUCCESS, receipt_id="REC"))
    value = mapping()
    del value["lifecycle"]
    validate_mapping(value, set())
    assert request_body(value, {"objId": "2"}) == {"device": "2"}


def preflight_fixture(monkeypatch, *, score=42, etag='"revision-7"'):
    from app.common import object_identity
    from app.modules.dynamic import lifecycle_runtime
    from app.modules.data import object_composition
    from app.modules.governance import policy
    from app.modules.integration import action_edits
    from app.modules.qa import object_source

    table = Table("mirror", MetaData(), Column("phase", String), Column("score", Integer),
                  Column("checked", Boolean), Column("revision", String))
    props = [NS(api_name=api, source_column=api, is_pk=False, is_sensitive=False, visibility="public", transform="")
             for api in table.c.keys()]
    obj = NS(code="Device", pk_property=None, properties=props)
    monkeypatch.setattr(object_identity, "property_column", lambda prop, _g: table.c[prop.api_name])
    monkeypatch.setattr(object_identity, "property_binding", lambda prop, _g: prop.api_name)
    monkeypatch.setattr(object_source, "check_object_read", lambda _user: None)
    monkeypatch.setattr(action_edits, "object_binding", AsyncMock(return_value=(obj, NS())))
    monkeypatch.setattr(action_edits, "object_operation", AsyncMock())
    monkeypatch.setattr(action_edits, "existing_row", AsyncMock(return_value={"phase": "draft", "score": score, "revision": etag}))
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    monkeypatch.setattr(lifecycle, "require_ontology_id", lambda _s: 8)
    plan = {"version": 3, "field": "phase", "states": [], "transitions": [{"id": "approve_transition",
        "from": "draft", "to": "approved", "trigger": "动作", "actionId": "approve",
        "guard": '{"v":1,"all":[{"field":"score","op":"gte","value":40}]}',
        "effect": '{"v":1,"set":{"checked":{"value":true}}}'}]}
    monkeypatch.setattr(lifecycle_runtime, "lifecycle_plan", AsyncMock(return_value=plan))
    monkeypatch.setattr(object_composition, "composed_readonly_columns", AsyncMock(return_value=set()))
    run = NS(code="ACT-1", idem_key="act-1", obj_kind="Device", obj_id="2", action_type_code="approve",
             type_version="v2", params={"next_state": "approved"})
    definition = {"id": "approve", "version": "v2", "sysId": "EXT-1", "targetKind": "Device",
                  "params": [{"api": "next_state"}], "httpMapping": mapping()}
    return run, definition, plan


async def test_preflight_uses_selected_state_property_and_fixed_version(monkeypatch):
    run, definition, plan = preflight_fixture(monkeypatch)
    result = await lifecycle.prepare(NS(), NS(), run, definition)
    assert result["field"] == "phase" and result["expectedState"] == "draft"
    assert result["effects"] == {"checked": True}
    plan["version"] = 4
    with pytest.raises(AppError) as exc:
        await lifecycle.prepare(NS(), NS(), run, definition)
    assert exc.value.code == "LIFECYCLE_HTTP_VERSION_MISMATCH"


async def test_pending_projection_contains_changed_public_typed_fields(monkeypatch):
    from app.modules.integration import action_edits

    run, definition, _ = preflight_fixture(monkeypatch)
    action_edits.existing_row.return_value["checked"] = False
    pending = {}
    await lifecycle.prepare(NS(), NS(), run, definition, pending_overlay=pending)
    assert pending == {("Device", "2"): {
        "objectType": "Device", "objectId": "2",
        "fields": {"phase": "approved", "checked": True},
        "baseFields": {"phase": "draft", "checked": False},
    }}


async def test_preflight_rechecks_guard_and_requires_strong_etag(monkeypatch):
    run, definition, _ = preflight_fixture(monkeypatch, score=39)
    with pytest.raises(AppError) as exc:
        await lifecycle.prepare(NS(), NS(), run, definition)
    assert exc.value.code == "LIFECYCLE_GUARD_FAILED"
    run, definition, _ = preflight_fixture(monkeypatch, etag='W/"revision-7"')
    definition["httpMapping"]["lifecycle"]["concurrency"] = {"mode": "etag", "versionProperty": "revision"}
    with pytest.raises(AppError) as exc:
        await lifecycle.prepare(NS(), NS(), run, definition)
    assert exc.value.code == "LIFECYCLE_HTTP_ETAG_UNAVAILABLE"


async def test_only_current_from_branch_requires_its_guard_permissions(monkeypatch):
    from app.common import object_identity
    from app.modules.integration import action_edits

    run, definition, plan = preflight_fixture(monkeypatch)
    obj = action_edits.object_binding.return_value[0]
    obj.properties.append(NS(api_name="hidden_reason", is_pk=False, is_sensitive=True,
                             visibility="hidden", transform=""))
    original_column = object_identity.property_column
    monkeypatch.setattr(object_identity, "property_column", lambda prop, governed:
                        None if prop.api_name == "hidden_reason" else original_column(prop, governed))
    plan["transitions"].append({"id": "held_approval", "from": "held", "to": "approved", "trigger": "动作",
        "actionId": "approve", "guard": '{"v":1,"all":[{"field":"hidden_reason","op":"notNull"}]}',
        "effect": '{"v":1,"set":{}}'})
    result = await lifecycle.prepare(NS(), NS(), run, definition)
    assert result["transitionId"] == "approve_transition"
    assert {item["field"] for item in result["guard"]} == {"score"}
    action_edits.existing_row.return_value["phase"] = "held"
    with pytest.raises(AppError) as exc:
        await lifecycle.prepare(NS(), NS(), run, definition)
    assert exc.value.code == "LIFECYCLE_HTTP_CONTRACT_INVALID"


@pytest.mark.parametrize("version,expected", [(0, '"0"'), (3, '"3"'), (2**53 - 1, '"9007199254740991"'),
                                             ('"revision-7"', '"revision-7"')])
async def test_etag_encodes_safe_integer_revisions(monkeypatch, version, expected):
    run, definition, _ = preflight_fixture(monkeypatch, etag=version)
    definition["httpMapping"]["lifecycle"]["concurrency"] = {"mode": "etag", "versionProperty": "revision"}
    result = await lifecycle.prepare(NS(), NS(), run, definition)
    assert result["expectedETag"] == expected


@pytest.mark.parametrize("version", [True, -1, 2**53, 3.0, "3", "*", 'W/"3"', '"3\r\nInjected"'])
async def test_etag_rejects_unsafe_revision_values(monkeypatch, version):
    run, definition, _ = preflight_fixture(monkeypatch, etag=version)
    definition["httpMapping"]["lifecycle"]["concurrency"] = {"mode": "etag", "versionProperty": "revision"}
    with pytest.raises(AppError) as exc:
        await lifecycle.prepare(NS(), NS(), run, definition)
    assert exc.value.code == "LIFECYCLE_HTTP_ETAG_UNAVAILABLE"


@pytest.mark.parametrize("field", ["phase", "checked"])
async def test_composed_state_and_effect_writes_are_rejected(monkeypatch, field):
    from app.modules.data import object_composition

    run, definition, _ = preflight_fixture(monkeypatch)
    monkeypatch.setattr(object_composition, "composed_readonly_columns", AsyncMock(return_value={field}))
    with pytest.raises(AppError, match="派生属性"):
        await lifecycle.prepare(NS(), NS(), run, definition)


@pytest.mark.parametrize("field", ["phase", "checked"])
async def test_local_master_composed_state_and_effect_writes_are_rejected(monkeypatch, field):
    from app.modules.integration import action_edits

    run, definition, _ = preflight_fixture(monkeypatch)
    obj, _ = action_edits.object_binding.return_value
    governed = NS(source_metadata={"kind": "composition", "mainKind": "local",
                                  "fields": {field: {"outputColumn": field}}})
    action_edits.object_binding.return_value = obj, governed
    with pytest.raises(AppError, match="派生属性"):
        await lifecycle.prepare(NS(), NS(), run, definition)


async def test_composed_guard_read_remains_available(monkeypatch):
    from app.modules.data import object_composition

    run, definition, _ = preflight_fixture(monkeypatch)
    monkeypatch.setattr(object_composition, "composed_readonly_columns", AsyncMock(return_value={"score"}))
    assert (await lifecycle.prepare(NS(), NS(), run, definition))["guard"][0]["field"] == "score"


def completion_fixture():
    from app.modules.dynamic.models import ActionStatus, ReconcileResult

    saved = envelope()
    saved.update(receipt=receipt(saved)[lifecycle.RECEIPT_FIELD], receiptId="REC-original")
    params = {"next_state": "approved"}
    run = NS(code="ACT-1", idem_key="act-1", ontology_id=8, action_type_code="approve", type_version="v2",
             obj_kind="Device", obj_id="2", sys_code="EXT-1", params=params, ext_ref="REC-original",
             status=ActionStatus.reconciled, reconcile_result=ReconcileResult.succeeded,
             review_snapshot={"httpLifecycle": saved})
    definition = {"id": "approve", "version": "v2", "sysId": "EXT-1", "targetKind": "Device",
        "params": [{"api": "next_state", "name": "目标阶段", "type": "字符串", "required": True,
                    "rule": "必须是生命周期 v3 中的合法迁移"}], "conds": [], "httpMapping": mapping(),
        "writeback": {"edits": [], "effects": [{"kind": "事件"}]}}
    context = {"objKind": "Device", "objId": "2", "params": params, "actionRunId": "ACT-1"}
    return run, definition, context


def callback_checker(monkeypatch, params):
    from app.modules.action import checker
    from app.modules.integration import action_edits, action_effects, source_database

    monkeypatch.setattr(checker, "require_ontology_id", lambda _s: 8)
    monkeypatch.setattr(checker.RoleService, "bundles", AsyncMock(return_value=[]))
    monkeypatch.setattr(checker.DatabaseSubmissionChecker, "context_references", AsyncMock(
        return_value={("上下文对象API", "phase"): "approved"}))
    monkeypatch.setattr(checker.DatabaseSubmissionChecker, "lifecycle_parameter", AsyncMock(return_value=None))
    monkeypatch.setattr(action_edits, "resolved_params", AsyncMock(return_value=params))
    monkeypatch.setattr(action_edits, "external_webhook", AsyncMock(return_value=False))
    monkeypatch.setattr(action_edits, "business_edits", AsyncMock())
    monkeypatch.setattr(action_effects, "preflight_effects", AsyncMock())
    monkeypatch.setattr(source_database, "preflight_lifecycle", AsyncMock())
    prepare = AsyncMock(side_effect=AppError("当前生命周期已更新", code="LIFECYCLE_HTTP_VERSION_MISMATCH"))
    monkeypatch.setattr(lifecycle, "prepare", prepare)
    session = NS(scalars=AsyncMock(return_value=[]))
    return checker.DatabaseSubmissionChecker(session, NS(is_service_account=True, roles=[])), prepare


async def test_verified_http_callback_uses_original_contract_after_cdc_and_new_lifecycle(monkeypatch):
    from app.modules.integration import action_edits, action_effects

    run, definition, context = completion_fixture()
    checker, prepare = callback_checker(monkeypatch, run.params)
    result = await checker.run(definition, context, completed_http_run=run)
    assert result["passed"]
    prepare.assert_not_awaited()
    checker.lifecycle_parameter.assert_not_awaited()
    action_edits.business_edits.assert_awaited_once()
    action_effects.preflight_effects.assert_awaited_once()


async def test_local_effect_recheck_passes_server_run_outside_client_context(monkeypatch):
    from app.modules.action.checker import DatabaseSubmissionChecker
    from app.modules.integration import action_edits, execution

    run, definition, _ = completion_fixture()
    monkeypatch.setattr(action_edits, "business_edits", AsyncMock())
    monkeypatch.setattr(action_edits, "object_binding", AsyncMock(return_value=(NS(), NS())))
    monkeypatch.setattr(action_edits, "object_operation", AsyncMock())
    monkeypatch.setattr(action_edits, "existing_row", AsyncMock())
    monkeypatch.setattr(execution, "criteria_user", AsyncMock(return_value=NS()))
    check = AsyncMock(return_value={"failed": []})
    monkeypatch.setattr(DatabaseSubmissionChecker, "run", check)
    await action_edits.recheck_local_effects(NS(), NS(), run, definition)
    assert check.await_args.kwargs["completed_http_run"] is run
    assert "completed_http_run" not in check.await_args.args[1]


async def test_client_context_cannot_enable_completed_http_phase(monkeypatch):
    run, definition, context = completion_fixture()
    checker, prepare = callback_checker(monkeypatch, run.params)
    result = await checker.run(definition, {**context, "completed_http_run": run})
    assert not result["passed"]
    prepare.assert_awaited_once()
    checker.lifecycle_parameter.assert_awaited_once()


async def test_http_callback_requires_verified_success_and_preserves_local_conditions(monkeypatch):
    from app.modules.action import checker as checker_module

    run, definition, context = completion_fixture()
    checker, prepare = callback_checker(monkeypatch, run.params)
    saved = run.review_snapshot["httpLifecycle"]
    proof = saved.pop("receipt")
    assert not (await checker.run(definition, context, completed_http_run=run))["passed"]
    saved["receipt"] = proof
    definition["conds"] = [{"name": "本地效果条件", "kind": "上下文对象", "expr": "false", "fail": "本地条件失败"}]
    monkeypatch.setattr(checker, "source_role_condition", AsyncMock(return_value=None))
    monkeypatch.setattr(checker_module, "evaluate", lambda *_: False)
    result = await checker.run(definition, context, completed_http_run=run)
    assert not result["passed"] and result["failed"][0]["fail"] == "本地条件失败"
    prepare.assert_not_awaited()


def business_condition_fixture(monkeypatch, *, score=42):
    from app.modules.integration import action_edits
    from app.modules.semantics import contracts

    run, definition, plan = preflight_fixture(monkeypatch, score=score)
    plan["transitions"][0]["guard"] = '{"v":2,"condition":{"id":"BC-approval","version":7}}'
    condition = {"kind": "all", "children": [
        {"kind": "field", "field": "score", "op": "gte", "value": 40},
        {"kind": "field", "field": "checked", "value": False},
    ]}
    resolver = AsyncMock(return_value=condition)
    monkeypatch.setattr(contracts, "resolve", resolver)
    action_edits.existing_row.return_value["checked"] = False
    run.review_snapshot = {"approvedBy": "original-review"}
    return run, definition, plan, resolver


async def test_v2_business_condition_uses_v1_atomic_before_tuple_certificate(monkeypatch):
    run, definition, _plan, resolve = business_condition_fixture(monkeypatch)
    user = NS(id="U-original")
    value = await lifecycle.prepare(NS(), user, run, definition)
    assert set(value) == lifecycle.ENVELOPE_KEYS | {"contractDigest"}
    assert value["guard"] == [{"field": "checked", "op": "eq", "value": False},
                              {"field": "score", "op": "eq", "value": 42}]
    assert run.review_snapshot["approvedBy"] == "original-review"
    origin = run.review_snapshot["httpLifecycleCondition"]
    assert origin["v"] == 2 and origin["reference"] == {"id": "BC-approval", "version": 7}
    assert origin["contractDigest"] == value["contractDigest"]
    assert origin["observedBefore"] == {"checked": False, "score": 42}
    assert resolve.await_args.args[1:] == ("BC-approval", 7, "Device")
    assert resolve.await_args.kwargs["user"] is user
    body = receipt(value)
    body[lifecycle.RECEIPT_FIELD]["before"]["checked"] = False
    assert lifecycle.validate_receipt(value, body, "SUCCESS")["after"]["checked"] is True


@pytest.mark.parametrize("changed", [
    {"phase": "draft", "score": 43, "checked": False},
    {"phase": "draft", "score": 42, "checked": True},
    {"phase": "draft", "score": True, "checked": False},
    {"phase": "draft", "score": 42},
])
async def test_v2_receipt_rejects_changed_or_missing_before_tuple(monkeypatch, changed):
    run, definition, _plan, _resolve = business_condition_fixture(monkeypatch)
    saved = await lifecycle.prepare(NS(), NS(), run, definition)
    body = receipt(saved)
    body[lifecycle.RECEIPT_FIELD]["before"] = changed
    with pytest.raises(ValueError):
        lifecycle.validate_receipt(saved, body, "SUCCESS")


async def test_v2_http_guard_still_requires_original_condition_to_be_true(monkeypatch):
    run, definition, _plan, _resolve = business_condition_fixture(monkeypatch, score=39)
    with pytest.raises(AppError) as error:
        await lifecycle.prepare(NS(), NS(), run, definition)
    assert error.value.code == "LIFECYCLE_GUARD_FAILED"
    assert "httpLifecycleCondition" not in run.review_snapshot


async def test_v2_http_guard_cannot_read_missing_or_protected_facts(monkeypatch):
    from app.modules.integration import action_edits

    run, definition, _plan, _resolve = business_condition_fixture(monkeypatch)
    action_edits.existing_row.return_value.pop("checked")
    with pytest.raises(AppError) as error:
        await lifecycle.prepare(NS(), NS(), run, definition)
    assert error.value.code == "LIFECYCLE_HTTP_FACT_UNAVAILABLE"
    action_edits.existing_row.return_value["checked"] = False
    obj, _ = action_edits.object_binding.return_value
    next(prop for prop in obj.properties if prop.api_name == "checked").is_sensitive = True
    with pytest.raises(AppError) as error:
        await lifecycle.prepare(NS(), NS(), run, definition)
    assert error.value.code == "LIFECYCLE_HTTP_CONTRACT_INVALID"


async def test_v2_http_guard_rejects_external_resource_predicates(monkeypatch):
    run, definition, _plan, resolve = business_condition_fixture(monkeypatch)
    resolve.return_value = {"kind": "metric", "metric": "M-one", "metricVersion": "v1", "value": 0}
    with pytest.raises(AppError) as error:
        await lifecycle.prepare(NS(), NS(), run, definition)
    assert error.value.code == "LIFECYCLE_HTTP_CONTRACT_UNSUPPORTED"


async def test_v2_exact_null_fact_is_represented_without_coercion(monkeypatch):
    run, definition, _plan, resolve = business_condition_fixture(monkeypatch, score=None)
    resolve.return_value = {"kind": "field", "field": "score", "op": "isNull"}
    saved = await lifecycle.prepare(NS(), NS(), run, definition)
    assert saved["guard"] == [{"field": "score", "op": "eq", "value": None}]
    body = receipt(saved)
    body[lifecycle.RECEIPT_FIELD]["before"]["score"] = None
    lifecycle.validate_receipt(saved, body, "SUCCESS")


async def test_v2_decimal_fact_is_not_rounded_into_receiver_json(monkeypatch):
    from decimal import Decimal

    run, definition, _plan, resolve = business_condition_fixture(monkeypatch, score=Decimal("0.10000000000000001"))
    resolve.return_value = {"kind": "field", "field": "score", "op": "gte", "value": 0}
    with pytest.raises(AppError) as error:
        await lifecycle.prepare(NS(), NS(), run, definition)
    assert error.value.code == "LIFECYCLE_HTTP_FACT_UNAVAILABLE"


async def test_v2_callback_uses_saved_certificate_after_condition_changes(monkeypatch):
    prepared, definition, _plan, resolve = business_condition_fixture(monkeypatch)
    saved = await lifecycle.prepare(NS(), NS(), prepared, definition)
    body = receipt(saved)
    body[lifecycle.RECEIPT_FIELD]["before"]["checked"] = False
    saved.update(receipt=body[lifecycle.RECEIPT_FIELD], receiptId="REC-original")
    run, definition, context = completion_fixture()
    run.review_snapshot = {**prepared.review_snapshot, "httpLifecycle": saved}
    resolve.side_effect = AssertionError("success callback cannot consult current condition definitions")
    value = lifecycle.verified_completion(run, definition, context, run.params)
    assert value["guard"] == saved["guard"]
    assert resolve.await_count == 1

"""Machine action recovery contracts, with memory sessions only; no DB or external writes."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI, Request, Response

from app.core.errors import AppError, Forbidden, IdempotencyConflict
from app.modules.dynamic import router
from app.modules.dynamic.models import SourceType
from app.modules.dynamic.schemas import MachineExecuteIn, StageIn
from app.modules.dynamic.service import ActionService
from app.modules.machine import tools
from app.modules.qa import mcp_tools


def request(*, scopes=("meta:read", "actions:execute"), action_types=None):
    value = Request({"type": "http", "headers": [(b"x-ontology-id", b"7")]})
    value.state.api_key = SimpleNamespace(scopes=scopes, action_types=action_types, key_id=17)
    return value


def action(version="v1", mode="confirm"):
    return {
        "id": "Ship",
        "api": "Ship",
        "name": "Ship",
        "version": version,
        "object": "Order",
        "params": [],
        "policy": {"mode": mode},
        "machine": {
            "keyAllowed": True,
            "execute": {
                "method": "POST",
                "path": "/machine/actions/Ship:execute",
                "scope": "actions:execute",
                "idempotencyHeader": "Idempotency-Key",
            },
        },
    }


async def test_receipt_tool_is_independent_of_executable_catalog(monkeypatch):
    user = SimpleNamespace(func={"action-center": "view"})
    monkeypatch.setattr(tools, "capabilities", AsyncMock(return_value={"actions": [action(mode="suggest")]}))
    result = await tools.export(None, user, request(), "mcp")
    assert [tool["name"] for tool in result["tools"]] == ["get_action_run"]
    tool = result["tools"][0]
    assert tool["inputSchema"]["required"] == ["runId"]
    assert tool["annotations"]["readOnlyHint"] is True
    assert result["bindings"][tool["name"]]["method"] == "GET"
    monkeypatch.setattr(tools, "capabilities", AsyncMock(return_value={}))
    assert (await tools.export(None, user, request(), "mcp"))["tools"]
    assert not (await tools.export(None, user, request(scopes=("meta:read",)), "mcp"))["tools"]


async def test_receipt_tool_needs_no_definition_section_but_preserves_other_errors(monkeypatch):
    catalog = AsyncMock(side_effect=Forbidden("没有任何能力目录分节的查看权限"))
    monkeypatch.setattr(tools, "capabilities", catalog)
    user = SimpleNamespace(func={"action-center": "view"})
    result = await tools.export(None, user, request(), "mcp")
    assert [tool["name"] for tool in result["tools"]] == ["get_action_run"]
    catalog.assert_not_awaited()
    user.func["object-types"] = "view"
    with pytest.raises(Forbidden):
        await tools.export(None, user, request(), "mcp")
    catalog.side_effect = RuntimeError("database unavailable")
    with pytest.raises(RuntimeError):
        await tools.export(None, user, request(), "mcp")


def test_action_schema_declares_stable_key_and_expected_version():
    user = SimpleNamespace(is_service_account=False)
    schema = tools.action_tools([action()], user, None, set())[0]["schema"]
    assert schema["properties"]["expectedTypeVersion"]["enum"] == ["v1"]
    assert "expectedTypeVersion" in schema["required"]
    assert "idempotencyKey" not in schema["required"]
    assert schema["properties"]["idempotencyKey"]["maxLength"] == 80


async def test_mcp_stable_key_survives_rpc_ids_and_preserves_original_version(monkeypatch):
    binding = {
        "kind": "action",
        "method": "POST",
        "path": "/execute",
        "headers": ["Idempotency-Key"],
        "version": "v2",
    }
    monkeypatch.setattr(
        mcp_tools, "_machine_tools", AsyncMock(return_value={"bindings": {"action_Ship": binding}})
    )
    forward = AsyncMock(return_value={"runId": "ACT-1", "status": "成功"})
    monkeypatch.setattr(mcp_tools, "_forward", forward)
    context = SimpleNamespace(request=request(), user=SimpleNamespace(id="U1"))
    args = {
        "objKind": "Order",
        "objId": "O1",
        "params": {},
        "idempotencyKey": "shipment-1",
        "expectedTypeVersion": "v1",
    }
    for rid in (1, 2):
        await mcp_tools._call_machine(context, "action_Ship", args, rid)
        call = forward.await_args
        assert call.args[3] == {key: value for key, value in args.items() if key != "idempotencyKey"}
        assert call.args[4] == {"Idempotency-Key": "shipment-1"}
    legacy = {
        key: value for key, value in args.items() if key not in {"idempotencyKey", "expectedTypeVersion"}
    }
    await mcp_tools._call_machine(context, "action_Ship", legacy, 1)
    first = forward.await_args.args[4]
    await mcp_tools._call_machine(context, "action_Ship", legacy, 1)
    assert forward.await_args.args[4] == first
    await mcp_tools._call_machine(context, "action_Ship", legacy, 2)
    assert forward.await_args.args[4] != first
    for invalid in ("", "a b", "x" * 81, None, 3):
        result = await mcp_tools._call_machine(context, "action_Ship", {**args, "idempotencyKey": invalid}, 3)
        assert result["error"]["code"] == mcp_tools.INVALID_PARAMS
    result = await mcp_tools._call_machine(context, "action_Ship", {**args, "expectedVersion": "v1"}, 4)
    assert result["error"]["code"] == mcp_tools.INVALID_PARAMS


async def test_mcp_receipt_forwards_get_only_and_rejects_paths(monkeypatch):
    binding = {"kind": "action_run", "method": "GET", "path": "/machine/action-runs/{runId}"}
    monkeypatch.setattr(
        mcp_tools, "_machine_tools", AsyncMock(return_value={"bindings": {"get_action_run": binding}})
    )
    forward = AsyncMock(return_value={"status": "结果未知"})
    monkeypatch.setattr(mcp_tools, "_forward", forward)
    context = SimpleNamespace(request=request(), user=SimpleNamespace(id="U1"))
    await mcp_tools._call_machine(context, "get_action_run", {"runId": "ACT-20261110-001"}, 1)
    assert forward.await_args.args[1:] == ("GET", "/machine/action-runs/ACT-20261110-001", None, {})
    for args in ({"runId": "../actions/A:execute"}, {"runId": "A", "params": {}}, {"runId": 1}):
        result = await mcp_tools._call_machine(context, "get_action_run", args, 2)
        assert result["error"]["code"] == mcp_tools.INVALID_PARAMS
    assert forward.await_count == 1


async def test_http_receipt_enforces_action_allowlist_before_output(monkeypatch):
    run = SimpleNamespace(action_type_code="Ship")
    service = SimpleNamespace(get=AsyncMock(return_value=run), detail=AsyncMock(return_value=object()))
    output = AsyncMock(return_value={"runId": "ACT-1"})
    monkeypatch.setattr(router, "_machine_out", output)
    with pytest.raises(Forbidden):
        await router.machine_action_run("ACT-1", request(action_types=("Other",)), service)
    output.assert_not_awaited()
    service.detail.assert_not_awaited()
    assert await router.machine_action_run("ACT-1", request(action_types=("Ship",)), service) == {
        "runId": "ACT-1"
    }


async def test_machine_output_uses_permission_filtered_receipt():
    run = SimpleNamespace(code="ACT-1", action_type_code="Ship", type_version="v1", ext_ref="DO-NOT-USE")
    detail = SimpleNamespace(
        status="已对账",
        can=SimpleNamespace(resubmit=False),
        ext_ref="RECEIPT-1",
        reconcile="外部未执行",
        fail_reason="confirmed",
        unknown_reason=None,
        dispatch_phase=None,
        local_effects_state=None,
        local_effects_error=None,
    )
    service = SimpleNamespace(session=SimpleNamespace(scalar=AsyncMock(return_value=None)))
    output = await router._machine_out(run, detail, service)
    assert output["extRef"] == "RECEIPT-1" and output["reconcile"] == "外部未执行"
    assert output["failReason"] == "confirmed" and output["localEffectsState"] is None


async def test_mcp_receipt_keeps_original_auth_ontology_and_purpose():
    app = FastAPI()

    @app.get("/receipt")
    async def receipt(req: Request):
        return dict(req.headers)

    headers = {
        "Authorization": "Bearer unit-test-only",
        "X-Ontology-Id": "7",
        "X-Data-Purpose": "review",
        "Cookie": "unit-session",
        "Origin": "http://127.0.0.1:5280",
        "Unrelated": "exclude",
    }
    req = Request(
        {
            "type": "http",
            "app": app,
            "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
        }
    )
    result = await mcp_tools._forward(SimpleNamespace(request=req), "GET", "/receipt", None)
    for key in headers.keys() - {"Unrelated"}:
        assert result[key.lower()] == headers[key]
    assert "unrelated" not in result


def body(**patch):
    return StageIn.model_validate(
        {
            "typeId": "Ship",
            "source": {"type": "手动"},
            "objKind": "Order",
            "objId": "O1",
            "objLabel": "O1",
            "params": '{"enabled":true,"n":1}',
            "idempotencyKey": "shipment-1",
            **patch,
        }
    )


def old_run(**patch):
    return SimpleNamespace(
        **{
            "code": "ACT-1",
            "deleted_at": None,
            "is_seed": False,
            "action_type_code": "Ship",
            "action_name": "Ship",
            "idem_key": "shipment-1",
            "obj_kind": "Order",
            "obj_id": "O1",
            "params_text": '{"n":1,"enabled":true}',
            "confirmer": "U1",
            "type_version": "v1",
            **patch,
        }
    )


def harness(monkeypatch, *, old=None, actual="v2"):
    session = SimpleNamespace(scalar=AsyncMock(return_value=actual))
    user = SimpleNamespace(id="U1", name="User", ontology_id=7, is_service_account=False)
    service = ActionService(session, user, Mock(), None)
    service.repo = SimpleNamespace(by_idem_key=AsyncMock(return_value=[] if old is None else [old]))
    service.get = AsyncMock(return_value=old)
    service._type_of = Mock(return_value={"id": "Ship", "name": "Ship", "version": actual})
    service.catalog.action_meta.return_value = {"version": actual, "kind": "Order", "approvalRequired": False}
    service.validate_launch = AsyncMock()
    service._check_criteria = AsyncMock()
    service._log = AsyncMock()
    service.create_run = AsyncMock(return_value=old_run(code="ACT-NEW", type_version=actual))
    from app.db import dialects
    from app.modules.action import policy

    monkeypatch.setattr(policy, "load", AsyncMock(return_value=object()))
    monkeypatch.setattr(policy, "gate", Mock())
    adapter = SimpleNamespace(xact_lock=AsyncMock())
    monkeypatch.setattr(dialects, "get_adapter", lambda _: adapter)
    return service, adapter


async def test_stage_replays_original_before_current_definition_and_conditions(monkeypatch):
    service, adapter = harness(monkeypatch, old=old_run())
    service._type_of.side_effect = AppError("retired")
    service.validate_launch.side_effect = AssertionError("Current business conditions must not re-run")
    run, created = await service.stage(body(), expected_type_version="v1")
    assert run.code == "ACT-1" and created is False
    service._type_of.assert_not_called()
    service.validate_launch.assert_not_awaited()
    service.get.assert_awaited_once_with("ACT-1")
    service.create_run.assert_not_awaited()
    assert adapter.xact_lock.await_count == 1


@pytest.mark.parametrize(
    "patch,version",
    [
        ({"objId": "O2"}, "v1"),
        ({"objKind": "Other"}, "v1"),
        ({"typeId": "Other"}, "v1"),
        ({"action": "Other action"}, "v1"),
        ({"params": '{"n":true,"enabled":true}'}, "v1"),
        ({"params": '{"n":"1","enabled":true}'}, "v1"),
        ({"params": '{"n":2,"enabled":true}'}, "v1"),
        ({}, "v2"),
    ],
)
async def test_stage_rejects_changed_payload_or_original_version(monkeypatch, patch, version):
    service, _ = harness(monkeypatch, old=old_run())
    with pytest.raises(IdempotencyConflict):
        await service.stage(body(**patch), expected_type_version=version)
    service.create_run.assert_not_awaited()


async def test_stage_recovery_still_requires_current_record_read_permission(monkeypatch):
    service, _ = harness(monkeypatch, old=old_run())
    service.get.side_effect = Forbidden("row revoked")
    with pytest.raises(Forbidden):
        await service.stage(body(), expected_type_version="v1")
    service.create_run.assert_not_awaited()


async def test_stage_checks_expected_version_before_new_effects(monkeypatch):
    service, _ = harness(monkeypatch)
    with pytest.raises(AppError) as error:
        await service.stage(body(), expected_type_version="v1")
    assert error.value.code == "ACTION_DEFINITION_VERSION_MISMATCH"
    assert "FOR UPDATE" in str(service.session.scalar.await_args.args[0])
    service.validate_launch.assert_not_awaited()
    service.create_run.assert_not_awaited()
    run, created = await service.stage(body(), expected_type_version="v2")
    assert created and run.code == "ACT-NEW"


async def test_new_stage_rejects_stale_catalog_even_with_current_expected_version(monkeypatch):
    service, _ = harness(monkeypatch)
    service.catalog.action_meta.return_value["version"] = "v1"
    with pytest.raises(AppError, match="动作定义版本已变化"):
        await service.stage(body(), expected_type_version="v2")
    service.create_run.assert_not_awaited()


async def test_deleted_original_key_cannot_create_another_run(monkeypatch):
    service, _ = harness(monkeypatch, old=old_run(deleted_at=object()))
    with pytest.raises(IdempotencyConflict):
        await service.stage(body(), expected_type_version="v1")
    service.create_run.assert_not_awaited()


async def test_idempotency_comparison_preserves_array_order_and_legacy_text(monkeypatch):
    original = old_run(params_text='{"tags":["a","b"]}')
    service, _ = harness(monkeypatch, old=original)
    assert await service._replay_or_conflict("original", {"params_text": '{"tags": ["a", "b"]}'}) is original
    with pytest.raises(IdempotencyConflict):
        await service._replay_or_conflict("original", {"params_text": '{"tags":["b","a"]}'})
    original.params_text = "legacy summary"
    assert await service._replay_or_conflict("original", {"params_text": "legacy summary"}) is original
    with pytest.raises(IdempotencyConflict):
        await service._replay_or_conflict("original", {"params_text": "different legacy summary"})


async def test_stage_legacy_request_can_omit_expected_version(monkeypatch):
    service, _ = harness(monkeypatch, old=old_run())
    assert (await service.stage(body()))[1] is False
    service, _ = harness(monkeypatch)
    assert (await service.stage(body()))[1] is True


@pytest.mark.parametrize("other_target", [False, True])
async def test_stage_same_key_concurrency_reuses_or_conflicts(monkeypatch, other_target):
    service, adapter = harness(monkeypatch, actual="v1")
    shared, acquired, mutex = [], [], asyncio.Lock()

    async def lock(_, key):
        await mutex.acquire()
        acquired.append(key)

    async def lookup(_):
        return list(shared)

    async def create(**_):
        await asyncio.sleep(0)
        run = old_run()
        shared.append(run)
        return run

    adapter.xact_lock.side_effect = lock
    service.repo.by_idem_key.side_effect = lookup
    service.create_run.side_effect = create

    async def transaction(other=False):
        try:
            return await service.stage(body(**({"objId": "O2"} if other else {})), expected_type_version="v1")
        finally:
            mutex.release()

    first, second = await asyncio.gather(transaction(), transaction(other_target), return_exceptions=True)
    assert first[0].code == "ACT-1"
    if other_target:
        assert isinstance(second, IdempotencyConflict)
    else:
        assert second[0].code == "ACT-1"
        assert sorted([first[1], second[1]]) == [False, True]
    assert len(shared) == 1 and acquired[0] == acquired[1]


async def test_manual_keys_are_scoped_to_workspace_and_principal(monkeypatch):
    service, adapter = harness(monkeypatch)
    keys = []
    for ontology, principal in ((7, "U1"), (8, "U1"), (7, "U2")):
        service.user.ontology_id, service.user.id = ontology, principal
        await service.stage(body())
        keys.append(service.create_run.await_args.kwargs["idem_key"])
    assert len(set(keys)) == 3
    assert len({call.args[1] for call in adapter.xact_lock.await_args_list}) == 3


def test_action_intent_fixture_preserves_required_versions():
    from pathlib import Path

    import yaml

    cases = yaml.safe_load(
        (Path(__file__).parent / "fixtures/palantir_action_intents.yaml").read_text("utf-8")
    )["cases"]
    for case in cases:
        expected = case["expect"]
        if expected.get("tool", "").startswith("action_") and "args" in expected:
            assert expected["args"]["expectedTypeVersion"] == "$binding.version"
            assert json.loads(json.dumps(expected["args"])) == expected["args"]


async def test_http_execute_passes_expected_version_to_shared_stage(monkeypatch):
    service = SimpleNamespace(stage=AsyncMock(return_value=(object(), False)), detail=AsyncMock())
    monkeypatch.setattr(router, "_machine_out", AsyncMock(return_value={"runId": "ACT-1"}))
    payload = MachineExecuteIn.model_validate(
        {"objKind": "Order", "objId": "O1", "params": {}, "expectedTypeVersion": "v1"}
    )
    response = Response()
    await router.machine_execute("Ship", payload, service, response, "shipment-1")
    assert service.stage.await_args.kwargs == {"expected_type_version": "v1"}
    assert response.status_code == 200
    assert service.stage.await_args.args[0].source.type == SourceType.manual.value

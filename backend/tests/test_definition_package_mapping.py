"""Regression for malformed mappings at the package preflight boundary."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.modules.delivery import service
from app.modules.delivery.contracts import references


@pytest.mark.asyncio
async def test_preflight_rejects_non_object_mapping(monkeypatch):
    monkeypatch.setattr(service, "access", lambda *args: None)
    monkeypatch.setattr(service, "validate_manifest", lambda manifest: ["function/FN-001"])
    with pytest.raises(AppError) as exc:
        await service.preflight(None, None, {}, {"function/FN-001": "bad"})
    assert exc.value.code == "PACKAGE_MAPPING_INVALID"


@pytest.mark.asyncio
async def test_preflight_reports_invalid_object_primary_key(monkeypatch):
    monkeypatch.setattr(service, "access", lambda *args: None)
    monkeypatch.setattr(service, "check_func", lambda *args: None)
    monkeypatch.setattr(service, "validate_manifest", lambda manifest: ["object/example"])

    async def inventory(*args):
        return []

    monkeypatch.setattr(service, "inventory", inventory)
    manifest = {"digest": "test", "nodes": {"object/example": {
        "target": "object", "id": "example", "draft": {"pk": "missing", "properties": [{"api": "id"}]},
    }}}
    result = await service.preflight(None, None, manifest, {})
    assert result["blocked"]
    assert "主键" in result["rows"][0]["problem"]


def test_typed_reference_must_be_visible():
    with pytest.raises(AppError) as exc:
        references("relation", {"from": "missing", "to": "known"}, {("object", "known"): {"object/known"}})
    assert exc.value.code == "PACKAGE_DEPENDENCY_MISSING"


@pytest.mark.asyncio
async def test_binding_cannot_override_definition():
    with pytest.raises(AppError) as exc:
        await service.package_binding(None, None, {"draft": {}}, {"binding": {"targetKind": "other"}}, "action")
    assert exc.value.code == "PACKAGE_MAPPING_INVALID"


@pytest.mark.asyncio
async def test_preflight_blocks_duplicate_target_ids(monkeypatch):
    monkeypatch.setattr(service, "access", lambda *args: None)
    monkeypatch.setattr(service, "check_func", lambda *args: None)
    monkeypatch.setattr(service, "validate_manifest", lambda manifest: ["object/a", "object/b"])

    async def inventory(*args):
        return []

    monkeypatch.setattr(service, "inventory", inventory)
    nodes = {key: {"target": "object", "id": key[-1], "draft": {"pk": "id", "properties": [{"api": "id"}]}}
             for key in ("object/a", "object/b")}
    result = await service.preflight(None, None, {"digest": "test", "nodes": nodes},
                                     {key: {"targetId": "same"} for key in nodes})
    assert result["blocked"]
    assert "重复" in result["rows"][1]["problem"]


@pytest.mark.asyncio
@pytest.mark.parametrize("modes,blocked", [
    (("update", "update"), True), (("update", "reuse"), True),
    (("reuse", "update"), True), (("reuse", "reuse"), False),
])
async def test_preflight_rejects_overlapping_writes_but_allows_shared_reuse(monkeypatch, modes, blocked):
    monkeypatch.setattr(service, "access", lambda *args: None)
    monkeypatch.setattr(service, "check_func", lambda *args: None)
    keys = ["metric/source-a", "metric/source-b"]
    monkeypatch.setattr(service, "validate_manifest", lambda manifest: keys)

    async def inventory(*args):
        return [{"key": "metric/shared", "target": "metric", "api": "shared"}]

    async def read(*args):
        return {"draft": {"formula": "1"}}

    async def binding(*args):
        return {}, {}, None

    monkeypatch.setattr(service, "inventory", inventory)
    monkeypatch.setattr(service, "read_node", read)
    monkeypatch.setattr(service, "package_binding", binding)
    manifest = {"digest": "test", "nodes": {key: {
        "target": "metric", "id": key.split("/")[1], "draft": {"formula": str(index + 2)}}
        for index, key in enumerate(keys)}}
    mapping = {key: {"mode": mode, "targetId": "shared"} for key, mode in zip(keys, modes, strict=True)}
    result = await service.preflight(None, None, manifest, mapping)
    assert result["blocked"] is blocked
    assert bool(result["rows"][1]["problem"]) is blocked


@pytest.mark.asyncio
@pytest.mark.parametrize("dependency,formula,expected", [
    ({"target": "object", "id": "orders", "draft": {"name": "订单", "api": "Order"}},
     'SUM("订单".amount)', 'SUM("target_orders".amount)'),
    ({"target": "metric", "id": "sales", "draft": {"name": "营业额"}},
     "METRIC('营业额', 'v2')", "METRIC('target_sales', 'v5')"),
])
async def test_install_remaps_display_name_dependencies_from_saved_receipts(monkeypatch, dependency, formula, expected):
    previous = f"{dependency['target']}/{dependency['id']}"
    key = "metric/combined"
    row = SimpleNamespace(code="PKG-test", name="test", state="pending", lock_version=1, error=None,
        manifest={"nodes": {previous: dependency, key: {"target": "metric", "id": "combined", "draft": {"formula": formula}}}},
        mapping={}, receipts={previous: {"targetId": f"target_{dependency['id']}", "definitionVersion": "v5"}})
    saved = {}

    @asynccontextmanager
    async def transaction():
        yield

    async def noop(*args):
        pass

    async def binding(*args):
        return {}, {}, "unused"

    async def apply(session, user, target, target_id, draft, fields):
        saved.update(draft)
        return {"targetId": "target_combined"}

    async def read(*args):
        previous_target = f"{dependency['target']}/target_{dependency['id']}"
        return {"definitionVersion": "v5" if args[-1] == previous_target else "v1", "draft": dict(saved)}

    monkeypatch.setattr(service, "access", lambda *args: None)
    monkeypatch.setattr(service, "validate_manifest", lambda manifest: [previous, key])
    monkeypatch.setattr(service, "write_locks", noop)
    monkeypatch.setattr(service, "package_binding", binding)
    monkeypatch.setattr(service, "apply_definition_draft", apply)
    monkeypatch.setattr(service, "read_node", read)
    result = await service.advance_install(SimpleNamespace(begin_nested=transaction, flush=noop), None, row)
    assert result["state"] == "complete"
    assert saved["formula"] == expected


@pytest.mark.asyncio
async def test_branch_edit_hides_snapshot_after_another_module_permission_is_withdrawn(monkeypatch):
    from app.modules.delivery import router

    row = SimpleNamespace(base={"object/orders": {"target": "object"}, "function/FN-old": {"target": "function"}},
                          changes={}, state="open", lock_version=1)

    async def get_row(*args):
        return row

    monkeypatch.setattr(service, "access", lambda *args: None)
    monkeypatch.setattr(service, "get_row", get_row)
    body = router.BranchChangeIn(lockVersion=1, key="object/orders", patch={"name": "新名称"})
    user = SimpleNamespace(func={"object-types": "manage", "functions": "none"})
    with pytest.raises(AppError) as exc:
        await router.change_branch("BR-test", body, None, user)
    assert exc.value.status_code == 403
    assert exc.value.details["page"] == "functions"
    assert row.changes == {}


@pytest.mark.asyncio
async def test_branch_edit_preserves_unchanged_legacy_simulation(monkeypatch):
    from app.modules.delivery import router

    key = "action/example"
    original = {"desc": "旧说明", "simulation": ""}
    row = SimpleNamespace(code="BR-test", name="test", state="open", lock_version=1, receipt={},
                          base={key: {"target": "action", "draft": original}}, changes={})

    async def get_row(*args):
        return row

    async def flush():
        return None

    monkeypatch.setattr(service, "access", lambda *args: None)
    monkeypatch.setattr(service, "get_row", get_row)
    body = router.BranchChangeIn(lockVersion=1, key=key, patch={**original, "desc": "新说明"})
    user = SimpleNamespace(func={"action-types": "manage"})
    await router.change_branch(row.code, body, SimpleNamespace(flush=flush), user)

    assert row.changes[key] == {"desc": "新说明", "simulation": ""}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["reuse", "update"])
async def test_install_rechecks_reviewed_dependency_before_reusing_or_updating(monkeypatch, mode):
    key = "metric/sales"
    row = SimpleNamespace(code="PKG-test", name="test", state="pending", lock_version=1, error=None,
        manifest={"nodes": {key: {"target": "metric", "id": "sales", "draft": {"formula": "1"}}}},
        mapping={key: {"mode": mode, "targetId": "sales", "baseDigest": service.digest({"formula": "1"})}},
        receipts={})

    @asynccontextmanager
    async def transaction():
        yield

    async def noop(*args):
        pass

    async def binding(*args):
        return {}, {}, "unused"

    async def read(*args):
        return {"draft": {"formula": "2"}}

    monkeypatch.setattr(service, "access", lambda *args: None)
    monkeypatch.setattr(service, "validate_manifest", lambda manifest: [key])
    monkeypatch.setattr(service, "write_locks", noop)
    monkeypatch.setattr(service, "package_binding", binding)
    monkeypatch.setattr(service, "read_node", read)
    result = await service.advance_install(SimpleNamespace(begin_nested=transaction, flush=noop), None, row)
    assert result["state"] == "failed"
    assert result["error"]["code"] == "PACKAGE_TARGET_CHANGED"
    assert result["receipts"] == {}

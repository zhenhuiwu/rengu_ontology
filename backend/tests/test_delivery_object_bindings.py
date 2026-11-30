"""Pure package binding contracts (no database or external connector)."""

from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.modules.data import external_mirror
from app.modules.delivery import object_bindings as bindings


def sample():
    draft = {"pk": "key", "properties": [{"api": "key", "type": "string", "source": "old"},
                                         {"api": "qty", "type": "integer", "source": "count"},
                                         {"api": "note", "type": "string"},
                                         {"api": "hidden", "type": "string", "sensitive": True}]}
    grant = {"kind": "dataBinding", "object": "item", "mode": "managed", "primaryKey": "key",
             "readProperties": ["key", "qty"], "writeProperties": ["qty"]}
    return {"id": "item", "target": "object", "draft": draft, "requirements": [grant]}, grant


def test_external_and_managed_grants_do_not_expand_by_switching_storage():
    node, req = sample()
    current = {"mode": "managed", "readProperties": ["key", "note"], "writeProperties": ["note"]}
    assert bindings._projection(node, bindings._requirement(node), {}, current) == (["key"], [])
    for grants in ({"readProperties": ["key", "hidden"]}, {"writeProperties": ["note"]}):
        with pytest.raises(AppError):
            bindings._projection(node, req, grants, current)
    req["mode"] = "select"
    req["readProperties"], req["writeProperties"] = [], []
    with pytest.raises(AppError):
        bindings._projection(node, req, {}, None)
    assert bindings._projection(node, req, {"readProperties": ["key", "note"]}, None) == (["key", "note"], [])
    del req["readProperties"]
    with pytest.raises(AppError, match="重新导出"):
        bindings._requirement(node)


def test_read_scope_uses_the_persisted_binding_and_omits_hidden_and_transformed_properties():
    def prop(api, *, sensitive=False, transform=None):
        return SimpleNamespace(api_name=api, source_column="source_" + api, backing_column="local_" + api,
                               visibility="normal", is_sensitive=sensitive, transform=transform)
    obj = SimpleNamespace(properties=[prop("key"), prop("qty"), prop("hidden", sensitive=True),
                                      prop("derived", transform="sum"), prop("not_granted")])
    row = SimpleNamespace(read_columns=["local_key", "local_qty", "local_hidden", "local_derived"],
                          write_columns=["local_qty", "local_hidden"])
    assert bindings._logical_grants(obj, row) == (["key", "qty"], ["qty"])
    row.read_columns = ["source_key", "source_hidden"]
    assert bindings._logical_grants(obj, row, external=True) == (["key"], [])


def test_target_column_remap_verifies_pk_type_view_declaration_and_target_scope():
    node, _ = sample()
    incoming = {"columns": {"key": "sku"}}
    cols = [{"name": name, "type": kind, "nullable": False}
            for name, kind in (("sku", "string"), ("count", "integer"), ("note", "string"), ("hidden", "string"))]
    table = {"kind": "table", "mode": "external", "primaryKey": ["sku"], "columns": cols}
    assert bindings._mapped_columns(node, incoming, table, ["key", "qty"])["key"] == "sku"
    for changed in ({**table, "primaryKey": ["sku", "count"]}, {**table, "kind": "view"},
                    {**table, "columns": [cols[0], {**cols[1], "type": "decimal"}, *cols[2:]]}):
        with pytest.raises(AppError):
            bindings._mapped_columns(node, incoming, changed, ["key", "qty"])
    local = {**table, "mode": "local", "primaryKey": ["id"], "uniqueSets": [["ontology_id", "sku"]]}
    assert bindings._mapped_columns(node, incoming, local, ["key", "qty"])["qty"] == "count"
    assert bindings._mapped_columns(node, {**incoming, "declaredUniqueKey": "sku"},
                                     {**table, "kind": "view"}, ["key"])["key"] == "sku"


def test_initial_mirror_wakes_only_after_outer_commit_and_drops_rollback_hints(monkeypatch):
    dispatched = []
    monkeypatch.setattr(external_mirror, "_dispatch_delivery", lambda *args: dispatched.append(args))
    run = (12, "item", "operator", 4)
    transaction = SimpleNamespace(parent=None)
    pending = [(transaction, run)]
    session = SimpleNamespace(info={"delivery_mirror_dispatch": pending}, in_nested_transaction=lambda: True)
    external_mirror._dispatch_committed_delivery(session)
    assert not dispatched and session.info["delivery_mirror_dispatch"] is pending
    session.in_nested_transaction = lambda: False
    external_mirror._dispatch_committed_delivery(session)
    assert dispatched == [run] and not session.info
    session.info["delivery_mirror_dispatch"] = pending
    external_mirror._discard_rolled_back_delivery(session, transaction)
    external_mirror._dispatch_committed_delivery(session)
    assert dispatched == [run]
    session.info["delivery_mirror_dispatch"] = pending
    external_mirror._forget_delivery_hints(session, SimpleNamespace(parent=None))
    external_mirror._dispatch_committed_delivery(session)
    assert dispatched == [run]

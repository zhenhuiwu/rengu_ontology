"""Small pure compiler/mocked CAS regressions; no engines or runtime services are opened."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import sqlglot
from sqlalchemy import BigInteger, Column, MetaData, Numeric, String, Table
from sqlalchemy.dialects import postgresql
from sqlglot import exp

from app.common.object_identity import property_binding
from app.common.sql_guard import GovernedTable
from app.modules.data.object_composition import compose_binding


def mirror(code, name):
    table = Table(
        name,
        MetaData(),
        Column("__row", BigInteger),
        Column("__scope", BigInteger),
        Column("ID", String),
        Column("amount", Numeric),
    )
    return GovernedTable(
        table,
        code,
        {key: table.c[key] for key in ("ID", "amount")},
        ontology_id=8,
        projection=frozenset({"ID", "amount"}),
        storage_kind="mirror",
        aliases=(code,),
        row_identity="__row",
        scope_column="__scope",
        source_sql=(
            "SELECT id AS __row, ontology_id AS __scope, 'x' AS \"ID\", "
            "1::numeric AS amount FROM public.external_mirror_row WHERE ontology_id=8"
        ),
        source_metadata={"objectType": code, "mirrorCompleteness": "full", "mirrorRunId": 81},
    )


def compiled():
    main, child = mirror("Device", "device"), mirror("View", "device_view")
    prop = SimpleNamespace(
        api_name="viewTotal", source_column="", backing_column="local_ignored", display_name="视图总额"
    )
    obj = SimpleNamespace(code="Device", ontology_id=8, properties=[prop])
    spec = {
        "version": 2,
        "sources": [
            {
                "table": child.name,
                "objectType": "View",
                "mainKey": "ID",
                "joinKey": "ID",
                "cardinality": "many",
                "fields": {"viewTotal": {"column": "amount", "aggregate": "sum", "conflict": "reject"}},
            }
        ],
    }
    result = compose_binding(
        obj, main, ["ID", "amount"], spec, [child], scopes={"main": (None, {}), 0: (None, {})}
    )
    return result, main, child, prop


def test_native_master_preserves_identity_and_does_not_invent_public_table():
    result, main, _, prop = compiled()
    assert (result.name, result.storage_kind, result.row_identity, result.scope_column, result.aliases) == (
        main.name,
        "mirror",
        "__row",
        "__scope",
        ("Device",),
    )
    assert result.write_columns == frozenset()
    assert property_binding(prop, result) == "viewTotal"
    assert "viewTotal" in result.projection and "local_ignored" not in result.projection
    tree = sqlglot.parse_one(result.source_sql, read="postgres")
    assert {table.name for table in tree.find_all(exp.Table)} == {"external_mirror_row"}
    assert len(list(tree.find_all(exp.Sum))) == 1
    assert len(list(tree.find_all(exp.Group))) == 1
    assert [item["objectType"] for item in result.source_metadata["dataSources"]] == ["Device", "View"]


def test_native_master_and_child_scopes_are_inside_the_projection():
    result, main, child, prop = compiled()
    spec = {"version": 2, "sources": result.source_metadata["sources"]}
    obj = SimpleNamespace(code="Device", ontology_id=8, properties=[prop])
    scoped = compose_binding(
        obj,
        main,
        ["ID", "amount"],
        spec,
        [child],
        scopes={
            "main": ({"field": "ID", "op": "=", "value": "main_allowed"}, {}),
            0: ({"field": "ID", "op": "=", "value": "child_allowed"}, {}),
        },
    )
    assert "main_allowed" in scoped.source_sql and "child_allowed" in scoped.source_sql
    denied = compose_binding(obj, main, ["ID", "amount"], spec, [child])
    assert "false" in denied.source_sql.lower()


def test_composition_cas_does_not_change_native_generation(monkeypatch):
    from app.modules.admin import repo
    from app.modules.data import governed_router as api
    from app.modules.data import object_composition as composition

    row = SimpleNamespace(composition_version=3, lock_version=7)
    session = SimpleNamespace(
        info={},
        scalar=AsyncMock(side_effect=[SimpleNamespace(), row]),
        execute=AsyncMock(return_value=SimpleNamespace(rowcount=1)),
        expire=MagicMock(),
    )
    monkeypatch.setattr(api, "authorize", lambda user: None)
    monkeypatch.setattr(api, "get_adapter", lambda session: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(api, "_invalidate_bound", lambda *args: None)
    monkeypatch.setattr(api, "load_governed_tables", AsyncMock())
    monkeypatch.setattr(composition, "external_composition_available", AsyncMock(return_value=True))
    withdraw_facts = AsyncMock()
    monkeypatch.setattr(composition, "withdraw_composition_facts", withdraw_facts)
    monkeypatch.setattr(repo, "insert_audit", AsyncMock())
    user = SimpleNamespace(ontology_id=8, id="owner", name="owner")
    body = api.CompositionIn(compositionVersion=3, supplementary=None)
    result = asyncio.run(
        api.external_composition_save("Device", body, session, user, SimpleNamespace(client=None))
    )
    statement = session.execute.await_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assignments = sql.split(" SET ", 1)[1].split(" WHERE ", 1)[0]
    assert "composition_version" in assignments and "supplementary" in assignments
    assert "lock_version" not in assignments and "read_columns" not in assignments
    assert row.lock_version == 7 and result["compositionVersion"] == 4
    withdraw_facts.assert_awaited_once_with(session, "Device")


def test_unavailable_supplementary_view_keeps_action_binding_blocked_and_retains_reason(monkeypatch):
    from app.modules.data import object_composition as composition

    main = mirror("Device", "device")
    spec = {"version": 2, "sources": [{"objectType": "View"}]}
    session = SimpleNamespace(info={}, execute=AsyncMock(
        return_value=SimpleNamespace(all=lambda: [("Device", spec, 1)])), scalar=AsyncMock())
    monkeypatch.setattr(composition, "external_composition_available", AsyncMock(return_value=True))
    monkeypatch.setattr(composition, "source_write_columns", AsyncMock(return_value=[]))
    reason = "补充对象「View」未进入当前受控目录、来源表已变化或引用了主对象自身"
    monkeypatch.setattr(composition, "validate_composition", AsyncMock(side_effect=composition.invalid(reason)))
    available, blocked = asyncio.run(composition.load_mirror_compositions(session, 8, {"device": main}))
    assert not available and "Device" in blocked
    assert session.info["mirror_composition_issues"] == {"Device": reason}


def test_source_writer_filters_composed_columns(monkeypatch):
    from app.modules.data import object_composition as composition
    from app.modules.integration.source_database import native_writable_columns

    props = [
        SimpleNamespace(
            api_name=column,
            source_column=column,
            is_pk=False,
            is_sensitive=False,
            visibility="public",
            transform="",
        )
        for column in ("score", "view_score")
    ]
    obj = SimpleNamespace(properties=props, pk_property="", code="Device")
    monkeypatch.setattr(composition, "composed_readonly_columns", AsyncMock(return_value={"view_score"}))
    assert asyncio.run(native_writable_columns(None, obj)) == {"score"}

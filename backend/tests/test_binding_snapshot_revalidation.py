"""Pure/mocked cache regressions: no database connection or runtime service is opened."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Column, MetaData, String, Table, select

from app.common import sql_guard
from app.modules.qa import chain


def fixture(monkeypatch):
    monkeypatch.setattr(sql_guard, "_BOUND_VERSION", {})
    table = Table("office_device", MetaData(), Column("ID", String), Column("status", String))
    mapping = sql_guard.GovernedTable(
        table, "Device", {c.name: c for c in table.c}, ontology_id=8, projection=frozenset({"ID", "status"})
    )
    reader = SimpleNamespace(
        info={"ontology_id": 8, "governed_dynamic": {table.name: mapping}, "governed_loaded": (8, 0)},
        new=[],
        dirty=[],
        deleted=[],
        execute=AsyncMock(),
        scalar=AsyncMock(),
        flush=AsyncMock(),
    )
    sql_guard._store_bound(reader, 8, ["Device"])
    return reader, mapping


def test_other_transaction_and_ttl_do_not_erase_metadata_snapshot(monkeypatch):
    reader, mapping = fixture(monkeypatch)
    sql_guard._invalidate_bound(SimpleNamespace(info={}), 8)
    hit = reader.info["governed_binding"]
    reader.info["governed_binding"] = (*hit[:3], hit[3] - sql_guard._BOUND_TTL - 1)
    assert not sql_guard._bound_current(reader, 8)
    assert sql_guard.governed_tables(8, reader)[mapping.name] is mapping
    assert sql_guard.governed_tables(9, reader) == {}


def test_next_async_check_observes_revocation(monkeypatch):
    from app.modules.data import object_composition

    reader, mapping = fixture(monkeypatch)
    sql_guard._invalidate_bound(SimpleNamespace(info={}), 8)

    async def reload(session):
        session.info["governed_dynamic"] = {}
        sql_guard._store_bound(session, 8, [])
        session.info["governed_loaded"] = (8, sql_guard._BOUND_VERSION[8])

    monkeypatch.setattr(sql_guard, "load_governed_tables", AsyncMock(side_effect=reload))
    monkeypatch.setattr(object_composition, "scope_compositions", AsyncMock())
    assert mapping.name in sql_guard.governed_tables(8, reader)
    asyncio.run(sql_guard.ensure_governed_tables(reader))
    assert sql_guard.governed_tables(8, reader) == {}


def test_commit_during_async_reload_is_revalidated(monkeypatch):
    from app.modules.data import object_composition

    reader, _ = fixture(monkeypatch)
    reader.info.pop("governed_loaded")
    calls = 0

    async def reload(session):
        nonlocal calls
        calls += 1
        version = sql_guard._BOUND_VERSION.get(8, 0)
        sql_guard._store_bound(session, 8, ["Device"] if calls == 1 else [], version)
        session.info["governed_loaded"] = (8, version)
        if calls == 1:
            sql_guard._BOUND_VERSION[8] = version + 1
        else:
            session.info["governed_dynamic"] = {}

    monkeypatch.setattr(sql_guard, "load_governed_tables", AsyncMock(side_effect=reload))
    monkeypatch.setattr(object_composition, "scope_compositions", AsyncMock())
    asyncio.run(sql_guard.ensure_governed_tables(reader))
    assert calls == 2 and sql_guard.governed_tables(8, reader) == {}


def test_transaction_end_clears_relations_and_composition_projection(monkeypatch):
    reader, mapping = fixture(monkeypatch)
    reader.info.update(
        governance_relations=(8, {mapping.name: mapping}),
        object_compositions={"Device": {"version": 2}},
        composition_templates={"Device": ()},
    )
    sql_guard._clear_bound_on_end(reader, SimpleNamespace(parent=None))
    assert sql_guard.governed_tables(8, reader) == {}
    assert not {"governance_relations", "object_compositions", "composition_templates"} & reader.info.keys()


def test_sample_loop_survives_background_publish_between_columns(monkeypatch):
    reader, mapping = fixture(monkeypatch)

    async def values(*args):
        sql_guard._invalidate_bound(SimpleNamespace(info={}), 8)
        return ["ready"]

    monkeypatch.setattr(chain, "_distinct_values", values)
    result = asyncio.run(chain._sample_lines(reader))
    assert len(result) == 2
    assert any(mapping.name + ".status" in line for line in result)


@pytest.mark.parametrize("removed_column", [False, True])
def test_read_rejects_missing_binding_or_hidden_field_without_physical_fallback(monkeypatch, removed_column):
    reader, mapping = fixture(monkeypatch)

    async def ensure(session):
        from dataclasses import replace

        session.info["governed_dynamic"] = (
            {mapping.name: replace(mapping, projection=frozenset({"ID"}))} if removed_column else {}
        )
        sql_guard._store_bound(session, 8, ["Device"] if removed_column else [])

    monkeypatch.setattr(sql_guard, "ensure_governed_tables", ensure)
    with pytest.raises(chain.DataNotConfigured):
        asyncio.run(chain._read_distinct_values(reader, mapping.table, mapping.table.c.status, 10))
    reader.execute.assert_not_awaited()
    reader.scalar.assert_not_awaited()


@pytest.mark.parametrize("inbox", [False, True])
def test_event_reads_compile_for_the_real_subscriber_and_enforce_child_sources(monkeypatch, inbox):
    from sqlalchemy import literal, select

    from app.modules.data import object_composition
    from app.modules.event import delivery, exceptions

    reader, _mapping = fixture(monkeypatch)
    user = SimpleNamespace(ontology_id=8, id="U010001")
    calls = []

    async def ensure(session):
        assert session.info["composition_viewer"] is user
        calls.append("scope")

    async def enforce(session, actual_user, codes):
        assert actual_user is user and codes == ["Device"]
        calls.append("source_authorization")

    monkeypatch.setattr(sql_guard, "ensure_governed_tables", ensure)
    monkeypatch.setattr(object_composition, "enforce_sources", enforce)
    reader.scalars = AsyncMock(return_value=[1])
    monkeypatch.setattr(delivery, "check_func", lambda *args: None)
    monkeypatch.setattr(delivery, "row_filter", AsyncMock(return_value=None))
    monkeypatch.setattr(exceptions, "row_filter", AsyncMock(return_value=None))
    references = select(literal("one").label("identity"), literal(1).label("row_id"))
    monkeypatch.setattr("app.common.object_identity.identity_rows", lambda *args, **kwargs: references)
    monkeypatch.setattr("app.common.object_identity.row_identity_column", lambda g, source: source.c.ID)
    if inbox:
        from app.modules.governance import dynamic_guard

        monkeypatch.setattr(exceptions, "identity_rows", lambda *args, **kwargs: references)
        monkeypatch.setattr(exceptions, "row_identity_column", lambda g, source: source.c.ID)
        monkeypatch.setattr(dynamic_guard, "context", AsyncMock(return_value={}))
        monkeypatch.setattr(dynamic_guard, "predicate", lambda *args: literal(True))
        asyncio.run(exceptions.visible_events(reader, user))
    else:
        event = SimpleNamespace(ontology_id=8, obj_kind="Device", object_id="one")
        asyncio.run(delivery.authorize_object(reader, user, event))
    assert calls == ["scope", "source_authorization"]


def test_delivery_inbox_does_not_query_native_elasticsearch_tables(monkeypatch):
    from sqlalchemy import literal
    from sqlalchemy.dialects import postgresql

    from app.modules.event import exceptions
    from app.modules.governance import dynamic_guard

    reader, _ = fixture(monkeypatch)
    es = Table("rengu_ontology_es_check_c_5ac_8ce_4", MetaData(), Column("_id", String))
    native = sql_guard.GovernedTable(
        es, "rengu-ontology-es-check-c5ac8ce4", {"_id": es.c._id},
        ontology_id=8, storage_kind="elasticsearch", projection=frozenset({"_id"}),
    )
    reader.info["governed_dynamic"][es.name] = native
    user = SimpleNamespace(ontology_id=8, id="U010001", attrs={})

    async def ensure(session):
        session.info["composition_viewer"] = user

    monkeypatch.setattr(sql_guard, "ensure_governed_tables", ensure)
    monkeypatch.setattr("app.modules.data.object_composition.enforce_sources", AsyncMock())
    monkeypatch.setattr(exceptions, "row_filter", AsyncMock(return_value=None))
    monkeypatch.setattr("app.modules.governance.policy.plain_reference", AsyncMock(return_value=True))
    monkeypatch.setattr(dynamic_guard, "context", AsyncMock(return_value={}))
    monkeypatch.setattr(dynamic_guard, "predicate", lambda *args: literal(True))
    references = select(literal("one").label("identity"), literal(1).label("row_id"))
    monkeypatch.setattr(exceptions, "identity_rows", lambda *args, **kwargs: references)
    monkeypatch.setattr(exceptions, "row_identity_column", lambda g, source: source.c.ID)
    clause = asyncio.run(exceptions.visible_events(reader, user))
    sql = str(clause.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "rengu_ontology_es_check_c_5ac_8ce_4" not in sql
    assert "rengu-ontology-es-check-c5ac8ce4" in sql


def test_event_source_denial_blocks_before_row_read(monkeypatch):
    from app.core.errors import Forbidden
    from app.modules.data import object_composition
    from app.modules.event import delivery

    reader, _ = fixture(monkeypatch)
    user = SimpleNamespace(ontology_id=8)
    reader.scalars = AsyncMock(return_value=[1])
    monkeypatch.setattr(delivery, "check_func", lambda *args: None)
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(object_composition, "enforce_sources", AsyncMock(side_effect=Forbidden("来源未授权")))
    with pytest.raises(Forbidden):
        asyncio.run(
            delivery.authorize_object(
                reader, user, SimpleNamespace(ontology_id=8, obj_kind="Device", object_id="one")
            )
        )
    reader.scalars.assert_not_awaited()


@pytest.mark.parametrize(
    "field,new_value,expected",
    [
        ("processed", 8, False),
        ("batch_size", 100, False),
        ("updated_at", None, False),
        ("lock_version", 2, False),
        ("binding_signature", "new", True),
        ("complete", False, True),
        ("status", "failed", True),
        ("active_run_id", 2, True),
        ("object_code", "other", True),
        ("cursor_value", {"dataCheckedAt": "new", "cdc": {"heartbeatAt": "new"}}, True),
        ("cursor_value", {"binlogCatchupPending": True}, True),
        ("cursor_value", {"scanId": 2}, True),
    ],
)
def test_mirror_progress_allowlist_does_not_hide_watermarks_or_readiness(field, new_value, expected):
    from sqlalchemy.orm import make_transient_to_detached

    from app.modules.data.models import ExternalMirrorState

    row = ExternalMirrorState(
        id=1,
        ontology_id=8,
        object_code="Device",
        binding_signature="old",
        complete=True,
        status="succeeded",
        active_run_id=1,
        cursor_value={},
        processed=0,
        batch_size=200,
        lock_version=1,
    )
    make_transient_to_detached(row)
    setattr(row, field, new_value)
    assert sql_guard._binding_change_requires_reload(row) is expected
    assert sql_guard._binding_change_requires_reload(row, new_or_deleted=True)

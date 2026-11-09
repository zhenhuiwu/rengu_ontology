"""Unexecuted, mocked regressions for mirror-backed shared object row scopes."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table
from sqlalchemy.dialects import postgresql

from app.common.auth import CurrentUser
from app.common.row_filter import LinkPath
from app.common.sql_guard import GovernedTable


async def mirror_bound(monkeypatch, hops):
    from app.common import sql_guard
    from app.core import config
    from app.modules.governance import query_guard
    from app.modules.qa import explore_api

    metadata = MetaData()
    old_root = Table("old_logical_root", metadata, Column("id", Integer), Column("name", String),
                     Column("private", String), Column("__mirror_ontology_id", Integer))
    targets = [Table(f"target_{index}", metadata, Column("id", Integer), Column("status", String),
                     Column("__mirror_ontology_id", Integer)) for index in range(hops)]
    links = {}
    for index in reversed(range(hops)):
        source = old_root if index == 0 else targets[index - 1]
        target = targets[index]
        code = f"rel_{index}"
        links = {code: LinkPath(code, source.c.id, target, target.c.id, {"status": target.c.status},
                               target_links=links, ontology_id=10, source_scope="__mirror_ontology_id",
                               target_scope="__mirror_ontology_id", target_object=f"Target{index}")}
    mapping = GovernedTable(old_root, "Root", {"id": old_root.c.id, "name": old_root.c.name}, links=links,
                            ontology_id=10, projection=frozenset({"id", "name"}), scope_column="__mirror_ontology_id",
                            storage_kind="mirror", source_sql="SELECT id, name, __mirror_ontology_id FROM public.mirror_rows",
                            source_metadata={"objectType": "Root", "mirrorCompleteness": "full"})
    properties = [SimpleNamespace(api_name=key, source_column=key, backing_column=key, transform=None,
                                  is_pk=key == "id", is_title=key == "name", is_sensitive=False, visibility="public")
                  for key in ("id", "name")]
    obj = SimpleNamespace(code="Root", properties=properties, pk_property="id", datasource_name="offline")
    session = SimpleNamespace(info={"ontology_id": 10})
    monkeypatch.setattr(explore_api, "object_definition", AsyncMock(return_value=obj))
    monkeypatch.setattr(sql_guard, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(sql_guard, "governed_tables", lambda *_args: {mapping.name: mapping})
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(qa_readonly_database_url="offline"))
    monkeypatch.setattr(query_guard, "check_statement", AsyncMock())
    _, bound = await explore_api._bind(session, "Root")
    path = ".".join([*(f"rel_{index}" for index in range(hops)), "status"])
    user = CurrentUser(id="U-one", name="reader", ontology_id=10,
                       func={"object-search": "view", "object-detail": "view"},
                       row_filters={"Root": {"field": path, "op": "in", "value": ["ready", "standby"]}})
    return session, obj, bound, user, mapping


@pytest.mark.parametrize("hops", [1, 4])
async def test_mirror_bind_passes_current_relations_and_correlates_actual_root(monkeypatch, hops):
    session, obj, bound, user, mapping = await mirror_bound(monkeypatch, hops)
    assert bound.links is mapping.links
    assert bound.base is not mapping.table
    statement = await bound.stmt(user)
    compiled = statement.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert sql.count("EXISTS") == hops
    assert "old_logical_root" not in sql
    assert "public.mirror_rows" in sql
    assert all(f"rls_h{index}.__mirror_ontology_id" in sql for index in range(hops))
    assert "__mirror_ontology_id" in bound.base.c
    assert set(statement.selected_columns.keys()) == {"__id", "id", "name"}
    assert "private" not in sql
    assert 10 in compiled.params.values()
    assert ["ready", "standby"] in compiled.params.values()


async def test_machine_objects_query_uses_shared_mirror_bound_scope(monkeypatch):
    from app.modules.machine import router

    session, obj, bound, user, mapping = await mirror_bound(monkeypatch, 1)
    monkeypatch.setattr(router, "_bind", AsyncMock(return_value=(obj, bound)))
    execute = AsyncMock(side_effect=[SimpleNamespace(scalar_one=lambda: 0),
                                    SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: []))])

    @asynccontextmanager
    async def read(_session):
        yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(bound, "read", read)
    shared_stmt = AsyncMock(wraps=bound.stmt)
    monkeypatch.setattr(bound, "stmt", shared_stmt)
    result = await router.objects_query(router.ObjectsQueryIn(object_type="Root"), session, user)
    assert result["total"] == 0 and result["items"] == []
    shared_stmt.assert_awaited_once_with(user)
    for call in execute.await_args_list:
        sql = str(call.args[0].compile(dialect=postgresql.dialect()))
        assert "EXISTS" in sql and "rls_h0" in sql
        assert "old_logical_root" not in sql

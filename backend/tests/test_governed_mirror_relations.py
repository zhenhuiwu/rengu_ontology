"""Unexecuted regression for registering multiple mirrors before attaching relations."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.common import relation_resolver, sql_guard
from app.modules.data import external_mirror


async def test_second_mirror_and_its_relationship_remain_registered(monkeypatch):
    objects, bindings, states = [], [], []
    for index, code in enumerate(("FirstMirror", "SecondMirror"), start=1):
        properties = [
            SimpleNamespace(api_name=field, source_column=field, backing_column=None,
                            data_type="string", display_name=field, is_pk=field == "id",
                            is_sensitive=False, visibility="normal", transform="")
            for field in ("id", "label")
        ]
        objects.append(SimpleNamespace(code=code, api_name=code, display_name=code,
                                       pk_property="id", properties=properties))
        bindings.append(SimpleNamespace(object_code=code, read_columns=["id", "label"], lock_version=index))
        states.append(SimpleNamespace(object_code=code, status="succeeded", complete=True,
                                      cursor_value={"deletionsAligned": True}, lock_version=index,
                                      active_run_id=index, binding_signature=str(index) * 64))
    relation = SimpleNamespace(code="FirstToSecond", from_code="FirstMirror", to_code="SecondMirror",
                               from_prop="id", to_prop="id", via=None,
                               join_sql="FirstMirror.id = SecondMirror.id")
    session = SimpleNamespace(
        info={"ontology_id": 10},
        scalars=AsyncMock(side_effect=[states, bindings, objects, [relation]]),
        execute=AsyncMock(return_value=[
            (obj, binding, SimpleNamespace()) for obj, binding in zip(objects, bindings, strict=True)
        ]),
    )
    monkeypatch.setattr(external_mirror, "scan_schema_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(external_mirror, "mirror_read_issue", lambda *args: None)
    tables, gaps = await external_mirror.governed_mirrors(session, 10, set(), set())
    assert gaps == []
    by_object = {mapping.object_type: mapping for mapping in tables.values()}
    assert set(by_object) == {"FirstMirror", "SecondMirror"}
    assert by_object["FirstMirror"].source_metadata["bindingVersion"] == 1
    assert by_object["SecondMirror"].source_metadata["bindingVersion"] == 2
    for mapping in tables.values():
        assert mapping.projection == frozenset({"id", "label"})
        assert mapping.scope_column not in mapping.projection
        assert "AND ontology_id = 10" in mapping.source_sql
    monkeypatch.setattr(sql_guard, "governed_tables", lambda *_: dict(tables))
    attached = await relation_resolver.attach_relations(session, 10)
    first = next(mapping for mapping in attached.values() if mapping.object_type == "FirstMirror")
    assert "FirstToSecond.label" in set(relation_resolver.path_metadata(first.links))
    hops, terminal = relation_resolver.resolve_path(first.links, "FirstToSecond.label")
    assert hops[0].target_object == "SecondMirror" and hops[0].ontology_id == 10
    assert terminal.name == "label"

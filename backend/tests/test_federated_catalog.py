"""Pure catalog fixtures: no service startup, credentials, databases or source requests."""
import asyncio
import json
from collections import namedtuple
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Boolean, Column, Date, DateTime, Integer, JSON, MetaData, Numeric, String, Table

from app.common.sql_guard import GovernedTable
from app.core.errors import Forbidden
from app.modules.data.models import DsType
from app.modules.qa import federated_catalog as catalog
from app.modules.static.models import Cardinality, ObjectStatus


def prop(api, physical, *, sensitive=False, transform=""):
    return SimpleNamespace(api_name=api, source_column=physical, backing_column=None, display_name=api,
                           data_type="string", is_pk=api == "identity", is_title=False, is_sensitive=sensitive,
                           visibility="public", transform=transform, lock_version=1, description="")


def fixture(monkeypatch, *, source_version=1, source_host="offline-source.example"):
    local = Table("devices", MetaData(), Column("asset_key", String), Column("private_note", String))
    native = Table("states", MetaData(), Column("device_key", String), Column("_id", String))
    native.info["elasticsearch"] = {"index": "device-states"}
    governed = {
        "devices": GovernedTable(local, "Device", {c.name: c for c in local.c}, ontology_id=8,
                                  projection=frozenset(local.c.keys())),
        "states": GovernedTable(native, "State", {c.name: c for c in native.c}, ontology_id=8,
                                 projection=frozenset(native.c.keys()), storage_kind="elasticsearch",
                                 source_metadata={"index": "device-states", "host": "must-not-leak", "password": "must-not-leak"}),
    }
    objects = [
        SimpleNamespace(code="Device", api_name="DeviceAPI", display_name="设备", source_table="devices",
                        datasource_name="", pk_property="identity", lock_version=1, description="",
                        properties=[prop("identity", "asset_key"), prop("private", "private_note", sensitive=True)]),
        SimpleNamespace(code="State", api_name="StateAPI", display_name="态势", source_table="elasticsearch.device-states",
                        datasource_name="DS-ES", pk_property="identity", lock_version=1, description="",
                        properties=[prop("device", "device_key"), prop("identity", "_id")]),
    ]
    relation = SimpleNamespace(code="L-DeviceState", display_name="设备态势", from_code="Device", to_code="State",
                               from_prop="identity", to_prop="device", via=None, join_sql="Device.identity = State.device",
                               cardinality=Cardinality.one_to_many, nullable=True, lock_version=1)
    Source = namedtuple("Source", "code name type host port database username ssl lock_version")
    source = Source("DS-ES", "ES connection", DsType.elasticsearch, source_host, 9200, "device-*", "offline-reader", False, source_version)
    session = SimpleNamespace(info={"ontology_id": 8}, scalars=AsyncMock(side_effect=[objects, [relation]]),
                               execute=AsyncMock(side_effect=[[source], [], []]))
    viewer = SimpleNamespace(id="reader", ontology_id=8, roles=["R1"], func={}, attrs={}, ontology_role="viewer", api_scopes=None)
    monkeypatch.setattr(catalog, "ensure_governed_tables", AsyncMock())
    monkeypatch.setattr(catalog, "governed_tables", lambda oid, session: governed)
    monkeypatch.setattr(catalog, "row_filter", AsyncMock(return_value=None))
    monkeypatch.setattr(catalog, "enforce", AsyncMock(return_value={}))
    monkeypatch.setattr(catalog, "runtime_fingerprint", AsyncMock(return_value="offline-runtime"))
    monkeypatch.setattr("app.modules.qa.federated_semantics.enrich_catalog", AsyncMock(return_value=[]))
    from app.modules.data import elasticsearch_native
    specs = {name: {"path": name, "type": "keyword", "kind": "string", "json": False, "exact": name} for name in native.c.keys()}
    monkeypatch.setattr(elasticsearch_native, "source_context", AsyncMock(return_value=({}, "device-states", specs)))
    return session, viewer, objects, relation, specs


def test_maps_relation_apis_to_authorized_physical_columns_without_g_links(monkeypatch):
    session, viewer, *_ = fixture(monkeypatch)
    result = asyncio.run(catalog.build_catalog(session, viewer))
    assert result["version"] == 1 and len(result["fingerprint"]) == 64
    assert result["paths"] == []
    assert result["objects"]["Device"]["source"]["sourceType"] == "PostgreSQL"
    assert set(result["objects"]["Device"]["fields"]) == {"asset_key"}
    assert result["relations"]["L-DeviceState"]["fromField"] == "asset_key"
    assert result["relations"]["L-DeviceState"]["toField"] == "device_key"
    assert "must-not-leak" not in json.dumps(result)
    assert "offline-source.example" not in json.dumps(result) and "offline-reader" not in json.dumps(result)
    assert result["objects"]["State"]["source"]["objectName"] == "态势"


@pytest.mark.parametrize("sql", ["lower(Device.identity) = State.device", "Device.identity = State.device; SELECT 1", "Other.identity = State.device"])
def test_arbitrary_or_ambiguous_relation_sql_is_not_navigation(monkeypatch, sql):
    session, viewer, objects, relation, _ = fixture(monkeypatch)
    relation.join_sql = sql
    assert asyncio.run(catalog.build_catalog(session, viewer))["relations"] == {}


def test_denied_endpoint_and_unsafe_native_key_do_not_export_relations(monkeypatch):
    session, viewer, _, _, specs = fixture(monkeypatch)
    specs["device_key"]["exact"] = None
    result = asyncio.run(catalog.build_catalog(session, viewer))
    assert "State" in result["objects"] and result["relations"] == {}
    session, viewer, objects, *_ = fixture(monkeypatch)
    session.scalars.side_effect = [objects, []]
    monkeypatch.setattr(catalog, "row_filter", AsyncMock(side_effect=[None, {"deny": True}]))
    assert "State" not in asyncio.run(catalog.build_catalog(session, viewer))["objects"]


@pytest.mark.parametrize("kind", ["boolean", "decimal", "date", "timestamp"])
def test_unsupported_navigation_key_types_stay_projectable_without_false_edges(monkeypatch, kind):
    session, viewer, objects, *_ = fixture(monkeypatch)
    objects[0].properties[0].data_type = kind
    objects[1].properties[0].data_type = kind
    result = asyncio.run(catalog.build_catalog(session, viewer))
    assert result["objects"]["Device"]["fields"]["asset_key"]["type"] == kind
    assert result["objects"]["State"]["fields"]["device_key"]["type"] == kind
    assert result["relations"] == {}


def test_unmasked_governance_denial_is_omitted_but_context_errors_propagate(monkeypatch):
    monkeypatch.setattr(catalog, "enforce", AsyncMock(side_effect=Forbidden("denied", code="GOVERNANCE_DENIED")))
    assert asyncio.run(catalog._allowed(None, None, ["field"], "read")) is False
    monkeypatch.setattr(catalog, "enforce", AsyncMock(side_effect=Forbidden("wrong workspace", code="ONTOLOGY_SCOPE_CONFLICT")))
    with pytest.raises(Forbidden):
        asyncio.run(catalog._allowed(None, None, ["field"], "read"))


def test_catalog_fingerprint_changes_with_relation_definition_and_permission(monkeypatch):
    session, viewer, *_ = fixture(monkeypatch)
    before = asyncio.run(catalog.build_catalog(session, viewer))["fingerprint"]
    session, viewer, _, relation, _ = fixture(monkeypatch)
    relation.lock_version = 2
    after = asyncio.run(catalog.build_catalog(session, viewer))["fingerprint"]
    assert before != after
    session, viewer, *_ = fixture(monkeypatch)
    viewer.attrs = {"region": "other"}
    assert before != asyncio.run(catalog.build_catalog(session, viewer))["fingerprint"]


def test_source_health_versions_are_stable_but_connection_identity_is_not(monkeypatch):
    session, viewer, *_ = fixture(monkeypatch)
    before = asyncio.run(catalog.build_catalog(session, viewer))["fingerprint"]
    session, viewer, *_ = fixture(monkeypatch, source_version=99)
    assert before == asyncio.run(catalog.build_catalog(session, viewer))["fingerprint"]
    session, viewer, *_ = fixture(monkeypatch, source_host="changed-source.example")
    assert before != asyncio.run(catalog.build_catalog(session, viewer))["fingerprint"]


def test_authorization_fingerprint_excludes_mirror_scan_sql_and_health(monkeypatch):
    from app.modules.governance import policy
    from app.modules.qa import page_execution
    monkeypatch.setattr(policy, "load_definition", AsyncMock(return_value={"resources": []}))
    monkeypatch.setattr(page_execution, "fingerprint", AsyncMock(return_value="same-permissions"))
    session = SimpleNamespace(info={"governed_dynamic": {"source": SimpleNamespace(source_sql="last_seen_scan=1")}})
    viewer = SimpleNamespace(roles=["R1"])
    before = asyncio.run(catalog.runtime_fingerprint(session, viewer))
    session.info["governed_dynamic"]["source"].source_sql = "last_seen_scan=99"
    session.info["last_test"] = {"ok": True}
    assert before == asyncio.run(catalog.runtime_fingerprint(session, viewer))


def mirror_fixture(monkeypatch, state):
    session, viewer, objects, relation, _ = fixture(monkeypatch)
    bindings = catalog.governed_tables(8, session)
    bindings["states"] = replace(bindings["states"], storage_kind="mirror", source_metadata={
        "mode": "mirror", "status": "succeeded", "mirrorCompleteness": "full", "deletionsAligned": True,
        "dataCheckedAt": "stale-watermark"})
    Source = namedtuple("Source", "code name type host port database username ssl")
    source = Source("DS-ES", "mirror source", DsType.dm8, "offline-source.example", 5236, "schema", "reader", False)
    session.execute.side_effect = [[source], [], []]
    session.scalars.side_effect = [objects, [state] if state is not None else [], [relation]]
    return session, viewer


def test_mirror_source_reloads_metadata_and_health_does_not_change_contract(monkeypatch):
    from app.modules.data.models import ExternalMirrorState
    state = SimpleNamespace(object_code="State", complete=True, status="succeeded", active_run_id=1,
        lock_version=1, binding_signature="synthetic-binding",
        cursor_value={"deletionsAligned": True, "dataCheckedAt": "fresh-full", "cdc": {"phase": "streaming"}})
    session, viewer = mirror_fixture(monkeypatch, state)
    full = asyncio.run(catalog.build_catalog(session, viewer))
    source = full["objects"]["State"]["source"]
    assert source["mirrorCompleteness"] == "full" and source["dataCheckedAt"] == "fresh-full"
    statement = session.scalars.await_args_list[1].args[0]
    assert statement.column_descriptions[0]["entity"] is ExternalMirrorState
    assert statement.get_execution_options()["populate_existing"] is True
    state = SimpleNamespace(object_code="State", complete=False, status="running", active_run_id=2,
        lock_version=2, binding_signature="synthetic-binding",
        cursor_value={"dataCheckedAt": "fresh-running"})
    session, viewer = mirror_fixture(monkeypatch, state)
    running = asyncio.run(catalog.build_catalog(session, viewer))
    source = running["objects"]["State"]["source"]
    assert source["status"] == "running" and source["mirrorCompleteness"] == "partial"
    assert source["deletionsAligned"] is False and source["dataCheckedAt"] == "fresh-running"
    assert full["fingerprint"] == running["fingerprint"]


def test_missing_mirror_state_never_reuses_cached_full_metadata(monkeypatch):
    session, viewer = mirror_fixture(monkeypatch, None)
    source = asyncio.run(catalog.build_catalog(session, viewer))["objects"]["State"]["source"]
    assert source["status"] == "not_started" and source["mirrorCompleteness"] == "partial"
    assert source["deletionsAligned"] is False and source["dataCheckedAt"] is None


@pytest.mark.parametrize("storage", ["local", "mirror"])
@pytest.mark.parametrize("declared,physical,expected", [
    ("string", String, {"read", "filter", "order", "group", "count", "countDistinct", "min", "max"}),
    ("enum", String, {"read", "filter", "order", "group", "count", "countDistinct", "min", "max"}),
    ("integer", Integer, set(catalog._OPERATIONS)),
    ("decimal", Numeric, set(catalog._OPERATIONS)),
    ("boolean", Boolean, {"read", "filter", "order", "group", "count", "countDistinct"}),
    ("date", Date, {"read", "filter", "order", "group", "count", "countDistinct", "min", "max"}),
    ("timestamp", DateTime, {"read", "filter", "order", "group", "count", "countDistinct", "min", "max"}),
    ("integer", String, {"read"}),
    ("integer", Boolean, {"read"}),
    ("string", Numeric, {"read"}),
    ("string", JSON, {"read"}),
])
def test_sql_operations_require_real_scalar_column_types(storage, declared, physical, expected):
    table = Table("offline", MetaData(), Column("value", physical))
    governed = SimpleNamespace(table=table, storage_kind=storage)
    assert catalog._supported_operations(governed, "value", declared) == expected


@pytest.mark.parametrize("kind,expected", [
    ("string", {"read", "filter", "order", "group", "count", "countDistinct"}),
    ("boolean", {"read", "filter", "order", "group", "count", "countDistinct"}),
    ("integer", set(catalog._OPERATIONS)),
    ("decimal", set(catalog._OPERATIONS)),
    ("date", {"read", "filter", "order", "group", "count", "countDistinct", "min", "max"}),
    ("timestamp", {"read", "filter", "order", "group", "count", "countDistinct", "min", "max"}),
])
def test_native_operations_follow_exact_mapping_kind(kind, expected):
    governed = SimpleNamespace(storage_kind="elasticsearch")
    spec = {"kind": kind, "exact": "actual-path", "json": False}
    assert catalog._supported_operations(governed, "value", kind, spec) == expected


@pytest.mark.parametrize("spec", [
    {"kind": "string", "exact": None, "json": False},
    {"kind": "string", "exact": "structured", "json": True},
    {"kind": "integer", "exact": "numeric", "json": False},
])
def test_native_json_unsafe_or_mismatched_mapping_is_read_only(spec):
    governed = SimpleNamespace(storage_kind="elasticsearch")
    assert catalog._supported_operations(governed, "value", "string", spec) == {"read"}


def test_catalog_exports_engine_operations_without_extra_source_reads(monkeypatch):
    from app.modules.data import elasticsearch_native
    session, viewer, *_ = fixture(monkeypatch)
    result = asyncio.run(catalog.build_catalog(session, viewer))
    assert result["objects"]["Device"]["countStar"] is True
    assert result["objects"]["State"]["countStar"] is True
    assert result["objects"]["Device"]["fields"]["asset_key"]["operations"] == [
        "read", "filter", "order", "group", "count", "countDistinct", "min", "max"]
    assert result["objects"]["State"]["fields"]["device_key"]["operations"] == [
        "read", "filter", "order", "group", "count", "countDistinct"]
    assert result["objects"]["State"]["fields"]["_id"]["operations"] == [
        "read", "filter", "count", "countDistinct"]
    elasticsearch_native.source_context.assert_awaited_once()


@pytest.mark.parametrize("denied", ["object:State", "property:State:device"])
def test_filter_authorization_is_shared_with_operations_and_relation_gate(monkeypatch, denied):
    from app.modules.static.lineage import identity
    session, viewer, *_ = fixture(monkeypatch)
    target = identity(*denied.split(":"))
    checked = []

    async def enforce(session, user, resources, operation, **kwargs):
        checked.append((tuple(resources), operation))
        if operation == "filter" and target in resources:
            raise Forbidden("denied", code="GOVERNANCE_DENIED")
        return {resource: {"mask": "none"} for resource in resources}

    monkeypatch.setattr(catalog, "enforce", enforce)
    result = asyncio.run(catalog.build_catalog(session, viewer))
    assert result["objects"]["State"]["fields"]["device_key"]["operations"] == ["read", "count", "countDistinct"]
    assert result["relations"] == {}
    resource = identity("property", "State", "device")
    assert sum(operation == "filter" and resource in resources for resources, operation in checked) == 1


@pytest.mark.parametrize("object_denied", [True, False])
def test_aggregate_operations_require_object_and_field_grants(monkeypatch, object_denied):
    from app.modules.static.lineage import identity
    session, viewer, *_ = fixture(monkeypatch)
    target = identity("object", "State") if object_denied else identity("property", "State", "device")

    async def enforce(session, user, resources, operation, **kwargs):
        if operation == "aggregate" and target in resources:
            raise Forbidden("denied", code="GOVERNANCE_DENIED")
        return {resource: {"mask": "none"} for resource in resources}

    monkeypatch.setattr(catalog, "enforce", enforce)
    result = asyncio.run(catalog.build_catalog(session, viewer))
    state = result["objects"]["State"]
    assert state["countStar"] is not object_denied
    assert state["fields"]["device_key"]["operations"] == ["read", "filter", "order", "group"]
    assert ("count" in state["fields"]["_id"]["operations"]) is not object_denied


def test_read_only_native_mapping_does_not_advertise_other_operations(monkeypatch):
    session, viewer, _, _, specs = fixture(monkeypatch)
    specs["device_key"].update(exact=None, json=True)
    result = asyncio.run(catalog.build_catalog(session, viewer))
    assert result["objects"]["State"]["fields"]["device_key"]["operations"] == ["read"]
    assert result["relations"] == {}


def test_operation_permission_change_invalidates_stable_catalog_fingerprint(monkeypatch):
    session, viewer, *_ = fixture(monkeypatch)
    before = asyncio.run(catalog.build_catalog(session, viewer))["fingerprint"]
    session, viewer, *_ = fixture(monkeypatch)

    async def enforce(session, user, resources, operation, **kwargs):
        if operation == "aggregate":
            raise Forbidden("denied", code="GOVERNANCE_DENIED")
        return {resource: {"mask": "none"} for resource in resources}

    monkeypatch.setattr(catalog, "enforce", enforce)
    assert before != asyncio.run(catalog.build_catalog(session, viewer))["fingerprint"]

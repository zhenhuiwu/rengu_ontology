"""Unexecuted regression definitions for actual retained source evidence and visibility."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.common.source_read import capture, persisted_sources, record, sanitize_snapshot, snapshot, source_metadata, statement_sources
from app.modules.static.runtime_lineage import RuntimeGraph, retained_metrics


def test_retained_sources_support_answer_empty_and_explicit_snapshot_without_lookup():
    source = {"objectType": "O-1", "dataVersion": 7, "scanId": 11}
    assert persisted_sources({"answer": {"dataSources": [source]}}) == [source]
    assert persisted_sources({"dataSources": [source]}) == [source]
    assert persisted_sources({"answer": {"dataSources": [{"objectType": "obsolete"}]},
                              "sourceRead": {"schemaVersion": 1, "dataSources": [source]}}) == [source]
    assert persisted_sources({"dataSources": "invalid"}) == []
    assert persisted_sources({"answer": {"dataSources": [None, "invalid"]}}) == []


def test_source_metadata_keeps_versions_cdc_positions_and_drops_secrets():
    source = source_metadata({
        "objectType": "O-1", "bindingVersion": 2, "bindingSignature": "a" * 64,
        "dataVersion": 7, "scanId": 11, "readAt": "2026-11-07T00:00:00+00:00",
        "password": "hidden", "host": "hidden", "pitId": "hidden", "payload": {"secret": "hidden"},
        "cdc": {"generation": "g1", "binlogCursor": {"file": "mysql-bin.000001", "position": 150, "password": "hidden"},
                "lastObservedEventId": 19, "token": "hidden", "error": "hidden"},
    })
    assert source["dataVersion"] == 7 and source["scanId"] == 11
    assert source["bindingVersion"] == 2
    assert source["cdc"]["binlogCursor"] == {"file": "mysql-bin.000001", "position": 150}
    assert source["cdc"]["lastObservedEventId"] == 19
    assert "hidden" not in json.dumps(source)


def test_source_times_display_seconds_without_changing_positions_identifiers_or_saved_input(monkeypatch):
    from zoneinfo import ZoneInfo
    from app.core import schema

    monkeypatch.setattr(schema, "_tz", lambda: ZoneInfo("Asia/Shanghai"))
    saved = {"objectType": "2026-11-07T00:00:00Z", "readAt": "2026-11-07T00:00:01.123Z",
             "dataVersion": 7, "cdc": {"sourcePositionObservedAt": "2026-11-07T00:00:02Z",
                                       "binlogCursor": {"file": "mysql-bin.000001", "position": 150}}}
    observed = source_metadata(saved)
    assert observed["readAt"] == "2026-11-07 08:00:01"
    assert observed["cdc"]["sourcePositionObservedAt"] == "2026-11-07 08:00:02"
    assert observed["objectType"] == saved["objectType"]
    assert type(observed["dataVersion"]) is int
    assert type(observed["cdc"]["binlogCursor"]["position"]) is int
    assert saved["readAt"] == "2026-11-07T00:00:01.123Z"


def test_capture_is_operation_scoped_and_nested_successful_reads_reach_parent():
    session = SimpleNamespace(info={"last_guarded_sources": [{"objectType": "unrelated"}]})
    assert snapshot(session) is None
    with capture(session):
        assert snapshot(session) is None
        record(session, [{"objectType": "O-1", "readMode": "sql"}])
        with capture(session):
            assert snapshot(session) is None
            record(session, [{"objectType": "O-2", "readMode": "native"}])
            assert snapshot(session)["dataSources"] == [{"objectType": "O-2", "readMode": "native"}]
        assert [source["objectType"] for source in snapshot(session)["dataSources"]] == ["O-1", "O-2"]
        assert snapshot(session)["consistency"]["mode"] == "independent_source_snapshots"
    assert snapshot(session) is None
    with capture(session):
        assert snapshot(session) is None


def test_object_and_event_observations_never_claim_a_shared_repeatable_read_snapshot():
    for mode in ("current-object", "event-payload"):
        for source in ({"objectType": "O-1", "mode": mode},
                       {"objectType": "O-1", "kind": "composition", "readMode": "sql",
                        "dataSources": [{"objectType": "O-2", "mode": mode}]}):
            proof = sanitize_snapshot({"dataSources": [{"objectType": "O-local", "readMode": "sql"}, source]})
            assert proof["consistency"] == {"mode": "recorded_observations", "localIsolation": "not_recorded",
                                            "crossSourceSnapshot": False}
    assert sanitize_snapshot({"dataSources": [{"objectType": "O-local", "readMode": "sql"}]})["consistency"] == {
        "mode": "shared_local_snapshot", "localIsolation": "repeatable_read", "crossSourceSnapshot": False,
    }
    assert sanitize_snapshot({"dataSources": [{"objectType": "O-es", "readMode": "native"}]})["consistency"]["mode"] == "independent_source_snapshots"


def test_composition_children_keep_the_same_actual_statement_read_time():
    session = SimpleNamespace(info={})
    with capture(session):
        record(session, [{"objectType": "O-1", "readAt": "2026-11-07T00:00:00Z", "kind": "composition",
                          "dataSources": [{"objectType": "O-1", "table": "supplement", "readMode": "sql"}]}])
        source = snapshot(session)["dataSources"][0]
        assert source["dataSources"][0]["readAt"] == source["readAt"]
        assert "dataVersion" not in source["dataSources"][0]


def test_statement_sources_ignore_subquery_aliases_that_match_other_objects(monkeypatch):
    from sqlalchemy import column, select, table
    from app.common import sql_guard

    actual = table("actual", column("id"))
    mappings = {name: SimpleNamespace(name=name, object_type=code, source_metadata=None, source_sql=None)
                for name, code in (("actual", "O-1"), ("alias_other", "O-2"))}
    monkeypatch.setattr(sql_guard, "governed_tables", lambda *_args: mappings)
    session = SimpleNamespace(info={"ontology_id": 8})
    assert statement_sources(session, select(actual.c.id).subquery("alias_other").select()) == [
        {"objectType": "O-1", "table": "actual", "sourceType": "PostgreSQL", "readMode": "sql"}
    ]


def test_retained_metrics_use_stable_fixed_versions_without_resolving_names():
    row = SimpleNamespace(status="done", kind="answer", metric_code=None, metric_version=None,
        snapshot={"answer": {"metricQuery": {"metrics": ["semantic_api"], "versions": {"semantic_api": "v3"}},
                            "basis": {"definitionVersions": [{"id": "M-1", "version": "v3"}]}}})
    assert retained_metrics(row) == [{"id": "M-1", "version": "v3"}]
    row.snapshot["answer"]["basis"] = {}
    assert retained_metrics(row) == []
    row.status = "failed"
    row.metric_code, row.metric_version = "M-1", 3
    assert retained_metrics(row) == []


async def test_source_nodes_apply_current_scope_and_do_not_disclose_denied_ids(monkeypatch):
    from app.modules.static import runtime_lineage

    user = SimpleNamespace(api_scopes=None, row_filters={"O-visible": None},
                           func={"connections": "view", "object-detail": "view"})
    graph = RuntimeGraph(SimpleNamespace(scalar=AsyncMock(return_value=None)), user)
    parent = graph.node("query", "Q-1", "query")
    monkeypatch.setattr(runtime_lineage, "enforce", AsyncMock())
    await graph.source_nodes(parent, [{"objectType": "O-hidden", "dataVersion": 99},
                                     {"objectType": "O-visible", "dataVersion": 7, "scanId": 11}])
    sources = [node for node in graph.nodes.values() if node["kind"] == "source_observation"]
    assert len(sources) == 1 and sources[0]["detail"]["dataVersion"] == 7
    assert "O-hidden" not in json.dumps([graph.nodes, graph.edges, graph.issues])
    runtime_lineage.enforce.assert_awaited_once()
    assert runtime_lineage.enforce.await_args.kwargs["unmasked"] is True


async def test_source_nodes_require_machine_object_scope_and_connections(monkeypatch):
    from app.modules.static import runtime_lineage

    policy = AsyncMock()
    monkeypatch.setattr(runtime_lineage, "enforce", policy)
    for scopes, permissions in ((["meta:read"], {"connections": "view", "object-detail": "view"}),
                                (None, {"object-detail": "view"})):
        user = SimpleNamespace(api_scopes=scopes, row_filters={"O-hidden": None}, func=permissions)
        graph = RuntimeGraph(None, user)
        parent = graph.node("query", "Q-1", "query")
        await graph.source_nodes(parent, [{"objectType": "O-hidden", "dataVersion": 7}])
        assert len(graph.nodes) == 1 and not graph.edges
        assert "O-hidden" not in json.dumps(graph.issues)
    policy.assert_not_awaited()

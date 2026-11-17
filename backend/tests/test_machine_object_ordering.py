"""Object routes share source-aware ordering; ES keeps its PIT/shard pagination."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Column, DateTime, MetaData, String, Table, select

from app.common.auth import CurrentUser
from app.core.errors import AppError
from app.modules.data import elasticsearch_native as native
from app.modules.machine import router as machine
from app.modules.qa import explore_api as explore


@pytest.fixture
def native_object(monkeypatch):
    table = Table(
        "documents",
        MetaData(),
        Column("_id", String),
        Column("observed_at", DateTime),
        Column("state", String),
    )
    table.info["elasticsearch"] = {"datasource": "DS-offline", "index": "synthetic-documents"}
    specs = {
        name: {
            "path": name,
            "exact": name,
            "type": "date" if name == "observed_at" else "keyword",
            "kind": "timestamp" if name == "observed_at" else "string",
            "json": False,
        }
        for name in ("_id", "observed_at", "state")
    }
    governed = SimpleNamespace(
        table=table,
        name="documents",
        ontology_id=21,
        object_type="Observation",
        projection=frozenset(specs),
        source_metadata={"sourceType": "Elasticsearch"},
    )
    properties = [
        SimpleNamespace(
            api_name=api,
            is_pk=column == "_id",
            is_title=column == "_id",
            is_sensitive=False,
            visibility="normal",
            data_type=specs[column]["kind"],
            filterable=True,
            sortable=column != "_id",
            searchable=True,
        )
        for api, column in (("document_id", "_id"), ("observed_at", "observed_at"), ("state", "state"))
    ]
    definition = SimpleNamespace(code="Observation", pk_property="document_id", properties=properties)
    session = SimpleNamespace(info={"ontology_id": 21})
    user = CurrentUser(
        id="offline",
        name="Reader",
        ontology_id=21,
        func={"object-search": "view"},
        row_filters={"Observation": {"field": "state", "op": "=", "value": "allowed"}},
    )
    source = native.NativeSource(
        session, governed, {p.api_name: col for p, col in zip(properties, specs, strict=True)}
    )
    bound = explore.Bound(definition, {"table": table.name, "id": "_id", "columns": source.columns}, source)
    binding = AsyncMock(return_value=(definition, bound))
    monkeypatch.setattr(machine, "_bind", binding)
    monkeypatch.setattr(explore, "_bind", binding)
    monkeypatch.setattr(explore.svc, "effective_viewer", AsyncMock(return_value=(None, None, user)))
    monkeypatch.setattr(explore, "_governance_access", AsyncMock())
    monkeypatch.setattr(explore, "can_export_object", AsyncMock(return_value=False))
    monkeypatch.setattr(
        explore, "_safe_item", AsyncMock(side_effect=lambda _, __, bd, row: explore._item(bd, row))
    )
    monkeypatch.setattr(native, "source_context", AsyncMock(return_value=({}, "synthetic-documents", specs)))
    opened, closed = AsyncMock(return_value="offline-pit"), AsyncMock()
    monkeypatch.setattr(native.es, "open_snapshot", opened)
    monkeypatch.setattr(native.es, "close_snapshot", closed)
    monkeypatch.setattr(native, "_validate_single_values", AsyncMock())
    requests = []

    async def search(cfg, index, body):
        assert index is None and body["pit"]["id"] == ("offline-pit" if not requests else "next-pit")
        assert "allowed" in str(body["query"])
        requests.append(body)
        if body["size"] == 0:
            return {"pit_id": "next-pit", "hits": {"total": {"value": 2, "relation": "eq"}, "hits": []}}
        assert body["sort"][-1] == "_shard_doc" and "_id" not in str(body["sort"])
        return {
            "pit_id": "next-pit",
            "hits": {
                "hits": [
                    {
                        "_id": "doc-a",
                        "_source": {"observed_at": "2026-11-10T00:00:00Z", "state": "allowed"},
                        "sort": [1] if len(body["sort"]) == 1 else ["2026-11-10T00:00:00Z", 1],
                    },
                ]
            },
        }

    monkeypatch.setattr(native.es, "search", search)
    return session, user, bound, binding, requests, opened, closed


@pytest.mark.parametrize("route", ["machine", "explore"])
@pytest.mark.parametrize("sort", [None, "observed_at", "-observed_at"])
async def test_object_routes_do_not_order_es_document_identity(native_object, route, sort):
    session, user, _, binding, requests, opened, closed = native_object
    args = {"size": 1, "withFacets": False, "filters": {"state": ["allowed"]}, "sort": sort}
    if route == "machine":
        result = await machine.objects_query(
            machine.ObjectsQueryIn(objectType="Observation", **args), session, user
        )
    else:
        result = await explore.explore_search(
            "Observation",
            explore.ExploreIn(**args),
            session,
            user,
            SimpleNamespace(ver=None, preview_as=None),
        )
    assert result["bound"] and result["total"] == 2 and result["items"][0]["id"] == "doc-a"
    assert binding.await_args.kwargs["as_of"] is None
    assert len(requests) == 2 and requests[0]["size"] == 0
    assert requests[1]["sort"] == (
        ["_shard_doc"]
        if sort is None
        else [
            {"observed_at": {"order": "desc" if sort.startswith("-") else "asc", "missing": "_last"}},
            "_shard_doc",
        ]
    )
    opened.assert_awaited_once()
    closed.assert_awaited_once()
    assert closed.await_args.args[1]["pitId"] == "next-pit"


async def test_object_route_still_rejects_explicit_unsortable_identity(native_object):
    session, user, _, _, _, opened, _ = native_object
    with pytest.raises(AppError) as error:
        await machine.objects_query(
            machine.ObjectsQueryIn(objectType="Observation", sort="document_id"), session, user
        )
    assert error.value.status_code == 422
    opened.assert_not_awaited()


@pytest.mark.parametrize("sort", [None, "observed_at", "-observed_at"])
def test_local_object_order_retains_primary_key_tie_breaker(sort):
    table = Table("local_documents", MetaData(), Column("id", String), Column("observed_at", DateTime))
    bound = SimpleNamespace(source=None, id_col=table.c.id, cols={"observed_at": table.c.observed_at})
    statement = explore._object_order(select(table), bound, sort)
    order = list(statement._order_by_clauses)
    assert order[-1].compare(table.c.id) and len(order) == (2 if sort else 1)


def test_es_adapter_keeps_explicit_id_sort_rejection():
    from tests.test_elasticsearch_native import plan

    with pytest.raises(AppError, match="_id"):
        import asyncio

        asyncio.run(native._rows({}, {"pitId": "offline"}, plan("SELECT _id FROM documents ORDER BY _id")))


async def test_duplicate_business_sort_values_keep_pit_cursor_tie_breaker(monkeypatch):
    from tests.test_elasticsearch_native import plan

    monkeypatch.setattr(native, "_validate_single_values", AsyncMock())
    search = AsyncMock(
        side_effect=[
            {
                "pit_id": "pit-next",
                "hits": {
                    "hits": [
                        {"_id": "a", "_source": {"score": 10}, "sort": [10, 1]},
                    ]
                },
            },
            {
                "pit_id": "pit-final",
                "hits": {
                    "hits": [
                        {"_id": "b", "_source": {"score": 10}, "sort": [10, 2]},
                    ]
                },
            },
        ]
    )
    monkeypatch.setattr(native.es, "search", search)
    snapshot = {"pitId": "pit-original"}
    _, first = await native._rows(
        {}, snapshot, plan("SELECT _id, score FROM documents ORDER BY score LIMIT 1")
    )
    _, second = await native._rows(
        {}, snapshot, plan("SELECT _id, score FROM documents ORDER BY score LIMIT 1 OFFSET 1")
    )
    assert first == [("a", 10)] and second == [("b", 10)]
    requests = [call.args[2] for call in search.await_args_list]
    assert requests[0]["pit"]["id"] == "pit-original" and requests[1]["pit"]["id"] == "pit-next"
    assert requests[1]["search_after"] == [10, 1]
    assert all(body["sort"][-1] == "_shard_doc" for body in requests)
    assert snapshot["pitId"] == "pit-final"

"""Compiler-only regressions: no database, service, or source connection is opened."""

from types import SimpleNamespace

import sqlglot
from sqlalchemy import Column, Integer, MetaData, Numeric, String, Table
from sqlglot import exp

from app.common.sql_guard import GovernedTable
from app.modules.data.object_composition import compose_binding


def test_each_many_source_is_aggregated_before_join():
    main = Table(
        "composition_parent",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("ontology_id", Integer),
        Column("code", String),
    )
    sources = [
        Table(
            name,
            MetaData(),
            Column("id", Integer, primary_key=True),
            Column("ontology_id", Integer),
            Column("parent_code", String),
            Column("amount", Numeric),
        )
        for name in ("composition_orders", "composition_invoices")
    ]
    properties = [
        SimpleNamespace(api_name=api, backing_column=None, source_column=api, display_name=api)
        for api in ("code", "order_total", "invoice_total")
    ]
    obj = SimpleNamespace(code="Composed", ontology_id=8, properties=properties)
    spec = {
        "version": 2,
        "sources": [
            {
                "table": table.name,
                "mainKey": "code",
                "joinKey": "parent_code",
                "cardinality": "many",
                "fields": {api: {"column": "amount", "aggregate": "sum", "conflict": "reject"}},
            }
            for table, api in zip(sources, ("order_total", "invoice_total"), strict=True)
        ],
    }
    binding = compose_binding(obj, main, ["code"], spec, sources)
    tree = sqlglot.parse_one(binding.source_sql, read="postgres")
    joins = tree.args["joins"]
    assert len(joins) == 2
    for join in joins:
        child = join.this.this
        assert isinstance(child, exp.Select)
        assert len(child.args["group"].expressions) == 2
        assert len(list(child.find_all(exp.Sum))) == 1
        assert join.args["side"] == "LEFT"
    assert binding.projection == frozenset({"code", "order_total", "invoice_total"})
    assert binding.source_metadata["kind"] == "composition"
    assert all(table.db == "public" for table in tree.find_all(exp.Table))


def test_main_null_fallback_is_explicit():
    main = Table(
        "composition_parent",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("ontology_id", Integer),
        Column("code", String),
        Column("label", String),
    )
    child = Table(
        "composition_extra",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("ontology_id", Integer),
        Column("parent_code", String),
        Column("name", String),
    )
    obj = SimpleNamespace(
        code="Composed",
        ontology_id=8,
        properties=[
            SimpleNamespace(api_name=api, backing_column=None, source_column=api, display_name=api)
            for api in ("code", "label")
        ],
    )
    spec = {
        "version": 2,
        "sources": [
            {
                "table": child.name,
                "mainKey": "code",
                "joinKey": "parent_code",
                "cardinality": "one",
                "fields": {"label": {"column": "name", "aggregate": None, "conflict": "coalesce"}},
            }
        ],
    }
    binding = compose_binding(obj, main, ["code", "label"], spec, [child])
    tree = sqlglot.parse_one(binding.source_sql, read="postgres")
    assert len(list(tree.find_all(exp.Coalesce))) == 1
    assert not list(tree.find_all(exp.Group))


def test_managed_child_scope_and_field_governance_precede_composition():
    main = Table("identity_source", MetaData(), Column("id", Integer, primary_key=True),
                 Column("ontology_id", Integer), Column("code", String))
    annotations = Table("ont_m_8_annotations", MetaData(), Column("id", Integer, primary_key=True),
                        Column("ontology_id", Integer), Column("entity_code", String),
                        Column("region", String), Column("label", String), Column("private_note", String))
    columns = {name: annotations.c[name] for name in ("entity_code", "region", "label", "private_note")}
    child = GovernedTable(annotations, "Annotations", columns, projection=frozenset(columns), ontology_id=8)
    obj = SimpleNamespace(code="Entity", ontology_id=8, properties=[
        SimpleNamespace(api_name=key, backing_column=key, source_column=key, display_name=key)
        for key in ("code", "label", "note")
    ])
    spec = {"version": 2, "sources": [{
        "table": child.name, "objectType": child.object_type, "mainKey": "code",
        "joinKey": "entity_code", "cardinality": "one", "fields": {
            "label": {"column": "label", "aggregate": None, "conflict": "reject"},
            "note": {"column": "private_note", "aggregate": None, "conflict": "reject"},
        },
    }]}
    binding = compose_binding(
        obj, main, ["code"], spec, [child],
        scopes={0: ({"field": "region", "op": "=", "value": "north"}, {})},
        visible={0: {"label"}},
    )
    assert "composition_raw_0.region = 'north'" in binding.source_sql
    assert "LEFT OUTER JOIN" in binding.source_sql
    assert "private_note" not in binding.source_sql
    assert binding.source_metadata["fields"]["label"]["objectType"] == child.object_type
    assert binding.projection == frozenset({"code", "label", "note"})

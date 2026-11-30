"""Relation contribution grains, branch pruning and strict plan validation."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from sqlalchemy import Column, Integer, MetaData, Numeric, String, Table, and_, create_engine, literal, or_, select, union

from app.core.errors import AppError
from app.modules.static.metric_relation import Plan, RowFormula, _aligned_measures, _checks, _field, _measure_grain, _measure_query, _requested_fields, parse_relation_plan


PLAN = {
    "schema": 1,
    "root": {"alias": "orders", "objectType": "order"},
    "joins": [],
    "measures": [{"id": "sales", "aggregation": "sum", "expression": "orders.amount",
                  "grain": ["orders"], "allocation": "exclusive"}],
    "dimensions": [],
}


def test_relation_contract_preserves_single_object_default_and_rejects_invalid_grain():
    assert parse_relation_plan({"formula": "COUNT(order)", "def": []}) is None
    metric = {"execDef": {"relationPlan": PLAN}}
    assert parse_relation_plan(metric).root == PLAN["root"]
    for key, value in (("schema", True), ("measures", [])):
        changed = deepcopy(PLAN)
        changed[key] = value
        with pytest.raises(AppError):
            parse_relation_plan({"execDef": {"relationPlan": changed}})
    for grain in (["orders", "orders"], ["unknown"], []):
        changed = deepcopy(PLAN)
        changed["measures"][0]["grain"] = grain
        with pytest.raises(AppError):
            parse_relation_plan({"def": [{"k": "关系聚合", "v": changed}]})
    changed = deepcopy(PLAN)
    changed["measures"][0]["allocation"] = []
    with pytest.raises(AppError):
        parse_relation_plan({"execDef": {"relationPlan": changed}})


def _fixture():
    metadata = MetaData()
    orders = Table("orders", metadata, Column("id", Integer), Column("ontology_id", Integer))
    lines = Table("lines", metadata, Column("id", Integer), Column("ontology_id", Integer),
                  Column("order_id", Integer), Column("amount", Numeric))
    discounts = Table("discounts", metadata, Column("id", Integer), Column("ontology_id", Integer),
                      Column("order_id", Integer), Column("amount", Numeric), Column("category", String))
    aliases = {"o": orders.alias("o"), "l": lines.alias("l"), "d": discounts.alias("d")}
    joins = {
        alias: ({"alias": alias, "parent": "o", "kind": "left"}, "id", "order_id", ["1", "N"])
        for alias in ("l", "d")
    }
    context = {"aliases": aliases, "ontologyId": 1, "joins": joins,
               "plan": Plan({"alias": "o", "objectType": "order"}, [], [], []),
               "mappings": {alias: SimpleNamespace(scope_column="ontology_id") for alias in aliases},
               "primary": {alias: table.c.id for alias, table in aliases.items()}}
    engine = create_engine("sqlite:///:memory:")
    metadata.create_all(engine)
    return engine, context, orders, lines, discounts


def _measure(context, alias="l", *, allocation="exclusive", aggregation="sum"):
    return {"id": "sales", "aggregation": aggregation, "expression": f"{alias}.amount",
            "grain": [alias], "allocation": allocation, "value": context["aliases"][alias].c.amount,
            "references": {(alias, "amount")}}


def test_sibling_branches_do_not_multiply_equal_valued_facts():
    engine, context, orders, lines, discounts = _fixture()
    with engine.begin() as conn:
        conn.execute(orders.insert(), [{"id": 1, "ontology_id": 1}])
        conn.execute(lines.insert(), [
            {"id": 11, "ontology_id": 1, "order_id": 1, "amount": 10},
            {"id": 12, "ontology_id": 1, "order_id": 1, "amount": 10},
        ])
        conn.execute(discounts.insert(), [
            {"id": 21, "ontology_id": 1, "order_id": 1, "amount": 3, "category": "a"},
            {"id": 22, "ontology_id": 1, "order_id": 1, "amount": 3, "category": "b"},
        ])
        query, checks = _measure_query(context, _measure(context), [literal("当前")], [], None, constant_bucket=True)
        assert "discounts" not in str(query)
        assert conn.execute(select(query.c.sales)).scalar_one() == 20
        assert all(not conn.execute(select(check)).scalar_one() for _, check in checks)
        groups = [literal("当前"), context["aliases"]["d"].c.category]
        _, checks = _measure_query(context, _measure(context), groups, [], None, constant_bucket=True)
        assert conn.execute(select(checks[-1][1])).scalar_one()
        query, checks = _measure_query(context, _measure(context, allocation="per_group"), groups, [], None,
                                       constant_bucket=True)
        assert sorted(conn.execute(select(query.c.sales)).scalars()) == [20, 20]
        assert all(not conn.execute(select(check)).scalar_one() for _, check in checks)
    engine.dispose()


def test_two_hop_measure_filter_counts_each_qualifying_line_once():
    engine, context, orders, lines, discounts = _fixture()
    context["joins"]["d"] = ({"alias": "d", "parent": "l", "kind": "left"}, "id", "order_id", ["1", "N"])
    discount = context["aliases"]["d"].c
    denominator = {**_measure(context, aggregation="count"), "value": literal(1)}
    numerator = {**denominator, "predicate": discount.category == "late"}
    group = [literal("当前")]
    conditions = [or_(discount.category.is_(None), discount.category != "cancelled")]
    with engine.begin() as conn:
        conn.execute(orders.insert(), [{"id": 1, "ontology_id": 1}])
        conn.execute(lines.insert(), [
            {"id": 11, "ontology_id": 1, "order_id": 1, "amount": 10},
            {"id": 12, "ontology_id": 1, "order_id": 1, "amount": 10},
        ])
        conn.execute(discounts.insert(), [
            {"id": 21, "ontology_id": 1, "order_id": 11, "amount": 3, "category": "late"},
            {"id": 22, "ontology_id": 1, "order_id": 11, "amount": 3, "category": "late"},
        ])
        total, _ = _measure_query(context, denominator, group, conditions, None, constant_bucket=True)
        late, _ = _measure_query(context, numerator, group, conditions, None, constant_bucket=True)
        cohort, _ = _measure_grain(context, numerator, group, conditions, None)
        assert conn.execute(select(total.c.sales)).scalar_one() == 2
        assert conn.execute(select(late.c.sales)).scalar_one() == 1
        assert conn.execute(select(cohort.c.k0)).scalars().all() == [11]
    engine.dispose()


def test_null_grain_is_skipped_and_null_value_conflicts_are_detected():
    engine, context, orders, lines, _ = _fixture()
    with engine.begin() as conn:
        conn.execute(orders.insert(), [{"id": 1, "ontology_id": 1}])
        measure = _measure(context, aggregation="count")
        measure["value"] = literal(1)
        query, _ = _measure_query(context, measure, [literal("当前")], [], None, constant_bucket=True)
        assert conn.execute(select(query.c.sales)).scalar_one() == 0
        conn.execute(lines.insert(), [
            {"id": 11, "ontology_id": 1, "order_id": 1, "amount": None},
            {"id": 11, "ontology_id": 1, "order_id": 1, "amount": 10},
        ])
        _, checks = _measure_query(context, _measure(context), [literal("当前")], [], None, constant_bucket=True)
        assert conn.execute(select(checks[0][1])).scalar_one()
        assert any(conn.execute(select(check)).scalar_one() for _, check in _checks(context))
    engine.dispose()


def test_pruned_inner_branch_keeps_existence_and_shared_parent_constraints():
    engine, context, orders, lines, discounts = _fixture()
    credits = Table("credits", MetaData(), Column("id", Integer), Column("ontology_id", Integer),
                    Column("line_id", Integer))
    credits.create(engine)
    context["aliases"]["c"] = credits.alias("c")
    context["primary"]["c"] = context["aliases"]["c"].c.id
    context["mappings"]["c"] = SimpleNamespace(scope_column="ontology_id")
    context["joins"]["d"] = ({"alias": "d", "parent": "l", "kind": "inner"}, "id", "order_id", ["1", "N"])
    context["joins"]["c"] = ({"alias": "c", "parent": "l", "kind": "inner"}, "id", "line_id", ["1", "N"])
    measure = {"id": "sales", "aggregation": "count", "grain": ["o"], "allocation": "exclusive",
               "value": literal(1), "references": set()}
    with engine.begin() as conn:
        conn.execute(orders.insert(), [{"id": 1, "ontology_id": 1}])
        conn.execute(lines.insert(), [
            {"id": 11, "ontology_id": 1, "order_id": 1, "amount": 10},
            {"id": 12, "ontology_id": 1, "order_id": 1, "amount": 10},
        ])
        conn.execute(discounts.insert(), [{"id": 21, "ontology_id": 1, "order_id": 11, "amount": 3, "category": "a"}])
        conn.execute(credits.insert(), [{"id": 31, "ontology_id": 1, "line_id": 12}])
        query, _ = _measure_query(context, measure, [literal("当前")], [], None, constant_bucket=True)
        assert "EXISTS" in str(query)
        assert conn.execute(select(query.c.sales)).scalar_one() == 0
        conn.execute(credits.insert(), [{"id": 32, "ontology_id": 1, "line_id": 11}])
        assert conn.execute(select(query.c.sales)).scalar_one() == 1
    engine.dispose()


def test_configured_api_projection_preserves_source_scopes_without_metadata_column_guessing():
    engine, _, _, _, discounts = _fixture()
    identity = SimpleNamespace(api_name="discountId", display_name="折扣编号", is_pk=True,
                               is_sensitive=False, visibility="visible", transform="", data_type="integer",
                               source_column=None, backing_column=None)
    state = SimpleNamespace(api_name="state", display_name="状态", is_pk=False,
                            is_sensitive=False, visibility="visible", transform="metadata placeholder", data_type="string",
                            source_column=None, backing_column=None)
    obj = SimpleNamespace(code="discount", api_name="Discount", display_name="折扣", pk_property="discountId",
                          properties=[identity, state])
    plan = Plan({"alias": "d", "objectType": "discount"}, [], [
        {"id": "states", "aggregation": "count_distinct", "expression": "d.state",
         "grain": ["d"], "allocation": "exclusive"},
    ], [{"id": "state", "label": "状态", "field": "d.state"}])
    assert _requested_fields({}, plan, {"d": "discount"}, {}, {"discount": obj}) == {"d": {"discountId", "state"}}
    binding = SimpleNamespace(out=["discountId", "state"], cols={"discountId": discounts.c.id, "state": discounts.c.category})
    source = select(discounts.c.id.label("__id"), discounts.c.id.label("discountId"),
                    discounts.c.category.label("state")).where(
                        discounts.c.ontology_id == 1, discounts.c.category != "denied"
                    ).subquery("d")
    context = {"aliases": {"d": source}, "primary": {"d": source.c.__id}, "joins": {}, "plan": plan,
               "mappings": {"d": SimpleNamespace(binding=binding)}}
    formula = RowFormula({"d": obj}, context["mappings"], context["aliases"], 1, None)
    value = formula.column(_field("d.state"))
    assert value is source.c.state
    measure = {**plan.measures[0], "value": value, "references": formula.references}
    with engine.begin() as conn:
        conn.execute(discounts.insert(), [
            {"id": 21, "ontology_id": 1, "order_id": 1, "amount": 3, "category": "allowed"},
            {"id": 22, "ontology_id": 1, "order_id": 1, "amount": 3, "category": "denied"},
            {"id": 23, "ontology_id": 2, "order_id": 1, "amount": 3, "category": "other_ontology"},
        ])
        query, _ = _measure_query(context, measure, [literal("当前")], [], None, constant_bucket=True)
        assert conn.execute(select(query.c.states)).scalar_one() == 1
    engine.dispose()


def test_identity_checks_use_request_range_and_recover_all_rows_of_selected_identity():
    engine, context, orders, lines, _ = _fixture()
    with engine.begin() as conn:
        conn.execute(orders.insert(), [{"id": 1, "ontology_id": 1}, {"id": 2, "ontology_id": 1}])
        conn.execute(lines.insert(), [
            {"id": 12, "ontology_id": 1, "order_id": 1, "amount": 10},
            {"id": 11, "ontology_id": 1, "order_id": 2, "amount": 10},
            {"id": 11, "ontology_id": 1, "order_id": 2, "amount": 20},
            {"id": None, "ontology_id": 1, "order_id": 2, "amount": 30},
        ])
        clean_range = [context["aliases"]["o"].c.id == 1]
        assert all(not conn.execute(select(check)).scalar_one() for _, check in _checks(context, clean_range))
        assert any(conn.execute(select(check)).scalar_one() for _, check in _checks(context))
        conn.execute(lines.insert(), [{"id": 11, "ontology_id": 1, "order_id": 1, "amount": 10}])
        assert any(conn.execute(select(check)).scalar_one() for _, check in _checks(context, clean_range))
    engine.dispose()


def test_missing_left_child_does_not_select_unrelated_null_identity():
    engine, context, orders, lines, _ = _fixture()
    with engine.begin() as conn:
        conn.execute(orders.insert(), [{"id": 1, "ontology_id": 1}, {"id": 2, "ontology_id": 1}])
        conn.execute(lines.insert(), [{"id": None, "ontology_id": 1, "order_id": 2, "amount": 10}])
        checks = _checks(context, [context["aliases"]["o"].c.id == 1])
        assert all(not conn.execute(select(check)).scalar_one() for _, check in checks)
        checks = _checks(context, [context["aliases"]["o"].c.id == 2])
        assert any(conn.execute(select(check)).scalar_one() for _, check in checks)
    engine.dispose()


def test_aligned_missing_counts_are_zero_while_sum_and_average_remain_null():
    engine, context, orders, lines, _ = _fixture()
    measures = [
        {"id": "stores", "aggregation": "sum", "grain": ["o"], "allocation": "exclusive",
         "value": literal(10), "references": set()},
        {**_measure(context, aggregation="count"), "id": "orders", "value": literal(1)},
        {**_measure(context, aggregation="count_distinct"), "id": "distinctOrders",
         "value": context["primary"]["l"]},
        {**_measure(context), "id": "amountSum"},
        {**_measure(context, aggregation="avg"), "id": "amountAverage"},
    ]
    groups = [literal("当前"), context["primary"]["o"]]
    queries = [_measure_query(context, measure, groups, [], None, constant_bucket=True)[0] for measure in measures]
    keys = union(*(select(query.c.g0, query.c.g1) for query in queries)).cte("result_groups")
    combined = keys
    for query in queries:
        combined = combined.outerjoin(query, and_(keys.c.g0.is_not_distinct_from(query.c.g0),
                                                  keys.c.g1.is_not_distinct_from(query.c.g1)))
    values = _aligned_measures(measures, queries)
    statement = select(keys.c.g1, (values["stores"] + values["orders"] + values["distinctOrders"]).label("total"),
                       values["amountSum"], values["amountAverage"]).select_from(combined).order_by(keys.c.g1)
    with engine.begin() as conn:
        conn.execute(orders.insert(), [{"id": 1, "ontology_id": 1}, {"id": 2, "ontology_id": 1}])
        conn.execute(lines.insert(), [
            {"id": 11, "ontology_id": 1, "order_id": 1, "amount": 10},
            {"id": 12, "ontology_id": 1, "order_id": 1, "amount": 10},
        ])
        rows = conn.execute(statement).all()
        assert tuple(rows[0]) == (1, 14, 20, 10)
        assert tuple(rows[1]) == (2, 10, None, None)
    engine.dispose()

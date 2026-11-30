"""Translate retained, authorized single-source reads into live Workshop object selections."""
from decimal import Decimal

from sqlglot import exp

from app.common.sql_guard import assert_single_select, governed_tables, normalize_read_identifiers
from app.core.errors import AppError
from app.modules.qa.explore_api import _bind
from app.modules.qa.retained import authorize_turn
from app.modules.qa.schemas import WorkshopConfig
from app.modules.qa.workshop_config import validate_config


def _value(node):
    if isinstance(node, exp.Boolean):
        return node.this
    if isinstance(node, exp.Literal) and node.is_string:
        return node.this
    negative = isinstance(node, exp.Neg)
    if negative:
        node = node.this
    if not isinstance(node, exp.Literal) or node.is_string:
        raise ValueError
    number = Decimal(("-" if negative else "") + node.this)
    if not number.is_finite() or abs(number.adjusted()) > 308:
        raise ValueError
    if number == number.to_integral_value():
        return int(number)
    converted = float(number)
    if Decimal(str(converted)) != number:
        raise ValueError
    return converted


def _combine(kind, left, right):
    if kind == "intersect" and left["kind"] == right["kind"] == "filter" and left["source"] == right["source"]:
        if not left["filters"].keys() & right["filters"].keys():
            return {**left, "filters": {**left["filters"], **right["filters"]}}
    return {"kind": kind, "left": left, "right": right}


def _selection(node, base, field):
    def condition(column, op, value=None):
        return {"kind": "filter", "source": base, "filters": {
            field(column): {"op": op, **({"value": value} if value is not None else {})}
        }}

    if isinstance(node, exp.Paren):
        return _selection(node.this, base, field)
    if isinstance(node, (exp.And, exp.Or)):
        return _combine("intersect" if isinstance(node, exp.And) else "union",
                        _selection(node.this, base, field), _selection(node.expression, base, field))
    negative = isinstance(node, exp.Not)
    if negative:
        node = node.this
    if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
        return condition(node.this, "notNull" if negative else "isNull")
    if isinstance(node, exp.In) and node.expressions and not (node.args.get("query") or node.args.get("unnest")):
        return condition(node.this, "notIn" if negative else "in", [_value(item) for item in node.expressions])
    if negative:
        raise ValueError
    if isinstance(node, exp.Between) and not node.args.get("symmetric"):
        return _combine("intersect", condition(node.this, "gte", _value(node.args["low"])),
                        condition(node.this, "lte", _value(node.args["high"])))
    for cls, op, reverse in ((exp.EQ, "eq", "eq"), (exp.NEQ, "ne", "ne"), (exp.GT, "gt", "lt"),
                             (exp.GTE, "gte", "lte"), (exp.LT, "lt", "gt"), (exp.LTE, "lte", "gte")):
        if isinstance(node, cls):
            if isinstance(node.this, exp.Column):
                return condition(node.this, op, _value(node.expression))
            return condition(node.expression, reverse, _value(node.this))
    raise ValueError


def _flat_table(tree):
    if not isinstance(tree, exp.Select) or any(value for k, value in tree.args.items()
            if k not in ("expressions", "from_", "from", "where", "group", "order")):
        return None
    tables = list(tree.find_all(exp.Table))
    if len(tables) != 1 or len(list(tree.find_all(exp.Select))) != 1:
        return None
    table = tables[0]
    if (not isinstance(table.this, exp.Identifier) or table.db not in ("", "public") or table.catalog
            or any(value for k, value in table.args.items() if k not in ("this", "db", "alias"))
            or (table.args.get("alias") and table.args["alias"].args.get("columns"))):
        return None
    for item in tree.expressions:
        projection = item.this if isinstance(item, exp.Alias) else item
        if isinstance(projection, (exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max)):
            argument = projection.this
            if isinstance(argument, exp.Distinct) and len(argument.expressions) == 1:
                argument = argument.expressions[0]
            if not isinstance(argument, (exp.Column, exp.Star)):
                return None
        elif not isinstance(projection, (exp.Column, exp.Star)):
            return None
    return table


def _legacy_input(turn):
    saved = turn.sem_plan if isinstance(turn.sem_plan, dict) else {}
    proof = saved.get("queryExecution") or {}
    if not isinstance(proof, dict):
        return None
    sql, finish, step = turn.sql_text, {}, {}
    if proof.get("kind") == "federated-query-v1":
        plan = proof.get("plan") or {}
        if not isinstance(plan, dict):
            return None
        steps, finish = plan.get("steps") or [], plan.get("finish") or {}
        if not isinstance(steps, list) or len(steps) != 1 or not isinstance(finish, dict):
            return None
        step = steps[0]
        if (not isinstance(step, dict) or step.get("navigation") or step.get("latest")
                or finish.get("baseStep") != step.get("id") or finish.get("limit") is not None
                or finish.get("attachments")):
            return None
        sql = step.get("sql")
    elif proof or saved.get("interfaceQuery"):
        return None
    if not isinstance(sql, str) or not 0 < len(sql) <= 12000:
        return None
    return sql, finish, step, proof


def legacy_source_candidate(turn):
    """Metadata-only hint for the chat button; the POST repeats all authorization checks."""
    if getattr(turn, "is_seed", True) or getattr(turn.status, "value", turn.status) != "done":
        return False
    data = _legacy_input(turn)
    if data is None:
        return False
    sql, finish, step, _ = data
    if not step:
        executed = turn.sem_plan.get("execution") if isinstance(turn.sem_plan, dict) else None
        if not isinstance(executed, dict) or executed.get("kind") != "guarded-sql-v1" or executed.get("sql") != sql:
            return False
    try:
        tree = assert_single_select(sql)
        if _flat_table(tree) is None:
            return False
        if where := tree.args.get("where"):
            def column(node):
                if not isinstance(node, exp.Column):
                    raise ValueError
                return node.name
            _selection(where.this, {"kind": "base", "objectType": "_"}, column)
        return all(isinstance(condition, dict) and condition.get("step") == step.get("id")
                   for condition in finish.get("filters", []))
    except (AppError, ArithmeticError, ValueError, KeyError, TypeError, RecursionError):
        return False


async def legacy_turn_source(session, user, turn, catalog):
    data = _legacy_input(turn)
    if data is None:
        return None
    sql, finish, step, proof = data
    await authorize_turn(session, user, turn)
    if step and turn.sql_text:
        from app.modules.qa.retained import authorize_federated
        await authorize_federated(session, user, turn, proof, "read")
    tree = assert_single_select(sql)
    bindings = governed_tables(user.ontology_id, session)
    normalize_read_identifiers(tree, bindings)
    table = _flat_table(tree)
    binding = bindings.get(table.name) if table is not None else None
    if binding is None or step and binding.object_type != step.get("object"):
        return None
    obj = next((o for o in catalog["objects"] if o["id"] == binding.object_type), None)
    if obj is None:
        return None
    _, bound = await _bind(session, binding.object_type, allow_dm=True)
    if bound is None or bound.b["table"] != table.name or bound.b.get("joins"):
        return None
    props = {p["api"] for p in obj["properties"] if p.get("filterable") and p.get("governanceMask", "none") == "none"}
    base = {"kind": "base", "objectType": binding.object_type}

    def api(column):
        if not isinstance(column, exp.Column) or column.db or column.catalog or column.table not in ("", table.alias_or_name):
            raise ValueError
        candidates = [p for p, name in bound.b["columns"].items() if name == column.name and p in props]
        if len(candidates) != 1:
            raise ValueError
        return candidates[0]

    try:
        where = tree.args.get("where")
        selection = _selection(where.this, base, api) if where else base
        for condition in finish.get("filters", []):
            if not isinstance(condition, dict) or condition.get("step") != step.get("id"):
                return None
            op = {"ge": "gte", "le": "lte"}.get(condition["op"], condition["op"])
            value = condition.get("value")
            if op not in ("isNull", "notNull") and (value is None or isinstance(value, list) and None in value):
                return None
            key = api(exp.column(condition["field"]))
            pred = {"op": op, **({"value": value} if value is not None else {})}
            selection = {"kind": "filter", "source": selection, "filters": {key: pred}}
        result = {"objectType": binding.object_type}
        if selection["kind"] == "filter" and selection["source"] == base:
            result["filters"] = selection["filters"]
        elif selection != base:
            result["expression"] = selection
        validate_config(WorkshopConfig.model_validate(result), catalog)
        return result
    except (ArithmeticError, KeyError, ValueError, TypeError, RecursionError):
        return None
    except AppError as exc:
        if exc.status_code == 422:
            return None
        raise

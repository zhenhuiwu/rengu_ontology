"""Transport flat page SELECTs through published object/property identities."""

import hashlib
import hmac
import math

from sqlglot import exp

from app.common.sql_guard import assert_single_select, ensure_governed_tables, governed_tables, normalize_read_identifiers
from app.core.errors import AppError
from app.modules.governance.query_guard import check_sql
from app.modules.qa import page_execution as execution
from app.modules.qa.workshop_query_source import _value


class NotPortable(ValueError):
    pass


def require(condition):
    if not condition:
        raise NotPortable("该查询无法唯一映射到已发布的对象与属性")


_ALLOWED = (exp.Select, exp.From, exp.Join, exp.Table, exp.TableAlias, exp.Column, exp.Identifier, exp.Alias,
            exp.Star, exp.Count, exp.Max, exp.Min, exp.Avg, exp.Sum, exp.Distinct, exp.Where, exp.Group, exp.Order,
            exp.Ordered, exp.Having, exp.Limit, exp.Offset, exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE,
            exp.And, exp.Or, exp.Is, exp.Not, exp.Null, exp.In, exp.Between, exp.Like, exp.ILike, exp.Literal,
            exp.Neg, exp.Parameter, exp.Boolean, exp.Paren, exp.Add, exp.Sub, exp.Mul, exp.Div)


def _args(node, allowed):
    return all(key in allowed for key, value in node.args.items() if value is not None and value is not False and value != [])


def _identifier(node):
    require(isinstance(node, exp.Identifier))
    return node.name if node.args.get("quoted") else node.name.lower()


def _parse(sql):
    require(isinstance(sql, str) and 0 < len(sql) <= 20000)
    tree = assert_single_select(sql)
    require(isinstance(tree, exp.Select) and _args(tree, {"expressions", "from_", "joins", "where", "having", "group",
                                                         "order", "limit", "offset", "distinct"}))
    nodes = list(tree.walk())
    require(1 <= len(nodes) <= 600 and all(isinstance(node, _ALLOWED) for node in nodes))
    require(all(isinstance(n.parent, exp.Count) and n.parent.this is n for n in tree.find_all(exp.Star)))
    for node in nodes:
        node.comments = None
    tables = [tree.args["from_"].this] if tree.args.get("from_") else []
    for join in tree.args.get("joins") or []:
        require(_args(join, {"this", "side", "kind", "on"}) and join.args.get("on") is not None)
        tables.append(join.this)
    require(1 <= len(tables) <= 9)
    for table in tables:
        require(isinstance(table, exp.Table) and _args(table, {"this", "db", "alias"}))
        require(isinstance(table.this, exp.Identifier) and not getattr(table.args.get("alias"), "columns", []))
    require(len(tables) == len(list(tree.find_all(exp.Table))) and len(list(tree.find_all(exp.Select))) == 1)
    return tree, tables


def _param_field(node):
    parent = node.parent
    if isinstance(parent, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Is, exp.Like, exp.ILike)):
        field = parent.expression if node is parent.this else parent.this
    elif isinstance(parent, (exp.In, exp.Between)) and node is not parent.this:
        field = parent.this
    else:
        raise NotPortable("查询值缺少明确的属性来源")
    require(isinstance(field, exp.Column))
    return field


def _ordinal(node):
    if isinstance(node.parent, exp.Count) and isinstance(node, exp.Literal) and not node.is_string and node.this == "1":
        return True
    if isinstance(node.parent, (exp.Limit, exp.Offset, exp.Ordered, exp.Group)):
        require(isinstance(node, exp.Literal) and not node.is_string and node.this.isdigit() and len(node.this) <= 8)
        return True
    return False


def _output_ref(column, tree):
    return (not column.table and isinstance(column.parent, (exp.Ordered, exp.Group))
            and any(isinstance(item, exp.Alias) and _identifier(item.args["alias"]) == _identifier(column.this)
                    for item in tree.selects))


def _set_col(column, table, name):
    column.set("this", exp.to_identifier(name, quoted=True))
    column.set("table", exp.to_identifier(table, quoted=True))


def encode(sql, tables, identity_fields):
    from app.modules.delivery.workshop_assets import _masked

    tree, table_nodes = _parse(sql)
    require(not any(tree.find_all(exp.Parameter)))
    aliases, sources = {}, []
    for index, table in enumerate(table_nodes, 1):
        source = tables.get(table.name)
        alias = table.args["alias"].this if table.args.get("alias") else table.this
        name = _identifier(alias)
        require(source and name not in aliases)
        code, columns = source["objectType"], source["columns"]
        require(code in identity_fields)
        record = {"objectType": code, "fields": []}
        tag = f"r{index}"
        aliases[name] = (record, tag, columns)
        sources.append(record)
        table.replace(exp.Table(this=exp.to_identifier(tag, quoted=True)))
    origins = {}
    for column in list(tree.find_all(exp.Column)):
        require(not column.db and not column.catalog)
        if _output_ref(column, tree):
            continue
        name = _identifier(column.this)
        qualifier = column.args.get("table")
        candidates = [aliases.get(_identifier(qualifier))] if qualifier is not None else list(aliases.values())
        matches = [(record, tag, prop) for candidate in candidates if candidate
                   for record, tag, columns in (candidate,) for prop, physical in columns.items() if name in physical]
        require(len(matches) == 1)
        record, tag, prop = matches[0]
        fields = record["fields"]
        if prop not in fields:
            fields.append(prop)
        origins[id(column)] = (record["objectType"], prop)
        if column.parent is tree:
            # Explicit output aliases survive. Bare source columns get portable property names.
            alias = exp.Alias(this=column.copy(), alias=exp.to_identifier(prop, quoted=True))
            column.replace(alias)
            column = alias.this
        _set_col(column, tag, f"p{fields.index(prop) + 1}")
    parameters = {}
    for node in list(tree.walk()):
        if not isinstance(node, (exp.Literal, exp.Boolean)) or _ordinal(node):
            continue
        operand = node.parent if isinstance(node.parent, exp.Neg) else node
        field = _param_field(operand)
        code, prop = origins[id(field)]
        value = _value(operand)
        index = str(len(parameters) + 1)
        parameters[index] = _masked(value, identity_fields[code][prop]) if prop in identity_fields[code] else value
        operand.replace(exp.Parameter(this=exp.Literal.number(index)))
    result = {"sql": tree.sql(dialect="postgres", comments=False), "sources": sources, "parameters": parameters}
    inspect(result)
    return result


def inspect(logical):
    if not isinstance(logical, dict) or set(logical) != {"sql", "sources", "parameters"}:
        raise NotPortable("表格卡片缺少可移植查询合同")
    tree, tables = _parse(logical["sql"])
    sources, parameters = logical["sources"], logical["parameters"]
    require(isinstance(sources, list) and len(sources) == len(tables) and isinstance(parameters, dict))
    columns = {}
    for index, (table, source) in enumerate(zip(tables, sources, strict=True), 1):
        tag = f"r{index}"
        require(table.name == tag and not table.db and not table.alias and isinstance(source, dict)
                and set(source) == {"objectType", "fields"} and isinstance(source["objectType"], str)
                and 1 <= len(source["objectType"]) <= 64 and isinstance(source["fields"], list)
                and len(source["fields"]) <= 128 and all(isinstance(f, str) and 0 < len(f) <= 128 for f in source["fields"])
                and len(set(source["fields"])) == len(source["fields"]))
        columns.update({(tag, f"p{i}"): (source["objectType"], prop) for i, prop in enumerate(source["fields"], 1)})
    referenced = set()
    for column in tree.find_all(exp.Column):
        if _output_ref(column, tree):
            continue
        key = column.table, column.name
        require(not column.catalog and not column.db and key in columns)
        referenced.add(key)
    require(referenced == columns.keys())
    inputs = {}
    for node in tree.walk():
        if isinstance(node, exp.Parameter):
            require(isinstance(node.this, exp.Literal) and not node.this.is_string)
            key = node.this.this
            require(key not in inputs and key in parameters)
            field = _param_field(node)
            origin = columns.get((field.table, field.name))
            require(origin is not None)
            inputs[key] = origin
        elif isinstance(node, (exp.Literal, exp.Boolean)) and not isinstance(node.parent, exp.Parameter):
            require(_ordinal(node))
    require(set(parameters) == set(inputs) == {str(n) for n in range(1, len(inputs) + 1)})
    for value in parameters.values():
        if isinstance(value, dict):
            require(set(value) <= {"$target", "objectType", "valueType"} and value.get("$target") == "scalar"
                    and value.get("valueType") in (None, "number", "boolean")
                    and ("objectType" not in value or isinstance(value["objectType"], str) and 1 <= len(value["objectType"]) <= 64))
        else:
            require(type(value) in (int, float, str, bool) and (not isinstance(value, float) or math.isfinite(value)))
    return tree, tables, columns, inputs


def check_inputs(logical, identities):
    _, _, _, inputs = inspect(logical)
    for key, (code, prop) in inputs.items():
        if prop in identities[code]:
            value = logical["parameters"][key]
            require(isinstance(value, dict) and value.get("objectType") == identities[code][prop])


def decode(logical, tables):
    tree, ltables, columns, inputs = inspect(logical)
    mapped = {}
    for table, source in zip(ltables, logical["sources"], strict=True):
        choices = [(name, entry) for name, entry in tables.items() if entry["objectType"] == source["objectType"]
                   and all(entry["columns"].get(field) for field in source["fields"])]
        require(len(choices) == 1)
        name, entry = choices[0]
        mapped[table.name] = entry["columns"]
        table.set("alias", exp.TableAlias(this=table.this.copy()))
        table.set("this", exp.to_identifier(name, quoted=True))
    for column in tree.find_all(exp.Column):
        if not _output_ref(column, tree):
            _, prop = columns[(column.table, column.name)]
            column.set("this", exp.to_identifier(mapped[column.table][prop][0], quoted=True))
    for node in list(tree.find_all(exp.Parameter)):
        key = node.this.this
        value = logical["parameters"][key]
        require(key in inputs and not isinstance(value, dict))
        node.replace(exp.convert(value))
    sql = tree.sql(dialect="postgres")
    assert_single_select(sql)
    return sql


def _tables(session, release, bindings):
    public = execution.public_property_columns(release, bindings)
    return {name: {"objectType": bindings[name].object_type, "columns": fields} for name, fields in public.items()
            if not bindings[name].inherit}


async def extract(session, user, card, release, catalog):
    from app.modules.delivery.workshop_assets import _identity_fields

    await ensure_governed_tables(session)
    plan = await execution.validate_plan(card, release, session)
    if (card.sem_plan or {}).get("metricColumns"):
        raise NotPortable("含指标钻取依据的查询须映射本地卡片")
    bindings = governed_tables(user.ontology_id, session)
    tree = assert_single_select(plan["sql"])
    normalize_read_identifiers(tree, bindings)
    await check_sql(session, user, tree, bindings)
    codes = {bindings[t.name].object_type for t in tree.find_all(exp.Table) if t.name in bindings}
    identities = {code: _identity_fields(catalog, code) for code in codes}
    return encode(tree.sql(dialect="postgres"), _tables(session, release, bindings), identities)


async def materialize(session, user, logical, release):
    if release is None:
        raise execution.unavailable("表格卡片需要目标本体的已发布版本")
    await ensure_governed_tables(session)
    bindings = governed_tables(user.ontology_id, session)
    sql = decode(logical, _tables(session, release, bindings))
    tree = assert_single_select(sql)
    normalize_read_identifiers(tree, bindings)
    execution.public_columns(sql, release, session)
    await check_sql(session, user, tree, bindings)
    plan = execution.saved_plan(sql, release)
    plan["deliveryProof"] = proof(plan, release.ontology_id)
    return {"sem_plan": {"execution": plan}}


def proof(plan, ontology_id):
    from app.modules.data.secrets import signing_key_material
    from app.modules.delivery.contracts import digest

    content = digest([ontology_id, plan["releaseId"], plan["releaseVer"], plan["sql"]])
    return hmac.new(signing_key_material(), ("rengu:delivery:guarded-page:" + content).encode(), hashlib.sha256).hexdigest()

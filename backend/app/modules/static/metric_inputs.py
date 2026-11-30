"""Bounded authorized metric inputs, shared by native ES execution and fixed-input replay."""

from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
import json
import math

from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, String, cast, column, false, literal, select, values
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import visitors

from app.common.sql_guard import run_guarded
from app.core.errors import AppError
from app.modules.static.metric_execution_contract import digest

MAX_INPUT_ROWS = 10000
MAX_INPUT_BYTES = 8 * 1024 * 1024


def unavailable(message, reason="METRIC_INPUT_UNAVAILABLE"):
    return AppError(message, code=reason, status_code=422)


def encode_value(value):
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise unavailable("执行输入包含非有限数值")
        return {"$decimal": str(value)}
    if isinstance(value, datetime):
        return {"$datetime": value.isoformat()}
    if isinstance(value, date):
        return {"$date": value.isoformat()}
    if isinstance(value, dict):
        return {key: encode_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode_value(item) for item in value]
    if isinstance(value, str):
        return str(value)
    if value is None or type(value) in (int, bool) or type(value) is float and math.isfinite(value):
        return value
    raise unavailable("执行输入包含不支持的类型")


def decode_value(value):
    if isinstance(value, dict):
        if set(value) == {"$decimal"}:
            return Decimal(value["$decimal"])
        if set(value) == {"$datetime"}:
            return datetime.fromisoformat(value["$datetime"])
        if set(value) == {"$date"}:
            return date.fromisoformat(value["$date"])
        return {key: decode_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_value(item) for item in value]
    return value


def canonical(value):
    return json.dumps(encode_value(value), ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def authorization(user, purpose):
    # shortcut: changed grants fail closed, add semantic scope inclusion when wider-grant replay is required.
    return digest({"actor": user.id, "roles": user.roles, "rows": user.row_filters, "attrs": user.attrs,
                   "functions": user.func, "ontology": user.ontology_id, "purpose": purpose,
                   "machine": user.api_key_prefix, "scopes": user.api_scopes,
                   "serviceAccount": user.service_account_id})


def input_key(metric):
    return digest({"id": metric["id"], "version": metric.get("version"), "formula": metric.get("formula"),
                   "definition": metric.get("def"), "execution": metric.get("execDef")})


def _complete(source):
    from app.modules.data.external_mirror import mirror_sources

    if any(item.get("mirrorCompleteness") != "full" or not item.get("deletionsAligned")
           or item.get("baselinePending") for item in mirror_sources([source])):
        raise unavailable("执行输入镜像必须完整同步并对齐删除", "RELATION_SOURCE_INCOMPLETE")


async def read_inputs(session, user, context):
    from app.common.source_read import source_metadata
    from app.modules.static.metric_relation import RowFormula
    from sqlglot import exp

    inputs = {}
    resolver = RowFormula(context["objects"], context["mappings"], context["aliases"], context["ontologyId"], session)
    for alias in context["plan"].aliases:
        mapping, table = context["mappings"][alias], context["aliases"][alias]
        requested = context["requested"][alias]
        projected = {resolver.column(exp.column(name, table=alias)).name for name in requested}
        projected.add(context["primary"][alias].name)
        columns = sorted(projected)
        statement = select(*(table.c[name] for name in columns)).select_from(table)
        bound = {"mode": "authorized_root", "maxRows": MAX_INPUT_ROWS}
        if alias in context["joins"]:
            join, left, right, _ = context["joins"][alias]
            parent = inputs[join["parent"]]
            keys = list(dict.fromkeys(row[left] for row in parent["rows"] if row[left] is not None))
            statement = statement.where(table.c[right].in_(keys) if keys else false())
            bound = {"mode": "published_relation_keys", "parent": join["parent"], "relation": join["relation"],
                     "direction": join["direction"], "keyCount": len(keys), "keyDigest": digest(encode_value(keys)),
                     "maxRows": MAX_INPUT_ROWS}
        elif mapping.storage_kind == "elasticsearch":
            raise unavailable("ES明细必须沿真实已发布关系取得有界父键，不能作为全量根来源",
                              "RELATION_ES_REQUIRES_PARENT")
        statement = statement.limit(MAX_INPUT_ROWS + 1)
        if getattr(mapping, "binding", None) is not None:
            from app.modules.qa.readonly import LocalReader, local_read
            from app.common.source_read import statement_sources

            read_sources = [] if mapping.storage_kind == "history" else statement_sources(session, statement)
            if not any(source.get("objectType") == mapping.object_type for source in read_sources):
                read_sources.append(mapping.source_metadata)
            async with local_read(session) as connection:
                result = await LocalReader(session, connection, [] if mapping.storage_kind == "history" else read_sources, actual_sources=read_sources).execute(statement)
        else:
            dialect = postgresql.dialect()
            dialect._backslash_escapes = False
            sql = str(statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
            result = await run_guarded(await session.connection(), sql, user, session=session)
        rows = [dict(row) for row in result.mappings().all()]
        if len(rows) > MAX_INPUT_ROWS:
            raise unavailable("单个来源输入超过10000行，无法完整计算，请缩小已授权来源范围",
                              "RELATION_INPUT_INCOMPLETE")
        sources = session.info.get("last_guarded_sources", [])
        source = next((item for item in sources if item.get("objectType") == mapping.object_type), None)
        if source is None:
            raise unavailable("读取未取得实际来源证明，不能保存或汇总输入")
        additional_sources = [item for item in sources if item.get("objectType") != mapping.object_type]
        if additional_sources:
            source = {**source, "dataSources": [*(source.get("dataSources") or []), *additional_sources]}
        _complete(source)
        if mapping.storage_kind == "mirror" and "mirrorCompleteness" not in source:
            raise unavailable("镜像缺少完整性证明", "RELATION_SOURCE_INCOMPLETE")
        inputs[alias] = {"objectType": mapping.object_type, "columns": columns, "rows": rows,
                         "source": source_metadata(source), "complete": True, "bound": bound}
        if len(canonical(inputs).encode("utf-8")) > MAX_INPUT_BYTES:
            raise unavailable("指标完整输入超过8MB，无法持久捕获", "RELATION_INPUT_INCOMPLETE")
    return inputs


def materialize(context, inputs):
    """Retain the existing independent grain aggregates over exact retained source rows."""
    if not isinstance(inputs, dict) or set(inputs) != set(context["aliases"]):
        raise unavailable("固定执行输入的对象角色集合不完整")
    aliases = {}
    for alias, original in context["aliases"].items():
        item = inputs.get(alias)
        if (not isinstance(item, dict) or item.get("objectType") != context["objects"][alias].code
                or item.get("complete") is not True or not isinstance(item.get("rows"), list)
                or len(item["rows"]) > MAX_INPUT_ROWS):
            raise unavailable("固定执行输入缺失或对象身份不一致")
        columns = item.get("columns")
        if (not isinstance(columns, list) or not columns or any(not isinstance(name, str) for name in columns)
                or len(set(columns)) != len(columns) or any(name not in original.c for name in columns)):
            raise unavailable("固定执行输入列与当前受控映射不一致")
        required = {context["primary"][alias].name}
        for target, (join, left, right, _) in context["joins"].items():
            if alias == join["parent"]:
                required.add(left)
            if alias == target:
                required.add(right)
        expressions = [context["temporal"], context["predicate"],
                       *(item["column"] for item in context["dimensions"]),
                       *(item["value"] for item in context["measures"]),
                       *(item.get("predicate") for item in context["measures"])]
        required.update(node.name for expression in expressions if expression is not None
                        for node in visitors.iterate(expression) if getattr(node, "table", None) is original)
        if not required <= set(columns):
            raise unavailable("固定执行输入缺少贡献身份、关系键或计算列")
        types = [original.c[name].type for name in columns]
        records = []
        for row in item["rows"]:
            if not isinstance(row, dict) or set(row) != set(columns):
                raise unavailable("固定执行输入列不完整")
            record = []
            for name, kind in zip(columns, types, strict=True):
                value = row[name]
                if value is not None and isinstance(kind, (Date, DateTime)) and isinstance(value, str):
                    try:
                        value = datetime.fromisoformat(value) if isinstance(kind, DateTime) else date.fromisoformat(value)
                    except ValueError:
                        raise unavailable("固定输入日期与来源声明不一致") from None
                if value is not None:
                    valid = (type(value) is bool if isinstance(kind, Boolean) else
                             type(value) is int if isinstance(kind, Integer) else
                             type(value) in (int, float, Decimal) if isinstance(kind, Numeric) else
                             isinstance(value, str) if isinstance(kind, String) else
                             isinstance(value, datetime) if isinstance(kind, DateTime) else
                             type(value) is date if isinstance(kind, Date) else False)
                    if not valid:
                        raise unavailable("固定输入标量类型与来源声明不一致，不能隐式转换")
                record.append(cast(literal(value, type_=kind), kind))
            records.append(tuple(record))
        if records:
            aliases[alias] = values(*(column(name, kind) for name, kind in zip(columns, types, strict=True))).data(records).cte(alias)
        else:
            aliases[alias] = select(*(cast(None, kind).label(name) for name, kind in zip(columns, types, strict=True))).where(false()).cte(alias)

    def replace(node):
        table = getattr(node, "table", None)
        if table is not None and table.name in aliases and table is context["aliases"][table.name]:
            return aliases[table.name].c[node.name]
        return None

    def expression(value):
        return visitors.replacement_traverse(value, {}, replace) if value is not None else None

    result = {**context, "aliases": aliases, "sourceMode": "fixed_inputs",
              "primary": {alias: aliases[alias].c[value.name] for alias, value in context["primary"].items()},
              "temporal": expression(context["temporal"]), "predicate": expression(context["predicate"]),
              "dimensions": [{**item, "column": expression(item["column"])} for item in context["dimensions"]],
              "measures": [{**item, "value": expression(item["value"]), "predicate": expression(item.get("predicate"))}
                           for item in context["measures"]]}
    result["mappings"] = {}
    from types import SimpleNamespace

    for alias, mapping in context["mappings"].items():
        result["mappings"][alias] = SimpleNamespace(source_metadata=inputs[alias]["source"],
            storage_kind=mapping.storage_kind, object_type=mapping.object_type, name=mapping.name)
    result["inputProof"] = {"schema": 1, "complete": True, "digest": digest(encode_value(inputs)),
        "sources": [{"alias": alias, "objectType": item["objectType"], "rowCount": len(item["rows"]),
                     "columns": item["columns"], "bound": item.get("bound")} for alias, item in inputs.items()]}
    return result


async def prepare_inputs(session, user, metric, context):
    replay = session.info.get("metric_input_replay")
    capture = session.info.get("metric_input_capture")
    native = any(mapping.storage_kind == "elasticsearch" for mapping in context["mappings"].values())
    if replay is None and capture is None and not native and context["sourceMode"] != "mixed":
        return context
    key = input_key(metric)
    if replay is not None:
        if key not in replay:
            raise unavailable("该执行未捕获所需指标输入，不能读取当前行补造历史")
        inputs = replay[key]
    elif capture is not None and key in capture:
        inputs = capture[key]
    else:
        from app.modules.qa.readonly import shared_local_reads

        async with shared_local_reads(session):
            inputs = await read_inputs(session, user, context)
        if capture is not None:
            capture[key] = inputs
    return materialize(context, inputs)


async def single_object_relation(session, metric, user):
    """Compile the existing single-object formula before lifting its aggregates to grains."""
    from sqlglot import exp
    from app.common.ontology import require_ontology_id
    from app.modules.static.models import ObjectType
    from app.modules.static.metric_trial import compile_metric, execution_bindings, parse_formula
    from app.modules.static.metric_versions import exec_def, with_exec

    objects = list(await session.scalars(select(ObjectType)))
    bound, _, _, time_field, _ = compile_metric(metric, objects, require_ontology_id(session),
        await execution_bindings(session, objects, metric), session=session)
    tree = parse_formula(metric["formula"])

    def row_expression(node):
        result = node.copy()
        for field in result.find_all(exp.Column):
            if (not field.table and isinstance(field.parent, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE))
                    and field is field.parent.expression):
                field.replace(exp.Literal.string(field.name))
                continue
            prop = bound.property(bound.object, field.name)
            field.set("this", exp.to_identifier(prop.api_name))
            field.set("table", exp.to_identifier("base"))
        return result.sql(dialect="postgres")

    measures = []
    formula = tree.expressions[0].copy()
    for aggregate in list(formula.find_all(exp.AggFunc)):
        if not isinstance(aggregate, (exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max)):
            raise unavailable("当前聚合不支持固定输入捕获")
        arg = aggregate.this
        count_identity = isinstance(aggregate, exp.Count) and (
            isinstance(arg, exp.Star) or isinstance(arg, exp.Column) and not arg.table
        )
        distinct = isinstance(arg, exp.Distinct)
        if distinct:
            arg = arg.expressions[0]
        identifier = f"m{len(measures) + 1}"
        measures.append({"id": identifier, "aggregation": "count_distinct" if distinct else aggregate.key,
                         "expression": None if count_identity else row_expression(arg),
                         "grain": ["base"], "allocation": "exclusive"})
        replacement = exp.column(identifier)
        if aggregate is formula:
            formula = replacement
        else:
            aggregate.replace(replacement)
    metadata = exec_def(metric.get("def"))
    predicates = [tree.args["where"].this] if tree.args.get("where") else []
    if metadata.get("defaultFilter"):
        predicates.append(parse_formula("1 WHERE " + metadata["defaultFilter"], normalize_separators=True).args["where"].this)
    rows = deepcopy(metric.get("def") or [])
    rows = with_exec(rows, "relationPlan", {"schema": 1, "root": {"alias": "base", "objectType": bound.object.code},
                                         "joins": [], "measures": measures, "dimensions": []})
    rows = with_exec(rows, "timeField", row_expression(parse_formula(time_field).expressions[0]) if time_field else None)
    rows = with_exec(rows, "defaultFilter", " AND ".join(f"({row_expression(item)})" for item in predicates) or None)
    return {**metric, "formula": formula.sql(dialect="postgres"), "def": rows, "execDef": {}}

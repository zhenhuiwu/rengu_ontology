"""Explicit relation-grain metrics over authorized governed SQL sources."""

from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
import re

from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, String, and_, cast, distinct, exists, func, literal, or_, select, true, union
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import selectinload
from sqlglot import exp

from app.common.object_identity import primary_column, property_binding
from app.common.auth import check_func
from app.common.ontology import require_ontology_id
from app.common.sql_guard import ensure_governed_tables, governed_tables, run_guarded
from app.core import clock
from app.core.errors import AppError
from app.core.schema import display_time
from app.modules.static.metric_trial import BoundFormula, metric_column, metric_window, parse_formula
from app.modules.static.models import DefStatus, LinkType, ObjectStatus, ObjectType


MAX_GROUPS = 10000
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
AGGREGATIONS = {"sum", "count", "avg", "min", "max", "count_distinct"}


def invalid(message, reason="RELATION_PLAN_INVALID"):
    return AppError(message, code="METRIC_RELATION_INVALID", status_code=422, details={"reason": reason})


def _name(value):
    return isinstance(value, str) and NAME.fullmatch(value) is not None


@dataclass
class Plan:
    root: dict
    joins: list
    measures: list
    dimensions: list

    @property
    def aliases(self):
        return [self.root["alias"], *[join["alias"] for join in self.joins]]


def parse_relation_plan(metric):
    rows = [row.get("v") for row in metric.get("def", []) or []
            if isinstance(row, dict) and row.get("k") == "关系聚合"]
    execution = metric.get("execDef")
    if execution is None:
        execution = {}
    if not isinstance(execution, dict):
        raise invalid("指标执行定义必须为对象")
    value = execution.get("relationPlan")
    if rows:
        if len(rows) != 1 or value is not None and value != rows[0]:
            raise invalid("指标保存了不同的关系聚合合同")
        value = rows[0]
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) != {"schema", "root", "joins", "measures", "dimensions"}
            or type(value["schema"]) is not int or value["schema"] != 1):
        raise invalid("关系聚合合同须使用schema 1并明确根对象、关系、度量和维度")
    root, joins, measures, dimensions = (value[key] for key in ("root", "joins", "measures", "dimensions"))
    if (not isinstance(root, dict) or set(root) != {"alias", "objectType"}
            or not _name(root["alias"]) or not isinstance(root["objectType"], str)
            or not 0 < len(root["objectType"]) <= 64):
        raise invalid("根对象须指定稳定对象编码和字母开头的唯一别名")
    if not isinstance(joins, list) or len(joins) > 7:
        raise invalid("关系聚合最多关联8个对象")
    depths = {root["alias"]: 0}
    for join in joins:
        if (not isinstance(join, dict) or set(join) != {"alias", "parent", "relation", "direction", "kind"}
                or not _name(join["alias"]) or join["alias"] in depths
                or not isinstance(join["parent"], str) or join["parent"] not in depths
                or not isinstance(join["relation"], str) or not 0 < len(join["relation"]) <= 64
                or not isinstance(join["direction"], str) or join["direction"] not in {"forward", "reverse"}
                or not isinstance(join["kind"], str) or join["kind"] not in {"inner", "left"}):
            raise invalid("每跳关系须明确唯一别名、已登记父别名、关系编码、方向和连接方式")
        depths[join["alias"]] = depths[join["parent"]] + 1
        if depths[join["alias"]] > 4:
            raise invalid("关系路径最多4跳")
    if not isinstance(measures, list) or not 1 <= len(measures) <= 16:
        raise invalid("关系指标需要1至16项度量")
    ids = set()
    for measure in measures:
        if (not isinstance(measure, dict)
                or set(measure) - {"filter"} != {"id", "aggregation", "expression", "grain", "allocation"}
                or not _name(measure["id"]) or measure["id"] in ids
                or not isinstance(measure["aggregation"], str) or measure["aggregation"] not in AGGREGATIONS
                or not isinstance(measure["allocation"], str) or measure["allocation"] not in {"exclusive", "per_group"}):
            raise invalid("度量须明确唯一编号、聚合、表达式、贡献粒度和分组分配方式")
        ids.add(measure["id"])
        grain = measure["grain"]
        if (not isinstance(grain, list) or not 1 <= len(grain) <= 4
                or any(not isinstance(alias, str) or alias not in depths for alias in grain)
                or len(set(grain)) != len(grain)):
            raise invalid("每项度量须指定1至4个不重复的真实对象身份作为贡献粒度")
        expression = measure["expression"]
        if expression is None:
            if measure["aggregation"] != "count":
                raise invalid("只有贡献行数count允许省略表达式")
        elif not isinstance(expression, str) or not expression.strip() or len(expression) > 4000:
            raise invalid("度量表达式须为明确的受控行表达式")
        predicate = measure.get("filter")
        if predicate is not None and (not isinstance(predicate, str) or not predicate.strip() or len(predicate) > 4000):
            raise invalid("度量过滤须为明确的受控条件表达式")
    if not isinstance(dimensions, list) or len(dimensions) > 6:
        raise invalid("关系指标最多定义6个维度")
    dimension_ids = set()
    for dimension in dimensions:
        if (not isinstance(dimension, dict) or set(dimension) != {"id", "label", "field"}
                or not _name(dimension["id"]) or dimension["id"] in dimension_ids
                or not isinstance(dimension["label"], str) or not 0 < len(dimension["label"]) <= 128
                or not isinstance(dimension["field"], str)):
            raise invalid("维度须指定唯一编号、名称和别名属性引用")
        dimension_ids.add(dimension["id"])
    return Plan(root, joins, measures, dimensions)


class RowFormula(BoundFormula):
    def __init__(self, objects, mappings, aliases, ontology_id, session):
        super().__init__(list(objects.values()), ontology_id, session=session)
        self.by_alias, self.mappings, self.aliases = objects, mappings, aliases
        self.references = set()

    def column(self, node):
        if (not isinstance(node, exp.Column) or node.db or node.catalog
                or not node.table or node.table not in self.by_alias):
            raise invalid("关系属性必须使用已登记的alias.prop引用")
        obj, mapping = self.by_alias[node.table], self.mappings[node.table]
        prop = self.property(obj, node.name)
        binding = getattr(mapping, "binding", None)
        if binding is not None:
            if prop.api_name not in binding.out or prop.api_name not in self.aliases[node.table].c:
                raise invalid(f"属性{node.table}.{node.name}没有公开受控映射")
            self.references.add((node.table, prop.api_name))
            return self.aliases[node.table].c[prop.api_name]
        column = metric_column(prop, mapping)
        if column is None or column.name not in self.aliases[node.table].c:
            raise invalid(f"属性{node.table}.{node.name}没有公开受控映射")
        self.references.add((node.table, prop.api_name))
        return self.aliases[node.table].c[column.name]


class ResultFormula(BoundFormula):
    def __init__(self, measures):
        super().__init__([], 0)
        self.measures = measures
        self.references = set()

    def expression(self, node, *, row=False):
        if isinstance(node, exp.Column):
            if node.table or node.db or node.catalog or node.name not in self.measures:
                raise invalid("关系指标公式只能引用已定义的裸度量编号")
            self.references.add(node.name)
            return self.measures[node.name]
        if isinstance(node, exp.Null):
            return literal(None)
        if isinstance(node, (exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max, exp.Case)):
            raise invalid("关系指标公式支持度量四则运算、COALESCE、ABS和ROUND")
        return super().expression(node, row=row)


def _expression(text):
    tree = parse_formula(text)
    if tree.args.get("where"):
        raise invalid("度量和结果表达式不能内嵌WHERE，请使用默认过滤")
    return tree.expressions[0]


def _field(text):
    node = _expression(text)
    if not isinstance(node, exp.Column):
        raise invalid("时间和维度字段须为明确的alias.prop")
    return node


def _requested_fields(metric, plan, codes, edges, definitions):
    from app.modules.qa.object_source import primary_property

    requested = {alias: set() for alias in codes}
    metadata = {row.get("k"): row.get("v") for row in metric.get("def", []) or [] if isinstance(row, dict)}
    execution = metric.get("execDef") or {}
    expressions = [measure["expression"] for measure in plan.measures if measure["expression"] is not None]
    expressions.extend("1 WHERE " + measure["filter"] for measure in plan.measures if measure.get("filter"))
    expressions.extend(dimension["field"] for dimension in plan.dimensions)
    time_field = execution.get("timeField", metadata.get("时间字段"))
    if time_field:
        expressions.append(time_field)
    default_filter = execution.get("defaultFilter", metadata.get("默认过滤"))
    if default_filter:
        if not isinstance(default_filter, str):
            raise invalid("关系默认过滤须为明确文本表达式")
        expressions.append("1 WHERE " + default_filter)
    for text in expressions:
        for node in parse_formula(text, normalize_separators=True).find_all(exp.Column):
            if node.table in requested:
                obj = definitions.get(codes[node.table])
                matches = [prop.api_name for prop in obj.properties if node.name in (prop.api_name, prop.display_name)] if obj else []
                requested[node.table].update(matches or [node.name])
    for alias, (join, relation) in edges.items():
        left, right = ((relation.from_prop, relation.to_prop) if join["direction"] == "forward"
                       else (relation.to_prop, relation.from_prop))
        requested[join["parent"]].add(left)
        requested[alias].add(right)
    for alias, code in codes.items():
        prop = primary_property(definitions[code]) if code in definitions else None
        if prop is None:
            raise invalid(f"对象{code}没有明确的业务主键")
        requested[alias].add(prop.api_name)
    return requested


async def _context(session, user, metric):
    from app.modules.governance.policy import enforce
    from app.modules.qa.federated_catalog import _direct_relation
    from app.modules.static.lineage import identity

    plan = parse_relation_plan(metric)
    if plan is None:
        raise invalid("指标没有关系聚合合同")
    oid = require_ontology_id(session)
    if user.ontology_id != oid:
        raise invalid("指标身份与当前本体不一致")
    check_func(user, "metrics", "view")
    await enforce(session, user, [identity("metric", metric["id"])], "read", unmasked=True)
    session.info["composition_viewer"] = user
    await ensure_governed_tables(session)
    available = list(governed_tables(oid, session).values())
    definitions = {obj.code: obj for obj in await session.scalars(select(ObjectType).where(
        ObjectType.ontology_id == oid, ObjectType.status == ObjectStatus.published
    ).options(selectinload(ObjectType.properties)))}
    relations = {relation.code: relation for relation in await session.scalars(select(LinkType).where(
        LinkType.ontology_id == oid, LinkType.status == DefStatus.published
    ))}
    codes = {plan.root["alias"]: plan.root["objectType"]}
    edges = {}
    for join in plan.joins:
        relation = relations.get(join["relation"])
        if relation is None:
            raise invalid("关系不存在于当前本体的已发布定义")
        if any(not isinstance(key, str) or not key for key in (relation.from_prop, relation.to_prop)):
            raise invalid("已发布关系缺少明确的两端属性键，不能猜测关联字段")
        source, target = ((relation.from_code, relation.to_code) if join["direction"] == "forward"
                          else (relation.to_code, relation.from_code))
        if codes[join["parent"]] != source:
            raise invalid("关系方向与父对象不一致")
        codes[join["alias"]] = target
        edges[join["alias"]] = (join, relation)
    from app.modules.qa.explore_api import _bind, bindings
    from app.modules.qa.object_source import configured_bindings
    as_of = session.info.get("metric_read_as_of")
    configured = set(codes.values()) if as_of is not None else set(bindings(oid)) | {item["objectType"] for item in configured_bindings(oid)}
    # A native governed projection already knows its tenant predicate, row policy, published column
    # mapping and supplemental joins. Use its scoped statement as the input to the SQLAlchemy plan.
    configured.update(g.object_type for g in available if g.projection is not None and g.storage_kind in ("local", "mirror"))
    deployed = {code: (await _bind(session, code, as_of=as_of))[1] for code in set(codes.values()) if code in configured}
    if any(binding is None for binding in deployed.values()):
        raise invalid("配置式对象来源当前不可用，不能借用其他映射")
    def local_binding(binding):
        return binding is not None and (binding.source is None or getattr(binding.source, "storage_kind", None) in ("history", "local", "mirror"))
    bound_local = any(local_binding(binding) for binding in deployed.values())
    all_bound_local = all(local_binding(deployed.get(code)) for code in codes.values())
    requested = _requested_fields(metric, plan, codes, edges, definitions)
    objects, mappings, aliases, primary = {}, {}, {}, {}
    catalog, fields_by_api = {}, {}
    for alias, code in codes.items():
        binding = deployed.get(code)
        binding = binding if local_binding(binding) else None
        candidates = [mapping for mapping in available if mapping.object_type == code
                      and (not mapping.inherit or mapping.inherit.parent.object_type != code)]
        if code not in definitions or binding is None and len(candidates) != 1:
            raise invalid(f"对象{code}没有唯一已发布受控映射")
        obj = definitions[code]
        mapping = candidates[0] if len(candidates) == 1 else None
        if binding is None and mapping.storage_kind not in {"local", "mirror", "elasticsearch"}:
            raise invalid("关系聚合来源必须为受控SQL、完整镜像或原生Elasticsearch",
                          "RELATION_SOURCE_UNSUPPORTED")
        if binding is None and (mapping.ontology_id not in (None, oid)
                                or mapping.storage_kind != "elasticsearch" and mapping.scope_column not in mapping.table.c):
            raise invalid("关系来源缺少本体隔离映射")
        if binding is None and code in deployed and mapping.storage_kind != "mirror":
            raise invalid("配置式远程来源不能借用本地关系映射", "RELATION_SOURCE_UNSUPPORTED")
        if binding is not None:
            selected = requested[alias]
            missing = sorted(selected - set(binding.out))
            if missing:
                raise invalid(f"对象{code}的别名{alias}缺少公开API读取映射字段（{', '.join(missing)}）")
            statement = await binding.stmt(user, metric_read=True)
            aliases[alias] = statement.with_only_columns(
                binding.id_col.label("__id"), *(binding.cols[key].label(key) for key in sorted(selected)),
                maintain_column_froms=True,
            ).subquery(alias)
            primary[alias] = aliases[alias].c.__id
            mapping = SimpleNamespace(binding=binding, table=aliases[alias], name=mapping.name if mapping else binding.base.name,
                                      object_type=code, storage_kind=getattr(binding.source, "storage_kind", "local"), source_metadata=getattr(binding.source, "source_metadata", None) or {
                                          "kind": "configured_local", "objectType": code, "table": binding.base.name,
                                          "sourceType": "PostgreSQL", "readMode": "sql",
                                      })
        else:
            aliases[alias] = mapping.table.alias(alias)
            primary[alias] = aliases[alias].c[primary_column(obj, mapping).name]
        objects[alias], mappings[alias] = obj, mapping
        fields, apis = {}, {}
        for prop in obj.properties:
            if prop.is_sensitive or prop.visibility == "hidden" or binding is None and prop.transform:
                continue
            column = binding.cols.get(prop.api_name) if binding is not None and prop.api_name in binding.out else metric_column(prop, mapping)
            if column is not None:
                fields[column.name] = {"type": prop.data_type}
                apis[prop.api_name] = column.name
        catalog[code] = {"id": code, "api": obj.api_name, "table": mapping.name, "fields": fields}
        fields_by_api[code] = apis
        await enforce(session, user, [identity("object", code)], "read", unmasked=True)
        await enforce(session, user, [identity("object", code)], "aggregate", unmasked=True)
    joins = {}
    filter_refs = set()
    for alias, (join, relation) in edges.items():
        # Roles remain distinct even when both ends use the same object type.
        relation_roles = SimpleNamespace(from_code="from_role", to_code="to_role", via=relation.via,
            from_prop=relation.from_prop, to_prop=relation.to_prop, join_sql=relation.join_sql,
            cardinality=SimpleNamespace(value="1 : N"))
        pair = _direct_relation(relation_roles, catalog[relation.from_code], catalog[relation.to_code],
            {"from_role": fields_by_api[relation.from_code], "to_role": fields_by_api[relation.to_code]})
        if relation.cardinality.value not in {"1 : 1", "1 : N", "N : 1", "N : M"}:
            pair = None
        if pair is None:
            raise invalid("关系必须有明确、类型一致的已发布等值键及可验证基数")
        left, right = pair if join["direction"] == "forward" else pair[::-1]
        if getattr(mappings[join["parent"]], "binding", None) is not None:
            left = relation.from_prop if join["direction"] == "forward" else relation.to_prop
        if getattr(mappings[alias], "binding", None) is not None:
            right = relation.to_prop if join["direction"] == "forward" else relation.from_prop
        if aliases[join["parent"]].c[left].type._type_affinity is not aliases[alias].c[right].type._type_affinity:
            raise invalid("关系两端的实际来源键类型不一致，不能隐式转换后关联")
        sides = [part.strip() for part in relation.cardinality.value.split(":")]
        if join["direction"] == "reverse":
            sides.reverse()
        joins[alias] = (join, left, right, sides)
        filter_refs.update({(join["parent"], relation.from_prop if join["direction"] == "forward" else relation.to_prop),
                            (alias, relation.to_prop if join["direction"] == "forward" else relation.from_prop)})
    row = RowFormula(objects, mappings, aliases, oid, session)
    metadata = {r.get("k"): r.get("v") for r in metric.get("def", []) if isinstance(r, dict)}
    execution = metric.get("execDef") or {}
    time_field = execution.get("timeField", metadata.get("时间字段"))
    if time_field is not None and not isinstance(time_field, str):
        raise invalid("关系时间字段须为明确的alias.prop文本")
    temporal = row.column(_field(time_field)) if time_field else None
    if temporal is not None and not isinstance(temporal.type, (Date, DateTime)):
        raise invalid("关系指标时间字段必须绑定日期或日期时间列")
    dimensions = []
    for dimension in plan.dimensions:
        node = _field(dimension["field"])
        column = row.column(node)
        prop = row.property(objects[node.table], node.name)
        from app.modules.data.object_composition import compatible
        if not isinstance(column.type, (Numeric, Integer, String, Boolean, Date, DateTime)) or not compatible(prop, column):
            raise invalid("维度必须为声明类型与来源一致的标量字段")
        dimensions.append({**dimension, "column": column, "type": prop.data_type})
    default_filter = execution.get("defaultFilter", metadata.get("默认过滤"))
    if default_filter is not None and not isinstance(default_filter, str):
        raise invalid("关系默认过滤须为明确文本表达式")
    predicate = None
    if default_filter:
        tree = parse_formula("1 WHERE " + default_filter, normalize_separators=True)
        predicate = row.predicate(tree.args["where"].this)
    filter_refs.update(row.references)
    measures = []
    aggregate_refs = set()
    for measure in plan.measures:
        row.references = set()
        value = row.expression(_expression(measure["expression"]), row=True) if measure["expression"] is not None else literal(1)
        if measure["aggregation"] in {"sum", "avg"}:
            row.numeric(value)
        if measure["aggregation"] in {"min", "max"} and not isinstance(value.type, (Numeric, Integer, String, Date, DateTime)):
            raise invalid("最小值和最大值需要可排序的标量来源")
        references = set(row.references)
        aggregate_refs.update(references)
        row.references.clear()
        measure_predicate = None
        if measure.get("filter"):
            tree = parse_formula("1 WHERE " + measure["filter"], normalize_separators=True)
            measure_predicate = row.predicate(tree.args["where"].this)
        filter_refs.update(row.references)
        measures.append({**measure, "value": value, "references": references, "predicate": measure_predicate})
    result = ResultFormula({measure["id"]: literal(1, type_=Integer() if measure["aggregation"] in {"count", "count_distinct"}
                                                 else Numeric() if measure["aggregation"] == "avg" else measure["value"].type)
                            for measure in measures})
    result.numeric(result.expression(_expression(metric.get("formula"))))
    if not result.references:
        raise invalid("关系指标公式必须引用已定义度量")
    for alias in plan.aliases:
        obj = objects[alias]
        if getattr(mappings[alias], "binding", None) is not None:
            from app.modules.qa.object_source import primary_property
            pk_props = [primary_property(obj)]
        else:
            pk_name = primary[alias].name
            pk_props = [prop for prop in obj.properties if property_binding(prop, mappings[alias]) == pk_name]
        filter_refs.update((alias, prop.api_name) for prop in pk_props)
    for operation, refs in (("read", filter_refs | aggregate_refs), ("filter", filter_refs), ("aggregate", aggregate_refs)):
        await enforce(session, user, [identity("property", objects[alias].code, field) for alias, field in refs],
                      operation, unmasked=True)
    from app.modules.data.object_composition import enforce_sources
    await enforce_sources(session, user, codes.values())
    return {"plan": plan, "objects": objects, "mappings": mappings, "aliases": aliases, "primary": primary,
            "joins": joins, "temporal": temporal, "timeField": time_field, "dimensions": dimensions,
            "measures": measures, "predicate": predicate, "ontologyId": oid,
            "requested": requested,
            "sourceMode": "bound_local" if all_bound_local else "mixed" if bound_local else "guarded"}


async def relation_details(session, user, metric):
    context = await _context(session, user, metric)
    return {"hasTimeField": context["temporal"] is not None,
            "dimensions": [{key: dimension[key] for key in ("id", "label", "field", "type")} for dimension in context["dimensions"]],
            "objects": sorted({obj.code for obj in context["objects"].values()}),
            "measures": [measure["id"] for measure in context["measures"]], "relationPlanSchema": 1}


def _ancestors(context, needed):
    result = set(needed)
    for alias in list(needed):
        while alias in context["joins"]:
            alias = context["joins"][alias][0]["parent"]
            result.add(alias)
    return result | {context["plan"].root["alias"]}


def _source(context, needed, *, required=None):
    aliases = context["aliases"]
    root = context["plan"].root["alias"]
    source = aliases[root]
    forced = _ancestors(context, {required}) if required is not None else set()
    for alias, (join, left, right, _) in context["joins"].items():
        if alias not in needed:
            continue
        parent = join["parent"]
        condition = aliases[parent].c[left] == aliases[alias].c[right]
        source = source.join(aliases[alias], condition, isouter=join["kind"] == "left" and alias not in forced)
    # Bound.stmt or run_guarded scopes each source before exposing its public projection.
    return source, []


def _inner_constraints(context, needed):
    required = _ancestors(context, {alias for alias, (join, _, _, _) in context["joins"].items()
                                    if join["kind"] == "inner"})
    children = {}
    for alias, (join, _, _, _) in context["joins"].items():
        if alias in required:
            children.setdefault(join["parent"], []).append(alias)

    def branch(alias):
        join, left, right, _ = context["joins"][alias]
        parent = context["aliases"][join["parent"]]
        target = context["aliases"][alias]
        query = select(literal(1)).select_from(target).where(
            parent.c[left] == target.c[right],
            *(branch(child) for child in children.get(alias, [])),
        ).correlate(parent)
        return exists(query)

    return [branch(alias) for parent in needed for alias in children.get(parent, []) if alias not in needed]


def _expression_aliases(context, expressions):
    from sqlalchemy.sql import visitors

    return {node.table.name for expression in expressions for node in visitors.iterate(expression)
            if getattr(node, "table", None) is not None and node.table.name in context["aliases"]}


def _checks(context, conditions=()):
    checks = []
    source_scopes = {}
    condition_aliases = _expression_aliases(context, conditions)
    for alias, table in context["aliases"].items():
        pk = context["primary"][alias]
        needed = _ancestors(context, condition_aliases | {alias})
        # A missing LEFT child is not a source row with a NULL business identity.
        source, scopes = _source(context, needed, required=alias)
        scopes.extend(_inner_constraints(context, needed))
        members = select(pk.label("identity")).select_from(source).where(
            *scopes, *conditions
        ).distinct().correlate(None).cte()
        source_scopes[alias] = or_(
            pk.in_(select(members.c.identity).where(members.c.identity.is_not(None))),
            and_(pk.is_(None), exists(select(literal(1)).select_from(members).where(members.c.identity.is_(None)))),
        )
        query = select(pk).select_from(table).where(source_scopes[alias]).group_by(pk).having(
            or_(pk.is_(None), func.count() > 1)
        )
        checks.append(("RELATION_IDENTITY_INVALID", exists(query)))
    for alias, (join, left, right, sides) in context["joins"].items():
        for name, key, side in ((join["parent"], left, sides[0]), (alias, right, sides[1])):
            if side == "1":
                table = context["aliases"][name]
                column = table.c[key]
                query = select(column).select_from(table).where(source_scopes[name], column.is_not(None)).group_by(column).having(func.count() > 1)
                checks.append(("RELATION_CARDINALITY_VIOLATION", exists(query)))
    return checks


def _measure_grain(context, measure, groups, conditions, temporal):
    if measure.get("predicate") is not None:
        conditions = [*conditions, measure["predicate"]]
    needed = {alias for alias, _ in measure["references"]} | set(measure["grain"])
    # SQL expressions can nest CASE, arithmetic and predicates several levels deep.
    needed.update(_expression_aliases(context, [*groups, *conditions, *([temporal] if temporal is not None else [])]))
    needed = _ancestors(context, needed)
    source, scopes = _source(context, needed)
    scopes.extend(_inner_constraints(context, needed))
    grain = [context["primary"][alias] for alias in measure["grain"]]
    group_columns = [column.label(f"g{index}") for index, column in enumerate(groups)]
    grain_columns = [column.label(f"k{index}") for index, column in enumerate(grain)]
    raw = select(*group_columns, *grain_columns, measure["value"].label("v"),
                 (temporal if temporal is not None else cast(literal(None), DateTime(timezone=True))).label("cutoff")).select_from(source).where(
                     *scopes, *conditions, *(column.is_not(None) for column in grain)
                 ).cte()
    keys = [raw.c[f"g{index}"] for index in range(len(groups))]
    identities = [raw.c[f"k{index}"] for index in range(len(grain))]
    conflicts = select(literal(1)).select_from(raw).group_by(*keys, *identities).having(or_(
        func.count(distinct(raw.c.v)) > 1,
        and_(func.count(raw.c.v) > 0, func.count(raw.c.v) < func.count()),
    ))
    checks = [("RELATION_GRAIN_VALUE_CONFLICT", exists(conflicts))]
    unique = select(*keys, *identities, raw.c.v, func.max(raw.c.cutoff).label("cutoff")).group_by(
        *keys, *identities, raw.c.v
    ).cte()
    if measure["allocation"] == "exclusive":
        memberships = select(*[unique.c[column.name] for column in [*keys, *identities]]).distinct().subquery()
        query = select(literal(1)).select_from(memberships).group_by(
            *(memberships.c[column.name] for column in identities)
        ).having(func.count() > 1)
        checks.append(("RELATION_GRAIN_MULTIPLE_GROUPS", exists(query)))
    return unique, checks


def _measure_query(context, measure, groups, conditions, temporal, *, constant_bucket=False):
    unique, checks = _measure_grain(context, measure, groups, conditions, temporal)
    value = unique.c.v
    operation = measure["aggregation"]
    aggregate = (func.count(distinct(value)) if operation == "count_distinct" else
                 func.avg(value, type_=Numeric()) if operation == "avg" else
                 {"sum": func.sum, "count": func.count, "min": func.min, "max": func.max}[operation](value))
    keys = [unique.c[f"g{index}"] for index in range(len(groups))]
    output_keys = [groups[0].label("g0"), *keys[1:]] if constant_bucket else keys
    aggregate_keys = keys[1:] if constant_bucket else keys
    query = select(*output_keys, aggregate.label(measure["id"]), func.max(unique.c.cutoff).label("cutoff")).group_by(
        *aggregate_keys
    )
    return query.cte(), checks


def _aligned_measures(measures, queries):
    return {measure["id"]: func.coalesce(query.c[measure["id"]], 0)
            if measure["aggregation"] in {"count", "count_distinct"} else query.c[measure["id"]]
            for measure, query in zip(measures, queries, strict=True)}


async def read_relation_statement(session, user, context, statement, timezone):
    if context["sourceMode"] == "fixed_inputs":
        dialect = postgresql.dialect()
        dialect._backslash_escapes = False
        sql = str(statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
        await session.execute(select(func.set_config("TimeZone", str(timezone), True)))
        return (await (await session.connection()).exec_driver_sql(sql)).mappings().all()
    if context["sourceMode"] == "bound_local":
        from app.modules.qa.readonly import LocalReader, local_read

        actual = [mapping.source_metadata for mapping in context["mappings"].values()]
        read_sources = [] if session.info.get("metric_read_as_of") is not None else actual
        async with local_read(session) as connection:
            return (await LocalReader(session, connection, read_sources, actual_sources=actual).execute(statement)).mappings().all()
    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    return (await run_guarded(await session.connection(), sql, user, session=session)).mappings().all()


async def evaluate_relation_metric(session, user, metric, *, days, period, at=None, timezone=None, snapshot=False,
                                   object_kind=None, object_identity=None, _history=False, _visible_start=None,
                                   group_by=None, filters=None, _drill=None):
    context = await _context(session, user, metric)
    from app.modules.static.metric_inputs import prepare_inputs
    context = await prepare_inputs(session, user, metric, context)
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity
    await enforce(session, user, [identity("metric", metric["id"])], "aggregate", unmasked=True)
    temporal = context["temporal"]
    as_of = session.info.get("metric_read_as_of")
    if not isinstance(period, str) or period not in {"day", "week", "month", "none"}:
        raise invalid("关系指标时间桶仅支持整体、日、周或月")
    if snapshot and at is not None:
        raise invalid("当前数据模式不能重建过去快照")
    if not snapshot and temporal is None:
        raise invalid("日期范围计算需要明确的关系指标时间字段")
    if object_identity is not None and (not object_kind or not isinstance(object_identity, str)
                                        or not 0 < len(object_identity) <= 64 or "\x00" in object_identity or snapshot):
        raise invalid("单对象复核须指定真实对象类型、业务编号和明确时间范围")
    dimensions = {dimension["id"]: dimension for dimension in context["dimensions"]}
    group_by = list(dimensions) if group_by is None else group_by
    if (not isinstance(group_by, list) or any(not isinstance(key, str) or key not in dimensions for key in group_by)
            or len(set(group_by)) != len(group_by)):
        raise invalid("分组须引用不重复的已定义维度编号")
    filters = {} if filters is None else filters
    if not isinstance(filters, dict) or any(key not in dimensions for key in filters):
        raise invalid("筛选只能引用已定义维度")
    conditions = [context["predicate"]] if context["predicate"] is not None else []
    from app.modules.qa.federated_query import _typed
    for key, values in filters.items():
        if not isinstance(values, list) or not 1 <= len(values) <= 200:
            raise invalid("维度筛选须为1至200项JSON标量数组")
        converted = [_typed(value, dimensions[key]["type"]) for value in values]
        column = dimensions[key]["column"]
        terms = [column.in_([value for value in converted if value is not None])]
        if None in converted:
            terms.append(column.is_(None))
        conditions.append(or_(*terms))
    cutoff_at = at or clock.now()
    start, end, lo, hi = metric_window(days, at=cutoff_at, timezone=timezone, max_days=731 if _history else 93)
    window_timezone = lo.tzinfo
    if snapshot:
        bucket = literal(display_time(as_of, "timestamp") if as_of else "当前")
    else:
        if isinstance(temporal.type, DateTime):
            day = cast(temporal.op("AT TIME ZONE")(str(lo.tzinfo)), Date)
        else:
            day, lo, hi = temporal, start, end + timedelta(days=1)
        conditions.extend([temporal >= lo, temporal < hi])
        if at is not None and isinstance(temporal.type, DateTime):
            conditions.append(temporal <= cutoff_at)
        if period in {"week", "month"}:
            day = cast(func.date_trunc(period, day), Date)
            if _visible_start is not None:
                visible = _visible_start.astimezone(window_timezone)
                first = visible.replace(day=1) if period == "month" else visible - timedelta(days=visible.weekday())
                first = first.replace(hour=0, minute=0, second=0, microsecond=0)
                conditions.append(or_(temporal < (first if isinstance(temporal.type, DateTime) else first.date()),
                                      temporal >= (visible if isinstance(temporal.type, DateTime) else visible.date())))
        bucket = literal(str(start)) if period == "none" else cast(day, String)
    groups = [bucket, *[dimensions[key]["column"] for key in group_by]]
    object_alias = None
    if object_kind:
        candidates = [alias for alias, obj in context["objects"].items() if obj.code == object_kind]
        if len(candidates) != 1:
            raise invalid("规则对象在关系合同中没有唯一身份映射")
        object_alias = candidates[0]
        groups.append(cast(context["primary"][object_alias], String))
        if object_identity is not None:
            conditions.append(groups[-1] == object_identity)
    if _drill is not None:
        _drill.update(context=context, groups=groups, conditions=conditions, timezone=window_timezone,
                      formula=metric["formula"], group_by=group_by, object_alias=object_alias, temporal=temporal)
    sources = []
    for mapping in context["mappings"].values():
        metadata = dict(mapping.source_metadata or {"objectType": mapping.object_type, "table": mapping.name,
                                                     "sourceType": "PostgreSQL", "readMode": "sql"})
        pending = [metadata]
        while pending:
            source = pending.pop()
            mirrored = "mirrorCompleteness" in source
            if ((mirrored and source.get("mirrorCompleteness") != "full")
                    or mirrored and source.get("kind") != "composition" and not source.get("deletionsAligned")
                    or source is metadata and mapping.storage_kind == "mirror" and not mirrored):
                raise invalid("关系指标需要完整同步并对齐删除的镜像来源", "RELATION_SOURCE_INCOMPLETE")
            pending.extend(source.get("dataSources") or [])
        if metadata and metadata not in sources:
            sources.append(metadata)
    checks, queries = _checks(context, conditions), []
    for measure in context["measures"]:
        query, validation = _measure_query(context, measure, groups, conditions, temporal,
                                           constant_bucket=snapshot or period == "none")
        queries.append(query)
        checks.extend(validation)
    key_queries = [select(*(query.c[f"g{index}"] for index in range(len(groups)))) for query in queries]
    group_keys = (union(*key_queries) if len(key_queries) > 1 else key_queries[0]).cte()
    keys = [group_keys.c[f"g{index}"] for index in range(len(groups))]
    combined = group_keys
    for query in queries:
        combined = combined.outerjoin(query, and_(*(key.is_not_distinct_from(query.c[f"g{index}"])
                                                    for index, key in enumerate(keys))))
    formula = ResultFormula(_aligned_measures(context["measures"], queries))
    value = formula.numeric(formula.expression(_expression(metric["formula"])))
    cutoff = func.greatest(*(query.c.cutoff for query in queries)) if len(queries) > 1 else queries[0].c.cutoff
    result = select(*(key.label(f"g{index}") for index, key in enumerate(keys)), value.label("value"),
                    cutoff.label("cutoff"), literal(True).label("present")).select_from(combined).subquery("relation_result")
    validation = select(*(check.label(f"check_{index}") for index, (_, check) in enumerate(checks))).subquery("relation_checks")
    statement = select(*result.c, *validation.c).select_from(validation.outerjoin(result, true())).order_by(
        *(result.c[f"g{index}"] for index in range(len(groups)))
    ).limit(MAX_GROUPS + 1)
    result_rows = await read_relation_statement(session, user, context, statement, window_timezone)
    for record in result_rows:
        for index, (reason, _) in enumerate(checks):
            if record[f"check_{index}"]:
                raise invalid("关系数据违反身份唯一性、声明基数或贡献粒度，请修正来源或显式分配方式", reason)
    result_rows = [record for record in result_rows if record["present"]]
    if len(result_rows) > MAX_GROUPS:
        raise invalid("关系指标超过10000个结果分组，不能返回截断计算", "RELATION_RESULT_INCOMPLETE")
    rows = []
    from app.modules.static.metric_program import number
    for record in result_rows:
        value = number(record["value"])
        row = {"date": record["g0"], "value": str(value) if value is not None else None}
        if group_by:
            row["dimensions"] = {key: record[f"g{index + 1}"] for index, key in enumerate(group_by)}
        if object_alias is not None:
            row["objectCode"] = record[f"g{len(groups) - 1}"]
        rows.append(row)
    cutoffs = [record["cutoff"] for record in result_rows if record["cutoff"] is not None]
    from app.modules.data.external_mirror import source_metadata_fields
    return {"id": metric["id"], "version": metric.get("version") or "草稿", "formula": metric["formula"],
            "rows": rows, "dataCutoff": display_time(max(cutoffs), "timestamp") if cutoffs else None,
            "scope": ("历史平台快照 · " if as_of else "当前快照 · ") + "当前用户可见关系数据" if snapshot else f"{start} 至 {end} · {'历史平台快照 · ' if as_of else ''}当前用户可见关系数据",
            "dimensions": [{key: dimension[key] for key in ("id", "label", "field", "type")}
                           for dimension in context["dimensions"]],
            "execution": {"kind": "metric-relation-v1", "dataMode": "history" if as_of else "current", "complete": True,
                          **({"inputProof": context["inputProof"]} if "inputProof" in context else {}),
                          "groupBy": group_by, "measures": [measure["id"] for measure in context["measures"]]},
            **source_metadata_fields(sources)}

"""Find references broken by a candidate definition snapshot without executing them."""

import ast
import re
from collections import defaultdict
from types import SimpleNamespace

import sqlglot
from sqlalchemy import or_, select
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.modules.action.checker import literal_enum_choices, param_valid
from app.modules.action.condition_expr import Unavailable
from app.modules.action.policy import stored
from app.modules.delivery.models import ObjectCollection
from app.modules.dynamic.metric_rules import MetricCalls
from app.modules.dynamic.rule_runtime import parse_expression
from app.modules.integration.action_edits import mapping_json
from app.modules.qa.models import (
    CertStatus, QaCert, QaEvalGate, QaEvalQuestion, QaPage, QaPageCard, QaTemplate, QaTemplateCard,
)
from app.modules.semantics.contracts import reference as condition_reference
from app.modules.semantics.models import BusinessCondition, BusinessConditionVersion
from app.modules.static.explorer import default_flags
from app.modules.static.metric_trial import parse_formula


SECTIONS = {"object": "objectTypes", "relation": "links", "metric": "metrics", "action": "actionTypes",
            "event": "eventTypes", "interface": "objectInterfaces", "dimension": "dimensions"}
ACTIVE = {None, "已发布", "published", "变更中", "changing"}
REPAIR = {
    "workshop": "在我的页面编辑操作页并替换失效配置，或恢复兼容定义。",
    "workshopTemplate": "更新模板的操作页配置，或恢复兼容定义。",
    "condition": "更新并发布业务条件的属性筛选或资源引用，或恢复兼容定义。",
    "rule": "更新规则条件、触发来源或动作参数映射，或恢复兼容定义。",
    "certifiedQuestion": "更新认证问答的语义计划并重新认证，或恢复兼容定义。",
    "evaluationQuestion": "核对评测期望、保存修订并重新运行核心题集，或恢复兼容定义。",
}


class Catalog:
    def __init__(self, snapshot, metric_aliases):
        self.snapshot = snapshot
        self.aliases = defaultdict(set)
        self.properties = defaultdict(set)
        self.columns = defaultdict(set)
        self.tables = defaultdict(set)
        for kind, section in SECTIONS.items():
            for code, row in (snapshot.get(section) or {}).items():
                if row.get("status") not in ACTIVE:
                    continue
                for alias in (code, row.get("api"), row.get("name")):
                    if alias:
                        self.aliases[kind, alias].add(code)
                if kind == "object":
                    binding = (snapshot.get("objectBindings") or {}).get(code) or {}
                    for table in (row.get("table"), binding.get("table")):
                        if table:
                            self.tables[table.rsplit(".", 1)[-1]].add(code)
                    for api, prop in ((snapshot.get("properties") or {}).get(code) or {}).items():
                        for alias in (api, prop.get("name")):
                            self.properties[code, alias].add(api)
                        if prop.get("source"):
                            self.columns[code, prop["source"]].add(api)
        for alias, code in metric_aliases.items():
            self.aliases["metric", alias].update(self.aliases["metric", code])

    def get(self, kind, identity):
        if not isinstance(identity, str) or not identity:
            return None, None
        rows = self.snapshot.get(SECTIONS[kind]) or {}
        direct = rows.get(identity)
        if direct is not None and direct.get("status") in ACTIVE:
            return identity, direct
        matches = self.aliases.get((kind, identity), ())
        if len(matches) == 1:
            code = next(iter(matches))
            return code, rows[code]
        return None, None

    def field(self, obj, identity, aliases=False):
        if not isinstance(identity, str):
            return None, None
        props = (self.snapshot.get("properties") or {}).get(obj) or {}
        if identity in props:
            return identity, props[identity]
        if aliases:
            snake = re.sub(r"(?<!^)(?=[A-Z])", "_", identity).lower()
            matches = self.properties.get((obj, identity), set()) | self.columns.get((obj, identity), set())
            if snake in props:
                matches = matches | {snake}
            if len(matches) == 1:
                key = next(iter(matches))
                return key, props[key]
        return None, None


class Impact:
    def __init__(self, before, after, metric_aliases, collections, conditions):
        self.before = Catalog(before, metric_aliases)
        self.after = Catalog(after, metric_aliases)
        self.collections = collections
        self.conditions = conditions
        self.issues = {}
        self.visited_conditions = set()

    def issue(self, resource, kind, code, path, reason):
        category, identity, name = resource
        self.issues[category, identity, path, kind, code, reason] = {
            "resourceKind": category, "resourceId": identity, "resourceName": name,
            "referenceKind": kind, "referenceCode": code, "path": path, "reason": reason,
            "remediation": REPAIR[category],
        }

    def reference(self, resource, kind, identity, path, *, terms=()):
        code, old = self.before.get(kind, identity)
        new_code, new = self.after.get(kind, identity)
        if not old:
            return new_code, new
        if code != new_code:
            self.issue(resource, kind, code, path, "引用定义已删除、下线或更换标识")
        elif any(old.get(term) != new.get(term) for term in terms):
            self.issue(resource, kind, code, path, "引用定义的执行合同已改变")
        if kind == "object" and "pk" in terms:
            self.field(resource, code, old.get("pk"), path)
        return code, old

    def field(self, resource, obj, identity, path, *, use="read", aliases=False, type_compatible=None):
        api, old = self.before.field(obj, identity, aliases)
        new_api, new = self.after.field(obj, identity, aliases)
        if old is None:
            return
        if api != new_api:
            reason = "引用属性已删除或更换标识"
        elif old.get("enumName") != new.get("enumName") or (
            old.get("type") != new.get("type") and (type_compatible is None or not type_compatible(new))
        ):
            reason = "引用属性的类型或枚举合同已改变"
        elif ((old.get("visibility") != "hidden" and new.get("visibility") == "hidden")
              or (not old.get("sensitive") and new.get("sensitive"))):
            reason = "引用属性已隐藏或启用敏感保护"
        elif use in ("filterable", "sortable", "searchable") and (
            default_flags(obj, old)[use] and not default_flags(obj, new)[use] and not new.get("pk")
        ):
            reason = {"filterable": "引用属性已禁用筛选", "sortable": "引用属性已禁用排序",
                      "searchable": "引用属性已禁用关键词检索"}[use]
        elif old.get("source") and not new.get("source"):
            reason = "引用属性已移除来源列"
        elif use == "pinned" and old.get("source") != new.get("source"):
            reason = "固定版本的属性来源映射已改变"
        else:
            return
        self.issue(resource, "property", f"{obj}.{api}", path, reason)

    def filters(self, resource, obj, filters, path):
        for field, value in filters.items():
            def compatible(prop):
                from app.modules.qa.workshop_config import check_filters

                try:
                    flags = default_flags(obj, prop)
                    check_filters({field: value}, {"properties": [{**prop, "api": field, "filterable": flags["filterable"]}]})
                    return True
                except AppError:
                    return False

            self.field(resource, obj, field, f"{path}.{field}", use="filterable", type_compatible=compatible)

    def relation(self, resource, identity, path, *, pinned=False):
        terms = ("from", "to", "fromProp", "toProp", "via", "join", "card")
        if pinned:
            terms += ("name", "desc", "nullable")
        _, rel = self.reference(resource, "relation", identity, path, terms=terms)
        if rel:
            for end in ("from", "to"):
                code, _ = self.reference(resource, "object", rel.get(end), path, terms=("pk",))
                self.field(resource, code, rel.get(end + "Prop"), path, use="pinned")
        return rel or {}

    def expression(self, resource, node, path):
        kind = node.get("kind")
        if kind == "base":
            return self.reference(resource, "object", node.get("objectType", node.get("object_type")), path,
                                  terms=("pk",))[0]
        if kind == "interface":
            self.reference(resource, "interface", node.get("interfaceId", node.get("interface_id")), path,
                           terms=("properties", "implementations", "parents"))
        elif kind in ("filter", "traverse"):
            obj = self.expression(resource, node.get("source") or {}, f"{path}.source")
            if kind == "filter":
                self.filters(resource, obj, node.get("filters") or {}, f"{path}.filters")
                return obj
            rel = self.relation(resource, node.get("relationId", node.get("relation_id")), f"{path}.relationId")
            reverse = node.get("direction") == "reverse" and rel.get("from") == rel.get("to")
            return rel.get("to") if obj == rel.get("from") and not reverse else rel.get("from")
        elif kind in ("union", "intersect", "subtract"):
            left = self.expression(resource, node.get("left") or {}, f"{path}.left")
            right = self.expression(resource, node.get("right") or {}, f"{path}.right")
            return left if left == right else None
        return None

    def collection(self, resource, identity, path):
        if isinstance(identity, dict):
            identity = identity.get("id")
        value = self.collections.get(identity)
        if not value:
            return
        obj, definition = value
        self.reference(resource, "object", obj, path, terms=("pk",))
        query = definition.get("query") or {}
        self.filters(resource, obj, query.get("filters") or {}, f"{path}.filters")
        if sort := query.get("sort"):
            self.field(resource, obj, sort.removeprefix("-"), f"{path}.sort", use="sortable")

    def action(self, resource, identity, path, *, supplied=None, target=None, map_labels=False):
        code, old = self.reference(resource, "action", identity, path, terms=("targetKind", "targetApi"))
        _, new = self.after.get("action", identity)
        if not old or not new:
            return
        target_code, _ = self.reference(resource, "object", target or old.get("targetKind") or old.get("targetApi"),
                                        path, terms=("pk",))
        caller = "规则" if map_labels else "人" if resource[0] in ("workshop", "workshopTemplate") else None
        if caller:
            old_policy, new_policy = stored(old.get("policy")), stored(new.get("policy"))
            if (old_policy.mode in ("auto", "confirm") and (old_policy.callers is None or caller in old_policy.callers)
                    and (new_policy.mode == "suggest" or new_policy.callers is not None and caller not in new_policy.callers)):
                self.issue(resource, "action", code, path, f"动作已关闭{caller}执行")
        old_params = {p["api"]: p for p in old.get("params") or [] if p.get("api")}
        new_params = {p["api"]: p for p in new.get("params") or [] if p.get("api")}
        if map_labels:
            old_labels = {p.get("name"): api for api, p in old_params.items()}
            new_labels = {p.get("name"): api for api, p in new_params.items()}
            mapped = {}
            for label, value in supplied.items():
                if label in new_labels:
                    mapped[new_labels[label]] = value
                elif label in old_labels:
                    api = old_labels[label]
                    self.issue(resource, "actionParam", f"{code}.{api}", f"{path}.params.{api}", "规则映射的动作参数名已删除或更改")
            supplied = mapped
        for key in sorted(old_params.keys() | new_params.keys()):
            previous, candidate = old_params.get(key), new_params.get(key)
            value = supplied.get(key) if supplied is not None else _MAPPED_VALUE
            relevant = supplied is None or key in supplied
            reason = None
            if previous and not candidate and relevant:
                reason = "引用的动作参数已删除"
            elif previous and candidate and relevant:
                if previous.get("type") != candidate.get("type"):
                    try:
                        compatible = value is not _MAPPED_VALUE and param_valid(candidate["type"], value)
                    except Unavailable:
                        compatible = False
                    if not compatible or candidate["type"].startswith("对象引用"):
                        reason = "引用的动作参数类型已改变"
                elif candidate.get("type") in ("枚举", "枚举列表"):
                    before = literal_enum_choices(previous.get("rule"))
                    choices = literal_enum_choices(candidate.get("rule"))
                    if choices is not None and before != choices:
                        used = value if isinstance(value, list) else [value] if value is not None and value is not _MAPPED_VALUE else before
                        if used is None or any(item not in choices for item in used):
                            reason = "动作参数枚举收窄，原输入不再受支持"
            if candidate and candidate.get("required") and not (previous or {}).get("required") and supplied is not None and (
                key not in supplied or supplied[key] is None or supplied[key] == ""
            ):
                reason = "动作新增必填参数"
            if reason:
                self.issue(resource, "actionParam", f"{code}.{key}", f"{path}.params.{key}", reason)
            if candidate and isinstance(candidate.get("type"), str) and " · " in candidate["type"]:
                self.reference(resource, "object", candidate["type"].split(" · ", 1)[1], f"{path}.params.{key}", terms=("pk",))
        for index, edit in enumerate((new.get("writeback") or {}).get("edits") or []):
            location = f"{path}.writeback.edits[{index}]"
            try:
                mapping = mapping_json(edit.get("field"))
            except AppError:
                # Natural-language effects of external adapters have no local property mapping.
                continue
            if edit.get("op") in ("关联", "解绑"):
                self.relation(resource, edit.get("obj"), location)
            else:
                obj, _ = self.reference(resource, "object", edit.get("obj"), location, terms=("pk",))
                if edit.get("op") in ("修改", "新建"):
                    assignments = mapping.get("values", mapping)
                    for field in assignments if isinstance(assignments, dict) else ():
                        self.field(resource, obj or target_code, field, f"{location}.{field}")

    def workshop(self, resource, definition):
        obj, _ = self.reference(resource, "object", definition.get("objectType", definition.get("object_type")),
                                "workshop.objectType", terms=("pk",))
        self.filters(resource, obj, definition.get("filters") or {}, "workshop.filters")
        self.collection(resource, definition.get("collectionId", definition.get("collection_id")), "workshop.collectionId")
        self.expression(resource, definition.get("expression") or {}, "workshop.expression")
        for index, identity in enumerate(definition.get("relationIds", definition.get("relation_ids")) or []):
            self.relation(resource, identity, f"workshop.relationIds[{index}]")
        for index, identity in enumerate(definition.get("actionIds", definition.get("action_ids")) or []):
            self.action(resource, identity, f"workshop.actionIds[{index}]")

    def rule(self, resource, definition):
        obj, old = self.reference(resource, "object", definition.get("objKind"), "objKind", terms=("pk",))
        trigger = definition.get("trigger") or {}
        self.reference(resource, "event", trigger.get("eventId"), "trigger.eventId", terms=("objKind",))
        self.collection(resource, trigger.get("collection"), "trigger.collection")
        stage = definition.get("autoStage") or {}
        stage_action = stage.get("actionTypeId") if stage.get("enabled") else None
        if definition.get("actionTypeId") and definition["actionTypeId"] != stage_action:
            self.action(resource, definition["actionTypeId"], "actionTypeId", target=obj)
        if stage_action:
            from app.modules.dynamic.rule_mapping import mapping_value

            supplied = {}
            for item in stage.get("mapping") or []:
                if isinstance(item, dict) and item.get("param") and item.get("from"):
                    try:
                        supplied[item["param"]] = mapping_value(item, {})
                    except AppError:
                        # A typed runtime source counts as supplied, even though its value is not known here.
                        supplied[item["param"]] = _MAPPED_VALUE
            self.action(resource, stage_action, "autoStage.actionTypeId", target=obj, supplied=supplied, map_labels=True)
        for index, condition in enumerate(definition.get("conds") or []):
            path = f"conds[{index}]"
            self.metric(resource, condition.get("metric"), path, condition.get("metricVer"))
            self.field(resource, obj, condition.get("field"), path, aliases=True)
            self.rule_expression(resource, obj, old or {}, condition.get("expression"), f"{path}.expression")
        self.rule_expression(resource, obj, old or {}, definition.get("expr"), "expr")

    def rule_expression(self, resource, obj, definition, expression, path):
        if not expression:
            return
        try:
            direct = condition_reference(expression)
            if direct:
                self.condition_ref(resource, *direct, path=path, trail=())
                return
            tree = parse_expression(expression)
            reference = SimpleNamespace(code=obj, api_name=definition.get("api"), display_name=definition.get("name"))
            tree = MetricCalls(reference).visit(tree)
        except AppError:
            # The normal rule validator owns syntax and evaluates the candidate as a whole.
            return
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                source, _ = self.before.get("object", node.value.id)
                if source == obj:
                    self.reference(resource, "object", node.value.id, path)
                    self.field(resource, obj, node.attr, path, aliases=True)
            if isinstance(node, ast.Dict):
                try:
                    ref = condition_reference(ast.unparse(node))
                except AppError:
                    continue
                if ref:
                    self.condition_ref(resource, *ref, path=path, trail=())
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            args = [arg.value if isinstance(arg, ast.Constant) else None for arg in node.args]
            if node.func.id == "related" and len(args) == 2:
                rel = self.relation(resource, args[0], path)
                self.field(resource, rel.get("to"), args[1], path)
            if node.func.id == "metric_value" and len(args) == 4:
                self.metric(resource, args[0], path, args[1])

    def condition_ref(self, resource, identity, version, *, path, trail):
        key = identity, version
        seen = resource[:2], key
        if key in trail or len(trail) >= 8 or seen in self.visited_conditions:
            return
        self.visited_conditions.add(seen)
        definition = self.conditions.get(key)
        if definition:
            self.condition(resource, definition, path, trail=(*trail, key))

    def condition(self, resource, definition, path="", *, trail=()):
        prefix = f"{path}." if path else ""
        obj, _ = self.reference(resource, "object", definition.get("objectType"), f"{prefix}objectType", terms=("pk",))

        def compare(owner, node, location):
            field = node.get("field")

            def compatible(prop):
                from app.modules.semantics.service import validate_properties

                try:
                    validate_properties(node, {field: prop})
                    return True
                except AppError:
                    return False

            self.field(resource, owner, field, location, type_compatible=compatible)

        def check(node, location):
            kind = node.get("kind")
            if kind == "field":
                compare(obj, node, f"{location}.field")
            elif kind == "condition":
                self.condition_ref(resource, node.get("condition"), node.get("version"), path=location, trail=trail)
            elif kind == "metric":
                self.metric(resource, node.get("metric"), location, node.get("metricVersion"), node.get("query"))
            elif kind == "relation":
                rel = self.relation(resource, node.get("relation"), location, pinned=bool(node.get("resourceVersion")))
                target = rel.get("to") if obj == rel.get("from") else rel.get("from")
                self.field(resource, target, node.get("aggField"), f"{location}.aggField")
                for field, predicate in (node.get("match") or {}).items():
                    compare(target, {"kind": "field", "field": field, **predicate}, f"{location}.match.{field}")
            for index, child in enumerate(node.get("children") or []):
                check(child, f"{location}.children[{index}]")

        check(definition.get("expression") or {}, f"{prefix}expression")

    def formula(self, resource, expression, path, *, owner=None, aliases=None):
        if not expression:
            return
        try:
            tree = parse_formula(expression, normalize_separators=True)
        except AppError:
            return
        for column in tree.find_all(exp.Column):
            if isinstance(column.parent, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)) and column is column.parent.expression:
                continue
            obj = owner
            if column.table:
                obj = (aliases or {}).get(column.table)
                if not obj:
                    obj, _ = self.reference(resource, "object", column.table, path)
            elif isinstance(column.parent, exp.Count) and not aliases:
                self.reference(resource, "object", column.name, path, terms=("pk",))
                continue
            if obj:
                self.field(resource, obj, column.name, path, aliases=True)
        return tree

    def metric_contract(self, resource, contract, path):
        for obj in contract.get("objects") or []:
            code, _ = self.reference(resource, "object", obj.get("id"), path, terms=("pk", "source", "table"))
            for field in obj.get("fields") or []:
                self.field(resource, code, field.get("api"), path, use="pinned")
        for link in contract.get("relations") or []:
            self.relation(resource, link.get("id"), path)
        for child in contract.get("dependencies") or []:
            self.reference(resource, "metric", child.get("id"), path)
            self.metric_contract(resource, child.get("executionContract") or {}, path)

    def metric(self, resource, identity, path, version=None, query=None, *, trail=()):
        code, old = self.reference(resource, "metric", identity, path)
        if not old or code in trail or len(trail) >= 8:
            return
        _, new = self.after.get("metric", identity)
        pinned = bool(version)
        profile = old if pinned else new or old
        version = "v" + str(version).removeprefix("v") if pinned else profile.get("version")
        revision = next((r for r in profile.get("versionRows") or [] if r.get("ver") == version), None)
        if revision and revision.get("executionContract"):
            self.metric_contract(resource, revision["executionContract"], path)
        if new:
            if pinned and version == old.get("version") and not (revision or {}).get("executionContract") and version != new.get("version") and not any(
                r.get("ver") == version and r.get("executionContract") for r in new.get("versionRows") or []
            ):
                self.issue(resource, "metric", code, path, "引用的指标版本已无法执行")
        saved = {**profile, **((revision or {}).get("definition") or {})}
        execution = saved.get("execDef") or {}
        relation_plan = execution.get("relationPlan") or {}
        if relation_plan:
            root = relation_plan.get("root") or {}
            owner, _ = self.reference(resource, "object", root.get("objectType"), path, terms=("pk",))
            aliases = {root.get("alias"): owner}
            for join in relation_plan.get("joins") or []:
                rel = self.relation(resource, join.get("relation"), path)
                aliases[join.get("alias")] = rel.get("from") if join.get("direction") == "reverse" else rel.get("to")
        else:
            aliases = {}
            metadata = {r.get("k"): r.get("v") for r in saved.get("def") or [] if isinstance(r, dict)}
            owner, _ = self.reference(resource, "object", metadata.get("基础对象"), path, terms=("pk",))
        formula = self.formula(resource, saved.get("formula"), path, owner=owner)
        if formula is not None:
            from app.modules.static.metric_program import is_program, references

            try:
                deps = references(formula) if is_program(formula) else ()
                for ref, ver in deps:
                    self.metric(resource, ref, path, ver, trail=(*trail, code))
            except AppError:
                pass
            if owner is None:
                owners = {self.before.get("object", column.table or column.name)[0] for column in formula.find_all(exp.Column)} - {None}
                if len(owners) == 1:
                    owner = next(iter(owners))
        self.formula(resource, execution.get("defaultFilter"), path, owner=owner, aliases=aliases)
        self.formula(resource, execution.get("timeField"), path, owner=owner, aliases=aliases)
        for item in relation_plan.get("measures") or []:
            for key in ("expression", "filter"):
                self.formula(resource, item.get(key), path, aliases=aliases)
        for item in relation_plan.get("dimensions") or []:
            self.formula(resource, item.get("field"), path, aliases=aliases)
        if query:
            dims = query.get("dims", query.get("groupBy")) or []
            predicates = query.get("filters") or []
            for dim in (*dims, *(predicates if isinstance(predicates, dict) else ())):
                _, dimension = self.reference(resource, "dimension", dim, f"{path}.dims", terms=("object", "attr", "column"))
                if dimension:
                    self.field(resource, dimension.get("object"), dimension.get("attr"), f"{path}.dims", aliases=True)
                if not pinned and new:
                    def selected(row):
                        plan = (row.get("execDef") or {}).get("relationPlan") or {}
                        return set(row.get("dimNames") or []) | {item["id"] for item in plan.get("dimensions") or []}

                    if dim in selected(old) and dim not in selected(new):
                        self.issue(resource, "metric", code, f"{path}.dims", "引用指标已移除此分组维度")
            for field in predicates:
                if isinstance(field, dict):
                    field = field.get("field")
                self.formula(resource, field, f"{path}.filters", owner=owner, aliases=aliases)
            self.formula(resource, query.get("filter"), f"{path}.filter", owner=owner, aliases=aliases)
            self.formula(resource, (query.get("timeRange") or {}).get("field"), f"{path}.timeRange.field", owner=owner, aliases=aliases)

    def sql(self, resource, sql, path):
        if not sql:
            return
        try:
            tree = sqlglot.parse_one(sql, read="postgres")
            scopes = traverse_scope(tree)
        except (sqlglot.errors.SqlglotError, RecursionError):
            return
        for scope in scopes:
            sources = {}
            for alias, (_, source) in scope.selected_sources.items():
                if not isinstance(source, exp.Table):
                    continue
                matches = self.before.tables.get(source.name, ())
                if len(matches) != 1:
                    continue
                obj = sources[alias] = next(iter(matches))
                self.reference(resource, "object", obj, path, terms=("pk", "source", "table"))
            for column in scope.columns:
                if column.table:
                    obj = sources.get(column.table)
                else:
                    matches = [obj for obj in sources.values() if self.before.columns.get((obj, column.name))]
                    obj = matches[0] if len(matches) == 1 else None
                self.field(resource, obj, column.name, path, use="pinned", aliases=True)

    def question(self, resource, plan, path="plan", *, metric=None, version=None):
        if not isinstance(plan, dict):
            return
        if action := plan.get("action"):
            target = plan.get("target") or {}
            self.action(resource, action, f"{path}.action", supplied=plan.get("params") or {}, target=target.get("objKind"))
        self.metric(resource, metric or plan.get("metric"), f"{path}.metric", version, plan)
        if plan.get("metricApi"):
            self.reference(resource, "metric", plan["metricApi"], f"{path}.metricApi")
        self.sql(resource, plan.get("expectedSql"), f"{path}.expectedSql")
        for index, turn in enumerate(plan.get("scenario") or []):
            if isinstance(turn, dict):
                self.question(resource, turn.get("expectedPlan"), f"{path}.scenario[{index}].expectedPlan")

    def card(self, resource, key, plan, metric, version):
        path = f"cards.{key}"
        saved = plan.get("execution") or {}
        if saved.get("kind") == "metric-query-v1":
            query = saved.get("query") or {}
            self.metric(resource, saved.get("metricId"), path, query.get("metricVersion"), query)
        elif saved.get("kind") == "guarded-sql-v1":
            self.sql(resource, saved.get("sql"), f"{path}.execution.sql")
        else:
            self.question(resource, plan, path, metric=metric, version=version)


_MAPPED_VALUE = object()


async def scan_release_impact(session, before, after):
    """Return workspace-local breaks; saved page labels and question text are private metadata."""
    from app.modules.qa.catalog import legacy_metric_codes

    if before is None or all(before.get(key) == after.get(key) for key in (*SECTIONS.values(), "properties", "rules", "objectBindings")):
        return []
    oid = require_ontology_id(session)
    collections = {code: (obj, definition) for code, obj, definition in await session.execute(
        select(ObjectCollection.code, ObjectCollection.object_type, ObjectCollection.definition)
        .where(ObjectCollection.ontology_id == oid)
    )}
    condition_rows = (await session.execute(
        select(BusinessCondition.code, BusinessCondition.name, BusinessCondition.published_version,
               BusinessConditionVersion.version, BusinessConditionVersion.definition)
        .join(BusinessConditionVersion, BusinessConditionVersion.condition_id == BusinessCondition.id)
        .where(BusinessCondition.ontology_id == oid, BusinessConditionVersion.ontology_id == oid,
               BusinessCondition.enabled.is_(True), BusinessCondition.retired.is_(False))
    )).all()
    conditions = {(code, revision): value for code, _, _, revision, value in condition_rows}
    impact = Impact(before, after, legacy_metric_codes(oid), collections, conditions)

    for model, card, owner_key, category in (
        (QaPage, QaPageCard, QaPageCard.page_id, "workshop"),
        (QaTemplate, QaTemplateCard, QaTemplateCard.template_id, "workshopTemplate"),
    ):
        configured = or_(model.workshop["objectType"].as_string().is_not(None),
                         model.workshop["object_type"].as_string().is_not(None))
        for code, definition in await session.execute(select(model.code, model.workshop).where(
            model.ontology_id == oid, configured,
        )):
            if definition:
                impact.workshop((category, code, code), definition)
        for code, card_key, plan, metric, version in await session.execute(
            select(model.code, card.card_key, card.sem_plan, card.metric_code, card.metric_version)
            .join(card, owner_key == model.id)
            .where(model.ontology_id == oid, card.ontology_id == oid, configured)
        ):
            impact.card((category, code, code), card_key, plan or {}, metric, version)
    for code, name, current, revision, definition in condition_rows:
        if revision == current:
            impact.condition(("condition", code, name), definition, trail=((code, revision),))
    for code, definition in (after.get("rules") or {}).items():
        if definition.get("status") in ACTIVE and definition.get("version"):
            impact.rule(("rule", code, definition.get("name") or code), definition)
    for code, plan, metric, version in await session.execute(
        select(QaCert.code, QaCert.sem_plan, QaCert.metric_code, QaCert.metric_version)
        .where(QaCert.ontology_id == oid, QaCert.status == CertStatus.certified)
    ):
        impact.question(("certifiedQuestion", code, code), plan, metric=metric, version=version)
    gate = await session.scalar(select(QaEvalGate.config).where(QaEvalGate.ontology_id == oid, QaEvalGate.enabled.is_(True)))
    if gate and gate.get("questionIds"):
        for code, plan, sql in await session.execute(
            select(QaEvalQuestion.code, QaEvalQuestion.expect, QaEvalQuestion.gold_sql)
            .where(QaEvalQuestion.ontology_id == oid, QaEvalQuestion.code.in_(gate["questionIds"]))
        ):
            resource = ("evaluationQuestion", code, code)
            impact.question(resource, plan)
            impact.sql(resource, sql, "goldSql")
    return [impact.issues[key] for key in sorted(impact.issues)]

"""Workshop layouts refer to published ontology resources in the current workspace."""
from sqlalchemy import select
from pydantic import ValidationError

from app.common.auth import check_func
from app.core.errors import AppError
from app.modules.action.checker import DatabaseSubmissionChecker, LIFECYCLE_PARAMETER
from app.modules.action.condition_expr import Unavailable
from app.modules.delivery.models import ObjectCollection
from app.modules.governance.catalog import filter_catalog
from app.modules.ontology_algebra.ast import BaseObjectSet, FilterObjectSet, SetOpObjectSet, TraverseObjectSet
from app.modules.qa.interface_query import InterfaceFilter, validate_filters
from app.modules.qa.object_source import primary_property
from app.modules.qa.ontology_subgraph import _load_authorized_relations
from app.modules.qa.schemas import WorkshopConfig
from app.modules.static import capabilities


def invalid(message):
    return AppError(message, code="WORKSHOP_CONFIG_INVALID", status_code=422)


async def workshop_catalog(session, user, request=None, *, launch=True):
    check_func(user, "qa-pages", "view")
    return await load_catalog(session, user, request, launch=launch)


async def load_catalog(session, user, request=None, *, launch=True, target_type=None):
    access, objects_meta, models = {}, [], {}
    if any(user.func.get(page) in ("view", "manage") for page in ("object-search", "object-types")):
        objects_meta, models = await capabilities._objects(session, user, access, True)
    action_meta = []
    if user.func.get("action-types") in ("view", "manage"):
        action_meta = await capabilities._actions(session, user, models, access, None)
    cap = await filter_catalog(session, user, {"objects": objects_meta, "actions": action_meta})
    objects = {obj["id"]: obj for obj in cap["objects"]}
    for code, obj in objects.items():
        model = models[code]
        primary = primary_property(model)
        if primary:
            obj["primaryKey"] = primary.api_name
        if request is not None:
            enum_names = {prop.api_name: prop.enum_name for prop in model.properties if prop.enum_name}
            for prop in obj["properties"]:
                name = enum_names.get(prop["api"])
                if name and prop.get("filterable") and prop.get("governanceMask", "none") == "none":
                    prop["enumName"] = name
    relations = await _load_authorized_relations(session, user, objects) if target_type is None else []
    actions = []
    action_catalog = None
    for act in cap.get("actions", []):
        policy = act.get("policy") or {}
        if not act.get("version") or policy.get("mode") not in ("confirm", "auto"):
            continue
        target = act.get("object")
        if target not in objects:
            matches = [o["id"] for o in objects.values() if act.get("objectApi") and act["objectApi"] == o.get("api")]
            if len(matches) != 1:
                continue
            target = matches[0]
        if target_type is not None and (target != target_type or act.get("defaultObjectId")):
            continue
        allowed = (user.ontology_role in ("owner", "editor") and user.func.get("action-center") == "manage"
                   and (policy.get("callers") is None or "人" in policy["callers"]))
        params = act["params"]
        if launch and allowed:
            from app.modules.dynamic.action_options import launch_definition
            from app.modules.dynamic.catalog import get_catalog
            if action_catalog is None:
                action_catalog = await get_catalog(session, user)
            try:
                definition, _, _ = await launch_definition(session, user, action_catalog, act["id"])
            except AppError:
                allowed = False
            else:
                params = await workshop_action_params(session, user, definition, params)
        actions.append({**{key: act[key] for key in ("id", "api", "name", "version", "policy")},
                        "params": params, "object": target, "objectApi": act.get("objectApi"), "canExecute": allowed})
    collections = []
    if objects and target_type is None:
        rows = await session.execute(select(ObjectCollection.code, ObjectCollection.name,
            ObjectCollection.object_type, ObjectCollection.lock_version).where(
            ObjectCollection.ontology_id == user.ontology_id, ObjectCollection.object_type.in_(objects)
        ).order_by(ObjectCollection.name, ObjectCollection.code))
        collections = [{"id": code, "name": name, "objectType": obj, "version": version}
                       for code, name, obj, version in rows]
    return {"objects": list(objects.values()), "relations": relations, "actions": actions, "collections": collections}


async def workshop_action_params(session, user, definition, params):
    checker = DatabaseSubmissionChecker(session, user)
    rules = {p["api"]: p.get("rule") for p in definition["params"] if p.get("_ast") is None}
    options = {}
    for param in params:
        rule = rules.get(param["api"])
        if param["type"] != "枚举" or "enum" in param or not isinstance(rule, str):
            continue
        match = LIFECYCLE_PARAMETER.fullmatch(rule)
        if match:
            try:
                _, transitions = await checker.lifecycle_parameter_spec(definition, int(match[1]))
            except Unavailable:
                continue
            options[param["api"]] = sorted({target for _, target in transitions})
    return [{**param, "enum": options[param["api"]]} if param["api"] in options else param for param in params]


def check_filters(filters, obj):
    from app.modules.qa.goal_reads import object_filter_type, split_filters

    fields = {p["api"]: p for p in obj["properties"]
              if (p.get("filterable") or p.get("pk")) and p.get("governanceMask", "none") == "none"}
    if filters.keys() - fields.keys():
        raise invalid("预设筛选引用了当前不可筛选的字段")
    if any(isinstance(value, dict) and "op" in value and value.keys() - {"op", "value"}
           for value in filters.values()):
        raise invalid("比较条件仅接受操作符和比较值")
    try:
        ordinary, advanced = split_filters(filters)
        for key, value in ordinary.items():
            if isinstance(value, list):
                if value:
                    advanced.append(InterfaceFilter(property_id=key, op="in", value=value))
            elif isinstance(value, dict) and value and not value.keys() - {"min", "max"}:
                for side, op in (("min", "gte"), ("max", "lte")):
                    if value.get(side) is not None:
                        advanced.append(InterfaceFilter(property_id=key, op=op, value=value[side]))
            else:
                raise invalid("预设筛选条件格式无效")
        validate_filters(advanced, fields, object_filter_type)
    except ValidationError as exc:
        raise invalid("预设筛选条件格式无效") from exc


def expression_type(expression, catalog, *, visited=None, check_predicates=True):
    objects = {obj["id"]: obj for obj in catalog["objects"]}
    relations = {rel["id"]: rel for rel in catalog["relations"]}

    def resolve(node):
        if isinstance(node, BaseObjectSet) and node.object_type in objects:
            if visited is not None:
                visited.add(node.object_type)
            return node.object_type
        if isinstance(node, FilterObjectSet):
            target = resolve(node.source)
            if check_predicates:
                check_filters(node.filters, objects[target])
            return target
        if isinstance(node, TraverseObjectSet):
            src = resolve(node.source)
            rel = relations.get(node.relation_id)
            if rel and src in (rel["from"], rel["to"]):
                if visited is not None:
                    visited.update(x for x in (rel["from"], rel["to"], rel.get("via")) if x)
                return rel["to"] if src == rel["from"] else rel["from"]
        if isinstance(node, SetOpObjectSet):
            left, right = resolve(node.left), resolve(node.right)
            if left == right:
                return left
        raise invalid("操作页对象集必须指向当前可见的同一对象类型")

    return resolve(expression)


def validate_config(config: WorkshopConfig, catalog):
    obj = next((item for item in catalog["objects"] if item["id"] == config.object_type), None)
    if obj is None:
        raise invalid("主对象未发布或当前不可见")
    check_filters(config.filters, obj)
    if config.expression is not None and expression_type(config.expression, catalog) != obj["id"]:
        raise invalid("对象集表达式与主对象不匹配")
    if config.collection_id and not any(c["id"] == config.collection_id and c["objectType"] == obj["id"]
                                         for c in catalog["collections"]):
        raise invalid("对象集合不存在或不属于主对象")
    if set(config.relation_ids) - {r["id"] for r in catalog["relations"] if obj["id"] in (r["from"], r["to"])}:
        raise invalid("请选择当前主对象关联的已发布关系")
    if set(config.action_ids) - {a["id"] for a in catalog["actions"] if obj["id"] == a["object"]}:
        raise invalid("请选择当前主对象可挂载的已发布动作")


def project_filters(filters, obj, hide_ids):
    fields = {p["api"] for p in obj["properties"] if p.get("governanceMask", "none") == "none"
              and not (hide_ids and (p.get("pk") or p["api"] == obj.get("primaryKey")))}
    return {key: value for key, value in filters.items() if key in fields}


def project_expression(expression, catalog, objects, hide_ids):
    if isinstance(expression, FilterObjectSet):
        source_type = expression_type(expression.source, catalog, check_predicates=False)
        return expression.model_copy(update={
            "source": project_expression(expression.source, catalog, objects, hide_ids),
            "object_ids": [] if hide_ids else expression.object_ids,
            "filters": project_filters(expression.filters, objects[source_type], hide_ids),
        })
    if isinstance(expression, TraverseObjectSet):
        return expression.model_copy(update={"source": project_expression(expression.source, catalog, objects, hide_ids)})
    if isinstance(expression, SetOpObjectSet):
        return expression.model_copy(update={
            "left": project_expression(expression.left, catalog, objects, hide_ids),
            "right": project_expression(expression.right, catalog, objects, hide_ids),
        })
    return expression


async def visible_config(session, user, stored, *, owner=False, catalog=None):
    """Never turn shared layout metadata into a read of another user's selection."""
    if not stored:
        return None, False
    config = WorkshopConfig.model_validate(stored)
    try:
        if catalog is None:
            catalog = await workshop_catalog(session, user, launch=False)
        objects = {item["id"]: item for item in catalog["objects"]}
        obj = objects.get(config.object_type)
        if not obj:
            return None, True
    except AppError as exc:
        if exc.status_code in (403, 404, 422):
            return None, True
        raise
    available_relations = {r["id"] for r in catalog["relations"] if config.object_type in (r["from"], r["to"])}
    available_actions = {a["id"] for a in catalog["actions"] if a["object"] == config.object_type}
    visited = {config.object_type}
    expression = config.expression
    if expression is not None:
        try:
            if expression_type(expression, catalog, visited=visited, check_predicates=False) != config.object_type:
                expression = None
        except AppError:
            expression = None
    hide_ids = not owner and any(objects.get(code, {}).get("rowAccess") != "all" for code in visited)
    projected = config.model_copy(update={
        "expression": project_expression(expression, catalog, objects, hide_ids) if expression is not None else None,
        "filters": project_filters(config.filters, obj, hide_ids),
        "object_ids": [] if hide_ids else config.object_ids,
        "relation_ids": [rid for rid in config.relation_ids if rid in available_relations],
        "action_ids": [aid for aid in config.action_ids if aid in available_actions],
    })
    return projected, projected != config

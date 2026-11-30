"""Portable published conditions and Saga definitions. Execution records stay in their workspace."""

import ast
import json
import re
from copy import deepcopy
from typing import Literal

from pydantic import ConfigDict, Field, StrictBool
from sqlalchemy import literal, select

from app.common.auth import check_func, owns_current_workspace
from app.core.errors import AppError, Conflict, NotFound
from app.core.schema import ApiModel
from app.modules.automation import service as flows
from app.modules.automation.models import Automation
from app.modules.automation.plan import Plan
from app.modules.semantics import service as conditions
from app.modules.semantics.models import BusinessCondition, BusinessConditionVersion
from app.modules.semantics.schemas import Definition


KINDS = ("condition", "automation")
PAGES = dict.fromkeys(KINDS, "rules")


class ObjectParameter(ApiModel):
    model_config = ConfigDict(extra="forbid")
    step_id: str = Field(min_length=1, max_length=40)
    parameter: str = Field(min_length=1, max_length=64)
    object_type: str = Field(min_length=1, max_length=64)
    compensation: StrictBool = False
    multiple: StrictBool = False


class ConditionValue(ApiModel):
    model_config = ConfigDict(extra="forbid")
    node: int = Field(ge=0, le=49, strict=True)
    site: Literal["field", "match", "filter"]
    field: str = Field(min_length=1, max_length=64)
    object_type: str | None = Field(None, min_length=1, max_length=64)


class FlowAsset(ApiModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    api: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,47}$")
    enabled: StrictBool = True
    definition: Plan
    object_parameters: list[ObjectParameter] = Field(default_factory=list, max_length=2560)


def _fields(raw, normalized):
    """The normal authoring schemas ignore some extra nested fields. Packages cannot carry them."""
    if isinstance(raw, dict) and isinstance(normalized, dict):
        if raw.keys() - normalized.keys():
            raise ValueError("定义包含未声明的字段")
        for key in raw:
            _fields(raw[key], normalized[key])
    elif isinstance(raw, list) and isinstance(normalized, list):
        for child, saved in zip(raw, normalized, strict=True):
            _fields(child, saved)


def clean(target, draft):
    if target == "automation":
        body = FlowAsset.model_validate(draft)
        _fields(draft, body.model_dump(mode="json", by_alias=True))
        value = body.model_dump(mode="json", by_alias=True, exclude_defaults=True)
        steps = {step["id"]: step for step in value["definition"]["steps"]}
        seen = set()
        for spec in body.object_parameters:
            key = (spec.step_id, spec.compensation, spec.parameter)
            step = steps.get(spec.step_id)
            call = (step.get("compensation") if spec.compensation else step) if step else None
            binding = (call or {}).get("params", {}).get(spec.parameter) or {}
            literal = binding.get("value")
            if (key in seen or not call or not spec.compensation and step["kind"] != "action"
                    or binding.get("source", "literal") != "literal"
                    or not (isinstance(literal, list) and all(isinstance(v, str) for v in literal)
                            if spec.multiple else isinstance(literal, str))):
                raise ValueError("流程对象参数与步骤的固定取值不匹配")
            seen.add(key)
        return {**value, "enabled": body.enabled}
    if target != "condition" or not isinstance(draft, dict) or "expectedVersion" in draft:
        raise ValueError("业务条件定义格式错误")
    enabled = draft.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("启用状态须为布尔值")
    data = {k: v for k, v in draft.items() if k not in {"enabled", "localValues"}}
    body = Definition.model_validate(data)
    _fields(data, body.model_dump(mode="json", by_alias=True, exclude={"expected_version"}))
    value = body.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    specs = draft.get("localValues", [])
    if not isinstance(specs, list) or len(specs) > 1000:
        raise ValueError("条件输入绑定过多或格式无效")
    if specs:
        value["localValues"] = [ConditionValue.model_validate(spec).model_dump(by_alias=True, exclude_none=True) for spec in specs]
        list(_comparisons(value))
    return {**value, "description": body.description, "freshnessSeconds": body.freshness_seconds,
            "enabled": enabled}


async def inventory(session, user):
    if user.func.get("rules") not in {"view", "manage"}:
        return []
    result = []
    restricted = not owns_current_workspace(session, user)
    for kind, model in (("condition", BusinessCondition), ("automation", Automation)):
        if kind == "condition":
            # Labels belong to the selected published revision, even if an editor renamed the draft.
            statement = select(model.code, BusinessConditionVersion.definition["name"].as_string(),
                               BusinessConditionVersion.definition if restricted else literal(None)).join(
                BusinessConditionVersion,
                (BusinessConditionVersion.condition_id == model.id)
                & (BusinessConditionVersion.version == model.published_version),
            ).where(model.ontology_id == user.ontology_id, model.retired.is_(False))
        else:
            statement = select(model.code, model.name, model.definition if restricted else literal(None)).where(
                model.ontology_id == user.ontology_id)
        rows = (await session.execute(statement.order_by(model.code).limit(1001))).all()
        if len(rows) > 1000:
            raise AppError("单模块超过1000项，请先缩小交付范围", code="DELIVERY_CATALOG_LIMIT", status_code=422)
        for code, name, definition in rows:
            if restricted:
                try:
                    if kind == "condition":
                        await conditions.compile_definition(session, user, definition, root=code, inactive_refs=True)
                    else:
                        await flows.authorize_read(session, user, definition)
                except AppError as error:
                    if error.status_code in {403, 404, 409, 422}:
                        continue
                    raise
            result.append({"target": kind, "key": f"{kind}/{code}", "id": code, "api": code, "name": name})
    return result


async def _object_parameters(session, user, plan):
    """Find object IDs by the published action parameter schema, never by matching literal text."""
    from app.modules.action.models import ActionParam, ActionType

    calls = [(step["id"], comp, call) for step in plan["steps"]
             for comp, call in ((False, step if step["kind"] == "action" else None), (True, step.get("compensation")))
             if call and call.get("params")]
    if not calls:
        return []
    codes = {call["target"] for _, _, call in calls}
    rows = await session.execute(select(ActionType.code, ActionParam.api, ActionParam.type)
        .join(ActionParam, ActionParam.action_type_id == ActionType.id)
        .where(ActionType.ontology_id == user.ontology_id, ActionType.code.in_(codes)))
    types = {(action, param): typ for action, param, typ in rows}
    result = []
    for step_id, comp, call in calls:
        for param, binding in sorted(call["params"].items()):
            if binding.get("source", "literal") != "literal" or binding.get("value") in (None, ""):
                continue
            shape, _, object_type = types.get((call["target"], param), "").partition(" · ")
            if object_type and shape in {"对象引用", "对象引用列表"}:
                result.append(ObjectParameter(step_id=step_id, compensation=comp, parameter=param,
                    object_type=object_type, multiple=shape == "对象引用列表").model_dump(by_alias=True, exclude_defaults=True))
    if result:
        from sqlalchemy import or_
        from app.modules.static.models import ObjectStatus, ObjectType

        labels = {spec["objectType"] for spec in result}
        objects = await session.execute(select(ObjectType.code, ObjectType.api_name, ObjectType.display_name).where(
            ObjectType.ontology_id == user.ontology_id, ObjectType.status == ObjectStatus.published,
            or_(ObjectType.code.in_(labels), ObjectType.api_name.in_(labels), ObjectType.display_name.in_(labels))))
        aliases = {}
        for code, api, name in objects:
            for alias in {code, api, name}:
                aliases.setdefault(alias, set()).add(code)
        for spec in result:
            candidates = aliases.get(spec["objectType"], set())
            if len(candidates) == 1:
                spec["objectType"] = next(iter(candidates))
    return result


async def read(session, user, target, code):
    check_func(user, PAGES[target], "manage")
    if target == "condition":
        row = await conditions.row_for(session, code)
        if row.retired or not row.published_version:
            raise NotFound("业务条件没有可交付的已发布版本")
        saved = await conditions.snapshot(session, user, code, row.published_version, inactive=True)
        await conditions.compile_definition(session, user, saved, root=code, inactive_refs=True)
        draft = clean(target, {**saved, "enabled": row.enabled, "localValues": await _condition_values(session, user, saved)})
        edit = {"lockVersion": row.lock_version, "pendingDraft": saved != row.draft}
        revision = row.published_version
    else:
        row = await flows.definition(session, code)
        await flows.authorize_read(session, user, row.definition)
        draft = clean(target, {"name": row.name, "api": row.code, "enabled": row.enabled, "definition": row.definition,
                              "objectParameters": await _object_parameters(session, user, row.definition)})
        edit, revision = {"lockVersion": row.lock_version}, row.version
    return {"target": target, "id": code, "definitionVersion": f"v{revision}", "draft": draft, "edit": edit}


async def lock(session, user, target, code):
    if target == "automation":
        from app.db.dialects import get_adapter

        await get_adapter(session).xact_lock(session, f"automation.definition.{code}")
    model = Automation if target == "automation" else BusinessCondition
    await session.scalar(select(model).where(model.ontology_id == user.ontology_id, model.code == code)
                         .with_for_update().execution_options(populate_existing=True))


def condition_literal(node, identity, version):
    """Update a v2 condition reference inside a rule or action expression's Python AST."""
    if not any(isinstance(k, ast.Constant) and k.value == "condition" for k in node.keys):
        return
    from app.modules.semantics.contracts import reference

    ref = reference(ast.unparse(node))
    if ref:
        code, revision = ref
        mapped = {"id": identity("condition", code, True), "version": version("condition", code, revision)}
        if mapped != {"id": code, "version": revision}:
            node.values = [ast.parse(repr(mapped), mode="eval").body if k.value == "condition" else v
                           for k, v in zip(node.keys, node.values, strict=True)]


def _expressions(node):
    yield node
    for child in node.get("children", []):
        yield from _expressions(child)


async def _condition_values(session, user, draft):
    from app.modules.delivery.workshop_assets import _identity_fields, _protect_metric_filters
    from app.modules.qa import page_execution, resource_catalog
    from app.modules.qa.workshop_config import load_catalog

    catalog = await load_catalog(session, user, launch=False)
    root = draft["objectType"]
    rels = {r["id"]: r for r in catalog["relations"]}
    types = {o["id"] for o in catalog["objects"]}
    async def fields(code):
        if code not in types:
            catalog["objects"].append(await resource_catalog.definition(session, user, "objects", code))
            types.add(code)
        return _identity_fields(catalog, code)

    root_fields = await fields(root)
    result = []
    for index, expr in enumerate(_expressions(draft["expression"])):
        def add(site, field, object_type=None):
            result.append({"node": index, "site": site, "field": field, **({"objectType": object_type} if object_type else {})})

        if expr["kind"] == "field" and expr["field"] in root_fields and expr.get("value") is not None:
            add("field", expr["field"], root_fields[expr["field"]])
        elif expr["kind"] == "relation" and expr.get("match"):
            rel = rels.get(expr["relation"]) or await resource_catalog.definition(session, user, "relations", expr["relation"])
            peer = rel["to"] if rel["from"] == root else rel["from"]
            peer_fields = await fields(peer)
            for name, condition in sorted(expr["match"].items()):
                if name in peer_fields and condition.get("value") is not None:
                    add("match", name, peer_fields[name])
        elif expr["kind"] == "metric" and (expr.get("query") or {}).get("filters"):
            query = {**deepcopy(expr["query"]), "metricVersion": expr["metricVersion"]}
            card = {"kind": page_execution.METRIC_PLAN_KIND, "metricId": expr["metric"], "query": query}
            await _protect_metric_filters(session, user, {"cards": [card]}, catalog)
            for dim, selected in sorted(query["filters"].items()):
                if isinstance(selected, dict) and "$target" in selected:
                    add("filter", dim)
    return result


def _comparisons(value):
    nodes = list(_expressions(value["expression"]))
    seen = set()
    for spec in value.get("localValues", []):
        index, site, field = spec["node"], spec["site"], spec["field"]
        node = nodes[index] if index < len(nodes) else {}
        if (index, site, field) in seen:
            raise ValueError("条件输入绑定重复")
        seen.add((index, site, field))
        if site == "field" and node.get("kind") == "field" and node.get("field") == field:
            holder, key = node, "value"
        elif site == "match" and node.get("kind") == "relation":
            holder, key = node.get("match", {}).get(field, {}), "value"
        elif site == "filter" and node.get("kind") == "metric":
            holder, key = (node.get("query") or {}).get("filters") or {}, field
        else:
            raise ValueError("条件输入绑定与表达式不一致")
        if holder.get(key) is None:
            raise ValueError("条件输入绑定缺少取值位置")
        yield spec, holder, key


def visit(target, draft, identity, version):
    value = deepcopy(draft)

    def ref(holder, field, kind, pin=None):
        if holder and holder.get(field):
            code = holder[field]
            holder[field] = identity(kind, code, True)
            if pin and holder.get(pin) is not None:
                holder[pin] = version(kind, code, holder[pin])

    if target == "condition":
        ref(value, "objectType", "object")
        for spec in value.get("localValues", []):
            ref(spec, "objectType", "object")
            if spec["site"] == "filter":
                ref(spec, "field", "dimension")
        for expr in _expressions(value["expression"]):
            kind = expr["kind"]
            if kind == "condition":
                ref(expr, "condition", kind, "version")
            elif kind == "metric":
                ref(expr, "metric", kind, "metricVersion")
                query = expr.get("query") or {}
                for group in ("groupBy", "group_by"):
                    if query.get(group):
                        query[group] = [identity("dimension", code, True) for code in query[group]]
                if query.get("filters"):
                    query["filters"] = {identity("dimension", code, True): vals for code, vals in query["filters"].items()}
            elif kind == "relation":
                ref(expr, "relation", kind)
    elif target == "automation":
        for spec in value.get("objectParameters", []):
            ref(spec, "objectType", "object")
        for step in value["definition"]["steps"]:
            if step["kind"] in {"action", "function"}:
                ref(step, "target", step["kind"], "version")
            ref(step.get("compensation"), "target", "action", "version")
            ref(step.get("collection"), "id", "collection", "version")
            for child in step.get("calls", []):
                ref(child, "target", "automation", "version")
    elif target == "rule":
        trigger = value.get("trigger") or {}
        ref(trigger.get("automation"), "id", "automation", "version")
        ref(trigger.get("collection"), "id", "collection", "version")
    return value


def _slots(target, value):
    """Walk only contractually workspace-local positions. Paths use stable step IDs."""
    if target == "condition":
        for index, expr in enumerate(_expressions(value["expression"])):
            query = expr.get("query") or {}
            for field in ("releaseVersion", "release_version"):
                if expr["kind"] == "metric" and query.get(field):
                    yield query, field, "target-release", {
                        "kind": "assetBinding", "key": f"metric.{index}.release", "label": "指标查询的目标发布版本",
                        "source": expr["metric"], "choicesFrom": "releases",
                    }
        for index, (spec, holder, key) in enumerate(_comparisons(value)):
            literal = holder[key]
            def sample(item):
                return {bool: False, int: 0, float: 0.0, type(None): None}.get(type(item), "target-object")
            placeholder = [sample(i) for i in literal] if isinstance(literal, list) else sample(literal)
            source_type = spec.get("objectType")
            item = {"kind":"assetBinding", "key":f"comparison.{index}", "label":f"{spec['field']} 的目标条件值",
                    "input":"json", "source":json.dumps(placeholder, ensure_ascii=False)}
            if source_type:
                item.update(objectType=source_type, input="objectIds" if isinstance(literal, list) else "objectId")
            yield holder, key, placeholder, item
        return
    for step in value["definition"]["steps"]:
        step_id, name = step["id"], step["name"]
        def requirement(field, title, choices, **details):
            return {"kind": "assetBinding", "key": f"{step_id}.{field}", "label": f"{name} · {title}",
                    "source": name, "choicesFrom": choices, **details}

        if step["kind"] in {"fetch", "emit"}:
            choices = "fetchOperations" if step["kind"] == "fetch" else "emitOperations"
            yield step, "target", "target.operation", requirement("operation", "连接器操作", choices)
        if step.get("approval"):
            approval = step["approval"]
            yield approval, "assigneeId", "target-approver", requirement("assignee", "审批人", "approvers")
            if approval.get("escalateTo"):
                yield approval, "escalateTo", "target-escalation", requirement("escalation", "超时接收人", "approvers")
        for field, call in (("object", step if step["kind"] == "action" else None),
                            ("compensationObject", step.get("compensation"))):
            binding = call.get("objectId") if call else None
            if binding is not None and binding.get("source", "literal") == "literal":
                label = "动作目标对象" if field == "object" else "补偿目标对象"
                yield binding, "value", "target-object", requirement(field, label, "objects", actionId=call["target"])
        for spec in value.get("objectParameters", []):
            if spec["stepId"] != step_id:
                continue
            call = step["compensation"] if spec.get("compensation") else step
            param = spec["parameter"]
            prefix = "compensationParams" if spec.get("compensation") else "params"
            binding = call["params"][param]
            info = {"actionId": call["target"], "objectType": spec["objectType"], "parameter": param}
            if spec.get("multiple"):
                for index in range(len(binding["value"])):
                    yield binding["value"], index, "target-object", requirement(
                        f"{prefix}.{param}.{index}", f"参数 {param} 的第 {index + 1} 个对象", "objects", **info)
            else:
                yield binding, "value", "target-object", requirement(f"{prefix}.{param}", f"参数 {param}", "objects", **info)


def portable(target, draft):
    value = clean(target, draft)
    if target == "condition":
        for expr in _expressions(value["expression"]):
            # Source contract hashes contain local object bindings. The target authoring service pins afresh.
            expr.pop("resourceVersion", None)
    requirements = []
    for holder, field, placeholder, item in _slots(target, value):
        holder[field] = placeholder
        requirements.append(item)
    return value, requirements


async def binding_choices(session, user):
    from app.modules.automation.approvals import approvers
    from app.modules.integration.models import ExtSystem, ExtSystemStatus
    from app.modules.integration.protocol_transports import ExtOperation
    from app.modules.versioning.models import OntologyRelease

    result = {"approvers": [], "fetchOperations": [], "emitOperations": [], "releases": []}
    if user.func.get("rules") == "manage":
        result["approvers"] = [{"value": m["id"], "label": m["name"]} for m in await approvers(session)]
    if user.func.get("external-systems") in {"view", "manage"}:
        rows = await session.execute(select(ExtSystem.code, ExtSystem.name, ExtOperation.code, ExtOperation.name, ExtOperation.purpose)
            .join(ExtOperation, ExtOperation.sys_id == ExtSystem.id)
            .where(ExtSystem.ontology_id == user.ontology_id, ExtOperation.ontology_id == user.ontology_id,
                   ExtSystem.status != ExtSystemStatus.disabled, ExtOperation.status == "active")
            .order_by(ExtSystem.code, ExtOperation.code))
        for system, name, code, operation, purpose in rows:
            choice = {"value": f"{system}.{code}", "label": f"{name} · {operation}"}
            if purpose in {"fetch", "probe"}:
                result["fetchOperations"].append(choice)
            elif purpose == "emit" and user.func.get("external-systems") == "manage":
                result["emitOperations"].append(choice)
    if user.func.get("releases") in {"view", "manage"}:
        releases = await session.scalars(select(OntologyRelease.ver).where(OntologyRelease.ontology_id == user.ontology_id)
                                         .order_by(OntologyRelease.id.desc()))
        result["releases"] = [{"value": ver, "label": ver} for ver in releases]
    return result


async def bind(session, user, node, option, draft):
    value = deepcopy(draft)
    choices = option.get("assetBindings", {})
    slots = list(_slots(node["target"], value))
    # An uploaded manifest is untrusted. Recompute slots from the source grammar, independently of mapped IDs.
    expected = [item for *_, item in _slots(node["target"], node["draft"])]
    if expected != node.get("requirements", []) or not isinstance(choices, dict) or choices.keys() != {r["key"] for r in expected}:
        raise AppError("请按定义为每项本地资源选择目标绑定", code="PACKAGE_MAPPING_INVALID", status_code=422)
    evidence = {}
    for holder, field, _, item in slots:
        key, kind = item["key"], item.get("choicesFrom")
        choice = choices[key]
        if item.get("input") in {"json", "objectId", "objectIds"}:
            if item["input"] in {"objectId","objectIds"}:
                raw = holder[field]
                multi = isinstance(raw, list)
                if multi != isinstance(choice, list):
                    raise AppError("目标条件的对象数量形式不匹配", code="PACKAGE_MAPPING_INVALID", status_code=422)
                values = choice if multi else [choice]
                if any(not isinstance(v, str) or not v.strip() for v in values):
                    raise AppError("请选择有效的目标对象编号", code="PACKAGE_MAPPING_INVALID", status_code=422)
                sample = raw[0] if multi and raw else raw
                if type(sample) in {float, int}:
                    values = [type(sample)(v) for v in values]
                choice = values if multi else values[0]
            holder[field] = choice
            evidence[key] = choice
            continue
        if not isinstance(choice, str) or not choice.strip() or len(choice) > 512 or any(ord(c) < 32 for c in choice):
            raise AppError(f"请选择有效的{item['label']}", code="PACKAGE_MAPPING_INVALID", status_code=422)
        if kind == "approvers":
            from app.modules.automation.approvals import approvers

            if not await approvers(session, {choice}):
                raise AppError("审批接收人须为目标本体的有效成员", code="PACKAGE_MAPPING_INVALID", status_code=422)
        elif kind == "releases":
            from app.modules.versioning.repo import ReleaseRepo

            check_func(user, "releases", "view")
            await ReleaseRepo(session).by_ver_or_404(choice)
        elif kind in {"fetchOperations", "emitOperations"}:
            from app.modules.integration.models import ExtSystem, ExtSystemStatus
            from app.modules.integration.protocol_transports import ExtOperation

            fetch = kind == "fetchOperations"
            check_func(user, "external-systems", "view" if fetch else "manage")
            system, _, operation = choice.partition(".")
            statement = (select(ExtSystem.id, ExtSystem.lock_version, ExtOperation.id, ExtOperation.lock_version)
                .join(ExtOperation, ExtOperation.sys_id == ExtSystem.id)
                .where(ExtSystem.ontology_id == user.ontology_id, ExtOperation.ontology_id == user.ontology_id,
                       ExtSystem.status != ExtSystemStatus.disabled, ExtSystem.code == system,
                       ExtOperation.code == operation, ExtOperation.status == "active",
                       ExtOperation.purpose.in_(("fetch", "probe") if fetch else ("emit",))))
            if "bindingDigest" in option:
                statement = statement.with_for_update(read=True)
            match = (await session.execute(statement)).one_or_none()
            if match is None:
                raise AppError("目标连接器操作不可用或用途不匹配", code="PACKAGE_MAPPING_INVALID", status_code=422)
            evidence[key] = [choice, *match]
        holder[field] = choice
        evidence.setdefault(key, choice)
    return clean(node["target"], value), evidence


async def preflight_problem(session, user, node, option, current):
    if node["target"] == "automation" and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", option.get("targetId") or node["id"]):
        return "流程编码须以字母开头，最多48位，支持字母、数字、下划线和连字符"
    if node["target"] == "condition" and option.get("mode") == "update" and current and current["edit"]["pendingDraft"]:
        return "目标业务条件有未发布的编辑，请先在业务条件页面处理草稿"
    return None


async def install(session, user, target, draft, *, target_id=None):
    value = clean(target, draft)
    if target == "automation":
        actual = await _object_parameters(session, user, value["definition"])
        if value.get("objectParameters", []) != actual:
            raise Conflict("目标动作的对象参数合同与模板不一致，请核对动作映射", code="PACKAGE_TARGET_CHANGED")
        expected = (await flows.definition(session, target_id)).lock_version if target_id is not None else None
        result = await flows.save(session, user, target_id or value["api"], value["name"], value["enabled"],
                                  Plan.model_validate(value["definition"]), expected)
        return result["id"]
    from app.modules.semantics.router import human_editor

    human_editor(user)
    enabled = value.pop("enabled")
    declared = value.pop("localValues", [])
    actual = await _condition_values(session, user, value)
    order = lambda spec: (spec["node"], spec["site"], spec["field"])
    if sorted(actual, key=order) != sorted(declared, key=order):
        raise Conflict("目标对象的身份字段与条件绑定不一致，请核对对象与条件的映射", code="PACKAGE_TARGET_CHANGED")
    if target_id is not None:
        row = await conditions.row_for(session, target_id, lock=True)
        saved = await conditions.snapshot(session, user, target_id, inactive=True)
        if row.draft != saved:
            raise Conflict("目标业务条件存在未发布的编辑，请先处理草稿", code="PACKAGE_TARGET_CHANGED")
        value["expectedVersion"] = row.lock_version
    # Both normal writer calls are in the install receipt's savepoint, including destination resource pins.
    saved = await conditions.save(session, user, value, target_id)
    published = await conditions.publish(session, user, saved["id"], saved["version"])
    if not enabled:
        await conditions.set_enabled(session, user, saved["id"], published["version"], enabled=False)
    return saved["id"]

"""Read-only engineering diagnostics shared by authoring and runtime assistants."""
from pydantic import Field
from sqlalchemy import select

from app.common.auth import check_func
from app.core.clock import now
from app.core.errors import AppError, NotFound
from app.modules.qa.goal_contracts import Code, Input


class ReadinessQuery(Input):
    object_type: Code
    fields: list[Code] = Field(default_factory=list, max_length=64)


def construction_needs(records):
    needs = {}
    for record in records:
        if record["tool"] != "inspect_readiness":
            continue
        result = record["result"]
        code = result.get("objectType")
        if code in needs and result.get("readiness") == "configured" and set(needs[code]["fields"]) <= set(result.get("requestedFields", [])):
            needs.pop(code)
        if result.get("readiness") != "needs_configuration":
            continue
        code = result["objectType"]
        entry = needs.setdefault(code, {"objectType": code, "name": result["name"], "fields": []})
        entry["fields"] = sorted(set(entry["fields"]) | set(result.get("requestedFields", [])))
    return list(needs.values())


async def inspect_capability(session, user, target, code, authored):
    from app.modules.qa import resource_catalog
    kind = {"relation": "relations", "metric": "metrics", "function": "functions", "action": "actions",
            "rule": "rules", "event": "events", "condition": "conditions", "automation": "automations"}[target]
    result = {"kind": kind, "id": code, "name": authored.get("name") or code, "state": "defined", "dataRead": False,
              "basis": "published_contract", "executionVerified": False, "issues": []}
    if target in ("automation", "condition") and authored.get("base", {}).get("enabled") is False:
        return {**result, "state": "inactive"}
    try:
        definition = await resource_catalog.definition(session, user, kind, code)
        result.update(name=definition.get("title") or definition.get("name") or code,
                      version=definition.get("version"), resourceVersion=definition["resourceVersion"])
        if target == "metric":
            result.update(state="configured" if definition.get("trialReady") else "needs_configuration",
                          issues=definition.get("issues", []))
        elif target == "function":
            unavailable = definition.get("machine", {}).get("unavailable")
            result.update(state="needs_configuration" if unavailable else "configured",
                          issues=[unavailable] if unavailable else [])
        elif target == "relation":
            result["endpoints"] = {key: definition[key] for key in ("from", "to", "fromProp", "toProp")}
    except AppError as error:
        if error.status_code in (401, 403):
            raise
        result.update(state="unverifiable", issues=[{"code": error.code, "message": error.message}])
    return result


async def inspect(session, user, arguments, *, authoring=False):
    from app.modules.qa import resource_catalog
    from app.modules.qa.explore_api import _bind
    from app.modules.qa.object_source import primary_property
    from app.modules.static.models import ObjectStatus, ObjectType

    try:
        call = ReadinessQuery.model_validate(arguments)
    except ValueError:
        raise AppError("对象工程检查参数无效", code="READINESS_ARGUMENTS_INVALID", status_code=422) from None
    if authoring:
        check_func(user, "object-types", "manage")
        allowed = None
    else:
        definition = await resource_catalog.definition(session, user, "objects", call.object_type)
        allowed = {prop["api"] for prop in definition["properties"]}
    obj = await session.scalar(select(ObjectType).where(ObjectType.code == call.object_type,
                                                       ObjectType.ontology_id == user.ontology_id))
    if obj is None:
        raise NotFound("对象类型不存在")
    properties = {p.api_name: p for p in obj.properties if not p.is_sensitive and p.visibility != "hidden"
                  and (allowed is None or p.api_name in allowed)}
    primary = primary_property(obj)
    default_title = next((prop.api_name for prop in obj.properties if getattr(prop, "is_title", False)), None)
    requested_fields = call.fields or ([default_title] if default_title in properties else [])
    gaps = []
    if not call.fields and default_title and default_title not in properties:
        gaps.append({"code": "OBJECT_DEFAULT_FIELD_UNAVAILABLE", "message": "对象的默认展示字段当前不可读取", "target": "object"})
    if obj.status != ObjectStatus.published:
        gaps.append({"code": "OBJECT_UNPUBLISHED", "message": "对象定义尚未发布", "target": "object"})
    if primary is None or primary.api_name not in properties:
        gaps.append({"code": "OBJECT_IDENTIFIER_UNAVAILABLE", "message": "缺少明确且可读取的对象主键", "target": "object"})
    missing = [field for field in requested_fields if field not in properties]
    if missing:
        gaps.append({"code": "OBJECT_FIELDS_UNAVAILABLE", "message": "所需字段未定义或当前不可读取",
                     "fields": missing, "target": "object"})
    mapped = []
    if obj.status == ObjectStatus.published and primary is not None and primary.api_name in properties:
        try:
            _, bound = await _bind(session, obj.code)
            if bound is None:
                gaps.append({"code": "DATA_NOT_CONFIGURED", "message": "对象尚未接通可读取的数据来源", "target": "source_mapping"})
            else:
                mapped = sorted(set(bound.out) & set(properties))
                unmapped = [field for field in requested_fields if field in properties and field not in mapped]
                if unmapped:
                    gaps.append({"code": "OBJECT_FIELDS_UNMAPPED", "message": "所需字段尚无可读取映射",
                                 "fields": unmapped, "target": "source_mapping"})
        except AppError as error:
            if error.status_code in (401, 403):
                raise
            gaps.append({"code": error.code, "message": error.message, "target": "read_binding"})
    result = {"objectType": obj.code, "name": obj.display_name, "definitionVersion": obj.lock_version,
              "observedAt": now().isoformat(), "basis": "definition_and_binding", "dataRead": False,
              "readiness": "needs_configuration" if gaps else "configured",
              "primaryKey": primary.api_name if primary and primary.api_name in properties else None,
              "readableFieldCount": len(mapped), "requestedFields": requested_fields, "gaps": gaps}
    if gaps:
        result["buildRequest"] = {
            "objectType": obj.code, "name": obj.display_name,
            "goal": f"补齐「{obj.display_name}」的本体工程配置，使所需数据能够按原口径读取",
            "issues": gaps, "requires": "修复后重新读取原对象及所需字段进行核验",
        }
    else:
        result["next"] = "使用query_objects读取实际记录，查询结果才能证明数据是否存在及是否新鲜"
    from app.modules.qa.task_service import contains_credentials
    if contains_credentials(result):
        raise AppError("诊断包含敏感连接信息，请在数据接入页核对", code="READINESS_REDACTED", status_code=422)
    return result

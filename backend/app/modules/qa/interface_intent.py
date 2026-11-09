"""Explicit interface reads and trusted continuation; never compiles an interface to SQL."""

import json
from copy import deepcopy
from typing import Literal

from fastapi.encoders import jsonable_encoder
from pydantic import ConfigDict, Field, ValidationError, model_validator

from app.core.errors import AppError
from app.core.schema import ApiModel
from app.modules.qa.capability_context import capabilities
from app.modules.qa.interface_query import InterfaceFilter, InterfaceSearch, search_interface
from app.modules.qa.query_context import history_turns, neutral_turn

GUIDE = """
【对象接口查询】
interfaces 是当前授权接口合同和明确实现映射，不是物理表，不是对象关系，不可猜SQL UNION。
需要跨接口全部实现读取相同语义属性时，仅返回一个完整JSON意图：
{"interfaceQuery":{"interfaceId":"目录真实接口id","mode":"rows","properties":[],"filters":[],
"context":{"mode":"new","sourceTurnId":null,"replace":[],"remove":[]}}}。
mode只支持rows明细或count真实总数；rows.properties为空表示全部共享属性，非空须逐字使用共享属性id。
filters为全部AND：每项{propertyId,op,value}，op=eq/ne/gt/gte/lt/lte/in/notIn/isNull/notNull；数值和布尔不能写成字符串。
筛选须服从合同filterable和具体属性授权，最终以真实网关校验为准；失败不能删条件、放宽成无条件查询。
JSON/数组属性只能读取，不能作为普通筛选。required只要求成员存在属性映射，不保证每条数据非空。
只有previous_interface_query中的可信成功计划可续问。续问context必须mode=continue、sourceTurnId为其真实来源，
interfaceId和合同版本必须一致；filters只写本轮替换条件，每个涉及共享属性都必须列入replace，替换该属性全部旧约束。
remove删除整项共享属性的全部旧约束，与replace互斥；未声明变更的筛选由服务端完整保留，不能自行丢弃。
properties和mode是本轮最终输出。新任务用mode=new、sourceTurnId=null、replace/remove为空，不沿用旧筛选。
不能将previous_query或previous_query_plan静默改成接口续问；接口之外的新任务也必须显式声明new及空来源。
服务端rows最多返回200条并给真实total；count为所有授权实现符合条件的真实总数。
不支持全局排序、复杂跨字段OR或其他聚合；若不能用现有其他查询路径准确表达，应明确澄清，不能换成近似查询。
会话scope或caliber非空时接口查询暂不兼容，不能漏掉会话范围。公共规则是独立配置和执行合同，读接口数据不会触发规则或动作。
"""


class QueryContext(ApiModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["new", "continue"]
    source_turn_id: str | None
    replace: list[str] = Field(max_length=500)
    remove: list[str] = Field(max_length=500)


class InterfaceIntent(ApiModel):
    model_config = ConfigDict(extra="forbid")
    interface_id: str = Field(min_length=1, max_length=64)
    mode: Literal["rows", "count"]
    properties: list[str] = Field(max_length=500)
    filters: list[InterfaceFilter] = Field(max_length=50)
    context: QueryContext

    @model_validator(mode="after")
    def finite_json(self):
        json.dumps(self.model_dump(mode="json"), allow_nan=False)
        return self


def invalid(message):
    raise AppError(message, code="QA_INTERFACE_CONTEXT_INVALID", status_code=422)


def repair_preserves_query(original, repaired):
    """Only missing context declarations may be repaired; business conditions stay frozen."""
    if not isinstance(original, dict) or not isinstance(repaired, dict):
        return False
    if {key: value for key, value in original.items() if key != "context"} != {
            key: value for key, value in repaired.items() if key != "context"}:
        return False
    old_context, new_context = original.get("context"), repaired.get("context")
    if not isinstance(new_context, dict):
        return False
    old_context = old_context if isinstance(old_context, dict) else {}
    if any(key in old_context and old_context[key] != new_context.get(key) for key in ("mode", "sourceTurnId")):
        return False
    return new_context.get("remove") == old_context.get("remove", []) and all(
        field in new_context.get("replace", []) for field in old_context.get("replace", []))


async def visible_interfaces(session, user, request=None):
    if user.func.get("object-types") not in ("view", "manage"):
        return []
    catalog = await capabilities(session, user, request, readable_only=True)
    objects = {obj["id"]: obj for obj in catalog.get("objects", []) if obj.get("rowAccess") != "none"}
    result = []
    for row in catalog.get("interfaces", []):
        members = [member for member in row.get("implementations", [])
                   if member.get("objectType") in objects and member.get("rowAccess") != "none"]
        properties = []
        for prop in row.get("properties", []):
            mapped = [(member, member.get("mapping", {}).get(prop["id"])) for member in members]
            filterable = bool(mapped) and all(api is None or any(
                field["api"] == api and field.get("filterable") is True
                for field in objects[member["objectType"]].get("properties", [])) for member, api in mapped)
            properties.append({**prop, "filterable": filterable})
        result.append({**row, "properties": properties, "implementations": members})
    return result


async def context_lines(session, user, request=None):
    return [json.dumps(row, ensure_ascii=False) for row in await visible_interfaces(session, user, request)]


def previous_query(conversation, release, ontology_id, owner_id, *, runtime):
    """Only committed plans are reusable; tables and narrative text never supply conditions."""
    if not isinstance(runtime, str) or not runtime:
        return None
    pending_source = None
    for turn in history_turns(conversation, release, ontology_id, owner_id, runtime=runtime):
        if neutral_turn(turn):
            continue
        answer = (turn.snapshot or {}).get("answer") or {}
        if answer.get("card") == "clarify":
            pending = (turn.sem_plan or {}).get("pending") or {}
            source = pending.get("sourceTurnId")
            if (pending.get("sourceKind") != "interface" or pending.get("scope") != "query"
                    or not isinstance(source, str) or pending_source is not None and source != pending_source):
                return None
            pending_source = source
            continue
        if pending_source is not None and turn.code != pending_source:
            return None
        proof = (turn.sem_plan or {}).get("interfaceQuery")
        if (getattr(turn.kind, "value", turn.kind) not in ("answer", "empty")
                or getattr(turn, "sql_text", None) or not isinstance(proof, dict)
                or proof.get("kind") != "interface-query-v1"
                or type(proof.get("interfaceVersion")) is not int or proof["interfaceVersion"] < 1):
            return None
        try:
            plan = InterfaceIntent.model_validate({key: proof[key] for key in
                ("interfaceId", "mode", "properties", "filters", "context")})
        except (KeyError, ValueError, TypeError):
            return None
        return {**plan.model_dump(by_alias=True), "interfaceVersion": proof["interfaceVersion"],
                "sourceTurnId": turn.code, "question": turn.question}
    return None


def resolve_plan(value, previous, interfaces, *, reset=False):
    try:
        plan = InterfaceIntent.model_validate(value)
    except (ValidationError, ValueError, TypeError):
        invalid("接口查询需要完整的接口、输出、筛选和本轮来源声明")
    interface = next((row for row in interfaces if row.get("id") == plan.interface_id), None)
    if interface is None:
        invalid("接口不在当前授权能力目录中，请重新选择可见接口")
    fields = {prop["id"] for prop in interface.get("properties", [])}
    context = plan.context
    for values in (plan.properties, context.replace, context.remove):
        if len(values) != len(set(values)) or not set(values) <= fields:
            invalid("输出和条件变更必须使用不重复的当前共享属性编号")
    if not {condition.property_id for condition in plan.filters} <= fields:
        invalid("筛选必须使用当前接口的真实共享属性编号")
    if set(context.replace) & set(context.remove):
        invalid("同一共享属性不能同时替换和移除")
    if context.mode == "new":
        if context.source_turn_id is not None or context.replace or context.remove:
            invalid("新接口查询必须使用空来源且不声明旧条件变更")
        merged = plan.filters
    else:
        if (reset or previous is None or previous.get("interfaceId") != plan.interface_id
                or previous.get("sourceTurnId") != context.source_turn_id
                or previous.get("interfaceVersion") != interface.get("lockVersion")):
            invalid("接口续问缺少同任务、同合同版本的准确可信来源，请重新明确完整条件")
        changed = {condition.property_id for condition in plan.filters}
        if changed != set(context.replace):
            invalid("本轮筛选涉及的共享属性必须完整声明为replace，移除条件请使用remove")
        previous_filters = [InterfaceFilter.model_validate(condition) for condition in previous["filters"]]
        old_fields = {condition.property_id for condition in previous_filters}
        if not set(context.remove) <= old_fields:
            invalid("不能移除可信上一查询中不存在的条件")
        discarded = set(context.replace) | set(context.remove)
        merged = [condition for condition in previous_filters if condition.property_id not in discarded] + plan.filters
        if len(merged) > 50:
            invalid("接口筛选条件超过上限，请缩小查询")
    return {**plan.model_dump(by_alias=True), "filters": [condition.model_dump(by_alias=True) for condition in merged],
            "interfaceVersion": interface["lockVersion"]}


async def execute(session, user, ctx, value, previous, *, session_scope=None, caliber_lines=None, reset=False, request=None):
    if session_scope or caliber_lines:
        invalid("接口查询暂不能叠加已选会话范围或口径；请使用不限范围的会话并明确完整条件")
    interfaces = await visible_interfaces(session, user, request)
    plan = resolve_plan(value, previous, interfaces, reset=reset)
    result = jsonable_encoder(await search_interface(plan["interfaceId"], InterfaceSearch(page=1, size=1 if plan["mode"] == "count" else 200,
        filters=[InterfaceFilter.model_validate(condition) for condition in plan["filters"]]), session, user, ctx))
    if result["interfaceVersion"] != plan["interfaceVersion"]:
        raise AppError("接口合同在规划期间已变化，请重新提问", code="VERSION_CONFLICT", status_code=409)
    session.info["qa_interface_query"] = {"kind": "interface-query-v1", **deepcopy(plan)}
    source = plan["context"]["sourceTurnId"]
    basis = {"interfaceId": plan["interfaceId"], "interfaceVersion": result["interfaceVersion"],
             "perm": "已按各具体对象的字段、行级范围和用途权限过滤", "sources": result["sources"]}
    if source:
        basis["context"] = {"sourceTurnId": source, "summary": "保留未声明变更的筛选，并重新读取全部授权实现"}
    if plan["mode"] == "count":
        columns = [{"key": "c0", "title": "符合条件的数量", "align": "right"}]
        rows = [{"c0": result["total"]}]
        text = f"符合条件的记录共 {result['total']} 条。"
    else:
        wanted = plan["properties"] or [column["key"] for column in result["columns"]]
        column_map = {column["key"]: column for column in result["columns"]}
        columns = [{"key": "c0", "title": "对象类型"}, {"key": "c1", "title": "对象编号"},
                   *[{**column_map[key], "key": f"c{index + 2}"} for index, key in enumerate(wanted)]]
        rows = [{"c0": item["objectType"], "c1": item["id"],
                 **{f"c{index + 2}": item["values"].get(key) for index, key in enumerate(wanted)}}
                for item in result["items"]]
        text = f"符合条件的记录共 {result['total']} 条，本次展示 {len(rows)} 条。"
    if plan["mode"] == "rows" and not rows:
        return "empty", {"lead": "没有查到符合条件的数据", "bold": "", "tail": "。", "tag": "无数据", "basis": basis}, 0
    return "answer", {"answer": {"card": "table", "text": text, "canPin": False, "basis": basis,
        "resultTotal": result["total"], "truncated": plan["mode"] == "rows" and result["total"] > len(rows),
        "table": {"id": "interface-result", "title": "接口查询", "columns": columns, "items": rows,
                  "total": 1 if plan["mode"] == "count" else result["total"], "summary": text, "paged": False}}}, len(rows)

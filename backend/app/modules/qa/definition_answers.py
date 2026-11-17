"""只使用当前账号可见的本体定义生成可追溯的问数回答。"""

import json
import re

from pydantic import ValidationError
from sqlalchemy import select

from app.common.context import ViewContext
from app.modules.action.checker import definition
from app.modules.dynamic.rules_schemas import RuleDefinitionMetadata
from app.modules.qa.capability_context import capabilities
from app.modules.qa.intent import action_summary, policy_view
from app.modules.static.models import Metric
from app.modules.static.service import StaticService
from app.modules.versioning.models import OntologyRelease


def _rule_text(item, raw):
    if item.get("rowAccess") == "none" or item.get("status") not in ("已发布", "变更中"):
        return ""
    prefix = (f"规则「{item['name']}」（{item['id']}，v{item['version']}）："
              f"{item.get('desc') or '未填写用途说明'}。定义不证明已触发、命中或执行。")
    try:
        value = RuleDefinitionMetadata.model_validate(raw)
    except (ValidationError, TypeError):
        return prefix + "当前已发布的详细配置无法确认。"
    if (value.id != item["id"] or value.version != item["version"] or value.obj_kind != item.get("object")
            or value.status not in ("已发布", "变更中")):
        return prefix + "当前已发布的详细配置与能力目录不一致，不能沿用。"
    trigger = value.trigger
    enabled = ("是" if trigger.enabled else "否") if "enabled" in trigger.model_fields_set else "未声明"
    trigger_parts = [f"方式={trigger.kind}", f"启用={enabled}"]
    fields = (("事件类型", trigger.event_id), ("事件过滤", trigger.filter)) if trigger.kind == "事件" else (
        (("计划", trigger.cron), ("时区", trigger.timezone)) if trigger.kind == "定时" else ())
    for label, detail in (*fields, ("说明", trigger.text)):
        if detail:
            trigger_parts.append(f"{label}={detail}")
    operators = {"=": "等于", "==": "等于", "!=": "不等于", "≠": "不等于", "<>": "不等于",
                 ">": "大于", "<": "小于", ">=": "大于或等于", "≥": "大于或等于",
                 "<=": "小于或等于", "≤": "小于或等于", "∈": "属于", "∉": "不属于"}
    conditions = []
    for condition in value.conds:
        subject = condition.field or condition.metric or condition.expression or "未命名条件"
        text = f"{subject} {operators.get(condition.op, condition.op)} {condition.value}"
        details = []
        if condition.metric_ver is not None:
            details.append(f"指标版本v{condition.metric_ver}")
        if condition.period:
            details.append({"day": "按日", "week": "按周"}.get(condition.period, condition.period))
        if condition.transform:
            details.append({"value": "当前值", "prev": "上期值", "wow": "周环比"}.get(condition.transform, condition.transform))
        if condition.expression and condition.expression != subject:
            details.append(f"取值表达式：{condition.expression}")
        conditions.append(text + (f"（{'，'.join(details)}）" if details else ""))
    auto = value.auto_stage
    text = (
        prefix + f"触发配置：{'；'.join(trigger_parts)}。"
        f"条件逻辑：{value.logic}；条件：{'；'.join(conditions) if conditions else '未配置独立条件'}。"
        f"判定表达式：{value.expr or '未配置'}。输出：{value.output}；级别：{value.level}。"
        f"自动动作：{'启用' if auto.enabled else '未启用，不会自动运行'}；"
        f"执行方式：{'自动' if auto.execution_mode == 'auto' else '人工确认'}；"
        f"动作类型：{auto.action_type_id or value.action_type_id or '未配置'}。"
        f"去重：{value.dedupe or '未配置'}；冷却：{value.cooldown or '未配置'}。"
    )
    return text


def _named_action(question, actions):
    """An exact canonical ID wins; aliases of one resource are not ambiguous."""
    hits = [item for item in actions if re.search(
        rf"(?<![a-z0-9_-]){re.escape(item['id'])}(?![a-z0-9_-])", question, re.I)]
    if hits:
        return hits[0] if len(hits) == 1 else None
    names = {}
    for item in actions:
        for name in {item.get("name"), item.get("title")} - {None, ""}:
            names.setdefault(name, []).append(item)
    for name, items in names.items():
        pattern = re.escape(name) if re.search(r"[\u4e00-\u9fff]", name) else (
            rf"(?<![a-z0-9_-]){re.escape(name)}(?![a-z0-9_-])")
        if re.search(pattern, question, re.I):
            if len(items) != 1:
                return None
            hits.extend(items)
    unique = {item["id"]: item for item in hits}
    return next(iter(unique.values())) if len(unique) == 1 else None


async def evidence(session, user, request=None, question=""):
    # shortcut: 精确点名动作或函数优先，其余最多 80 条；泛化检索需另行实现。
    try:
        async with session.begin_nested():
            catalog = await capabilities(session, user, request, readable_only=True)
    except Exception:
        catalog = {}
    session.info["qa_rule_run_catalog"] = [
        {"id": item["id"], "name": item.get("name") or "", "version": item["version"]}
        for item in catalog.get("rules", [])
        if isinstance(item.get("id"), str) and item.get("version") is not None and item.get("rowAccess") != "none"
    ]
    result = {}

    def add(kind, item, text):
        if item.get("id") and text and len(result) < 80:
            result[f"{kind}:{item['id']}"] = text[:3000]

    objects = {o["id"]: o for o in catalog.get("objects", [])}
    actions = [item for item in catalog.get("actions", []) if item.get("rowAccess") != "none"]
    functions = [item for item in catalog.get("functions", []) if item.get("rowAccess") != "none"]

    def add_function(item):
        inputs = "、".join(f"{field['name']}（{field['type']}）" for field in item.get("inputs", [])) or "未声明"
        outputs = "、".join(f"{field['name']}（{field['type']}）" for field in item.get("outputs", [])) or "未声明"
        add("functions", item,
            f"函数「{item.get('title') or item.get('name')}」（{item['id']}）："
            f"{item.get('description') or '未填写说明'}。版本：{item.get('version') or '未声明'}；"
            f"运行模式：{item.get('runtimeMode') or '未声明'}；输入：{inputs}；输出：{outputs}。")

    async def add_action(action):
        if len(result) >= 80 or f"action:{action['id']}" in result:
            return
        target = objects.get(action.get("object"), {}).get("name") or action.get("objectApi") or "未指定"
        policy = policy_view(action.get("policy"))
        mode = {"suggest": "仅提供建议", "confirm": "确认后执行", "auto": "按策略限额自动执行"}[policy["mode"]]
        prefix = (f"动作「{action['name']}」（{action['id']}，{action.get('version')}），目标对象：{target}。"
                  f"已配置执行策略：{mode}；AI调用来源：{'允许' if policy['aiAllowed'] else '不允许'}。")
        try:
            async with session.begin_nested():
                value = await definition(session, action["id"], ViewContext(), "published", None)
        except Exception:
            add("action", action, prefix + "当前已发布的详细定义无法确认。")
            return
        if (value.get("id") != action["id"] or not action.get("version")
                or value.get("version") != action["version"]
                or value.get("targetKind") != action.get("object")
                or value.get("status") not in ("已发布", "变更中")):
            add("action", action, prefix + "详细定义与能力目录不一致，不能沿用。")
            return
        params = [f"{p.get('name', '')}（{p.get('type', '')}，{'必填' if p.get('required') else '选填'}"
                  f"{'，' + p['rule'] if p.get('rule') else ''}）" for p in value.get("params", [])]
        text = (prefix + action_summary(value) + f"参数：{'；'.join(params) if params else '未配置参数'}。"
                "提交时还需通过目标对象、权限等系统校验。")
        add("action", action, text)

    if question and (selected_action := _named_action(question, actions)):
        await add_action(selected_action)
    if question and (selected_function := _named_action(question, functions)):
        add_function(selected_function)
    for obj in objects.values():
        props = "、".join(p["name"] for p in obj.get("properties", [])) or "未配置可见属性"
        add(
            "object",
            obj,
            f"对象类型「{obj['name']}」：{obj.get('description') or '未填写说明'}；可见属性：{props}。",
        )
    for prop in catalog.get("sharedProperties", []):
        add("sharedProperties", prop,
            f"共享属性「{prop['name']}」（{prop['id']}）：类型={prop['type']}；单位={prop.get('unit') or '无'}；"
            f"{prop.get('description') or '未填写说明'}。共享属性是语义合同，具体字段必须按接口显式映射。")
    for interface in catalog.get("interfaces", []):
        members = [member for member in interface.get("implementations", [])
                   if member.get("objectType") in objects and member.get("rowAccess") != "none"]
        props = "、".join(f"{prop['name']}（{prop['id']}，{'必需映射' if prop.get('required') else '可选映射'}）"
                         for prop in interface.get("properties", [])) or "尚无共享属性"
        mappings = "；".join(f"{member.get('name') or member['objectType']}："
                              + json.dumps(member.get("mapping", {}), ensure_ascii=False) for member in members)
        add("interfaces", interface,
            f"对象接口「{interface['name']}」（{interface['id']}）：{interface.get('description') or '未填写说明'}。"
            f"共享属性：{props}。授权实现的显式映射：{mappings or '无可见实现'}。"
            "接口不是物理表或对象关系；必需映射不保证数据值非空。公共规则须单独配置并经现有规则通道执行，接口读取不触发规则。")
    for action in actions:
        await add_action(action)
    metric_ids = [item["id"] for item in catalog.get("metrics", [])]
    if metric_ids:
        for metric in await session.scalars(select(Metric).where(Metric.code.in_(metric_ids))):
            add(
                "metric",
                {"id": metric.code},
                f"指标「{metric.display_name}」（{metric.code}，{metric.version}）：计算公式 {metric.formula or '未配置'}，单位 {metric.unit or '未配置'}。",
            )
    service = StaticService(session, ViewContext())
    if user.func.get("link-types", "none") in ("view", "manage"):
        for link in await service._links():
            if link.get("status") == "已发布" and link.get("from") in objects and link.get("to") in objects:
                add(
                    "link",
                    link,
                    f"关系「{link['name']}」：{objects[link['from']]['name']} → {objects[link['to']]['name']}；"
                    f"{link.get('desc') or '未填写说明'}。基数：{link.get('card') or '未声明'}；"
                    f"允许空关联：{ {True: '是', False: '否'}.get(link.get('nullable'), '未声明')}。",
                )
    if user.func.get("dimensions", "none") in ("view", "manage"):
        for dim in await service._dims():
            if dim.get("status") == "已发布" and (not dim.get("object") or dim["object"] in objects):
                add(
                    "dimension",
                    dim,
                    f"{dim.get('kind') or '维度'}「{dim['name']}」：{dim.get('desc') or '未填写说明'}；来源属性：{dim.get('attr') or '未配置'}。",
                )
    visible_rules = [item for item in catalog.get("rules", [])
                     if item.get("rowAccess") != "none" and item.get("status") in ("已发布", "变更中")
                     and isinstance(item.get("id"), str) and type(item.get("version")) is int and item["version"] > 0]
    published_rules = {}
    if visible_rules:
        try:
            async with session.begin_nested():
                value = await session.scalar(select(OntologyRelease.snapshot["rules"])
                    .where(OntologyRelease.ontology_id == user.ontology_id)
                    .order_by(OntologyRelease.id.desc()).limit(1))
            if isinstance(value, dict):
                published_rules = value
        except Exception:
            pass  # Never substitute drafts or unscoped current definitions for a missing published snapshot.
    for item in visible_rules:
        add("rules", item, _rule_text(item, published_rules.get(item["id"])))
    for item in functions:
        if f"functions:{item['id']}" not in result:
            add_function(item)
    for item in catalog.get("events", []):
        if item.get("rowAccess") == "none":
            continue
        desc = item.get("description") or item.get("desc") or "未填写说明"
        add("events", item, f"事件类型「{item.get('name')}」（{item['id']}）：{desc}。")
    if user.func.get("glossary", "none") in ("view", "manage"):
        for term in await service._terms():
            if term.get("status") == "已发布":
                add(
                    "knowledge",
                    term,
                    f"业务知识「{term['name']}」（{term['id']}）：{term.get('definition') or '未填写定义'}。计算说明：{term.get('calc') or '未填写'}。",
                )
    return result


def select_evidence(question: str, items: dict[str, str]) -> dict[str, str]:
    """Narrow supplemental definitions only for one unambiguous authoritative anchor."""
    if (
        re.search(r"(?:本体|平台|系统).{0,8}(?:能力|概况|总览|概览)", question)
        or (
            re.search(r"本体|平台|系统|全部|所有|整体|各类", question)
            and re.search(r"有哪些|有什么|列举|列出|清单|目录|总览|概览", question)
        )
        or (
            re.search(r"\b(?:all|every|ontology|platform|system)\b", question, re.I)
            and re.search(r"\b(?:list|overview|capabilities|catalog|available)\b", question, re.I)
        )
    ):
        return dict(items)
    names, owners = {}, {}
    for key, text in items.items():
        name = re.search(r"「([^」]+)」", text)
        if not name or ":" not in key:
            return dict(items)
        names[key] = name[1]
        for term in (name[1], key.split(":", 1)[1]):
            owners.setdefault(term.casefold(), set()).add(key)
    hits = set()
    for term, keys in owners.items():
        han = re.findall(r"[\u4e00-\u9fff]", term)
        usable = len(han) >= 2 if han else len(re.findall(r"[a-z0-9]", term)) >= 3
        if not usable:
            continue
        pattern = re.escape(term) if han else rf"(?<![a-z0-9_-]){re.escape(term)}(?![a-z0-9_-])"
        if re.search(pattern, question, re.I):
            if len(keys) != 1:
                return dict(items)
            hits.update(keys)
    if len(hits) != 1:
        return dict(items)
    chosen = next(iter(hits))
    name = names[chosen]
    return {key: text for key, text in items.items() if key == chosen or name in text}


def prompt_lines(items):
    return [
        json.dumps([key, value], ensure_ascii=False, separators=(",", ":")) for key, value in items.items()
    ]


def valid_payload(value):
    return (
        isinstance(value, dict)
        and {"ids", "resetContext"} <= set(value)
        and set(value) <= {"ids", "resetContext", "explanation"}
        and type(value["resetContext"]) is bool
        and ("explanation" not in value or (
            isinstance(value["explanation"], str)
            and 0 < len(value["explanation"].strip()) <= 2000
        ))
    )


def snapshot(ids, items, explanation=None):
    if (
        not isinstance(ids, list)
        or not ids
        or len(ids) > 5
        or any(not isinstance(i, str) or i not in items for i in ids)
    ):
        return None
    chosen = list(dict.fromkeys(ids))
    text = "\n".join(items[i] for i in chosen) + "\n依据：当前本体中已发布的定义。"
    if explanation is not None:
        from app.modules.qa.task_service import contains_credentials

        if (not isinstance(explanation, str) or not 0 < len(explanation.strip()) <= 2000
                or contains_credentials(explanation)):
            return None
    return {
        "answer": {
            "card": "table",
            "definition": {"ids": chosen},
            "text": explanation.strip() if explanation is not None else text,
            "canPin": False,
            "table": {
                "id": "definitions",
                "title": "本体定义",
                "columns": [{"key": "c0", "title": "定义"}],
                "items": [{"c0": text}],
                "total": 1,
                "summary": "共1行",
                "paged": False,
            },
        }
    }

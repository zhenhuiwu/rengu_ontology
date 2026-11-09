"""能力目录（只读）：当前本体可被问数 / MCP 调用的对象类型、指标、函数、已绑定动作、规则与事件类型。

- 只读当前空间的定义表（会话已按本体隔离），不支持 ?ver=（历史版本没有试算 / 执行能力）。
- 每一节按对应页面的 view 权限放行，没有权限的节列入 omitted，不报错；一节都看不到 → 403。
  API 密钥的功能权限已被 scope 收窄：只有 meta:read 的密钥只能看到 objects / metrics 两节；
  再加 dynamic:read 看 rules，加 events:ingest 看 events（scope→页面映射见 admin/api_keys.SCOPE_PAGES）。
- 敏感属性、隐藏属性不出现；行级范围不随目录下发，只给 rowAccess（all / scoped / none）提示。
- 函数不暴露代码、样例；动作给出执行策略（action/policy 的公开函数读）和机器执行接口。
- 参数枚举（enum）：动作参数按提交校验同一个公开函数 checker.literal_enum_choices 解析；
  函数参数按入参注解 Literal[...] 解析（只是声明，解释器不强制）。没有声明的参数不带 enum 字段。
- 事件类型（static-t3）：已发布 / 变更中、未下线；载荷不带样例；ingest 给出事件接收接口，
  accepting = 已发布且来源为外部（static-t4，与 palantir-t4 入站检查一致）。
- 形状只增不改：palantir /machine/tools 基于 capabilities() 组装，新增内容一律是新键。
"""

import ast
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import lazyload

from app.common.auth import CurrentUser, row_filter
from app.common.row_filter import is_deny_all
from app.core.config import api_prefix
from app.core.errors import AppError, Forbidden
from app.modules.action import policy as action_policy
from app.modules.action.checker import literal_enum_choices
from app.modules.action.models import ActionType, TypeStatus
from app.modules.dynamic.rules_models import Rule, RuleStatus
from app.modules.event.models import EventType
from app.modules.functions.models import FnParam, Function
from app.modules.static.metric_trial import READINESS_BATCH_MAX, metrics_readiness
from app.modules.static.models import Metric, MetricStatus, ObjectStatus, ObjectType

SECTIONS = (
    ("objects", "object-types"),
    ("sharedProperties", "object-types"),
    ("interfaces", "object-types"),
    ("metrics", "metrics"),
    ("functions", "functions"),
    ("actions", "action-types"),
    ("rules", "rules"),
    ("events", "event-types"),
)
NOTES = [
    "只含当前版本已发布（规则 / 动作含变更中）的定义；没有权限的节见 omitted。",
    "rowAccess 只是提示：none = 调用者看不到该对象任何行，scoped = 按行级范围过滤；"
    "取数时后台照常按调用者过滤。",
    "敏感属性、隐藏属性不列出。",
    "enum 只出现在声明了取值的参数上：动作参数来自参数规则（枚举列表为元素取值）；"
    "本地函数参数注解 Literal[...] 调用时不强制；远程纯计算按固定版本 JSON schema 严格校验。",
]


def _can_view(user: CurrentUser, page: str) -> bool:
    return user.func.get(page, "none") in ("view", "manage")


async def _row_access(user: CurrentUser, code: str | None, cache: dict[str, str]) -> str | None:
    if not code:
        return None
    if code not in cache:
        expr = await row_filter(user, code)
        cache[code] = "all" if expr is None else "none" if is_deny_all(expr) else "scoped"
    return cache[code]


def _visible_props(obj: ObjectType) -> list[dict[str, Any]]:
    return [
        {
            "api": p.api_name,
            "name": p.display_name,
            "type": p.data_type,
            **({"unit": p.unit} if p.unit else {}),
            "pk": p.is_pk,
            "title": p.is_title,
            "dimension": p.is_dimension,
            "filterable": p.filterable,
            "sortable": p.sortable,
        }
        for p in obj.properties
        if not p.is_sensitive and p.visibility != "hidden"
    ]


async def _objects(session, user, access, readable_only) -> tuple[list[dict], dict[str, ObjectType]]:
    rows = list(
        await session.scalars(
            select(ObjectType)
            .where(ObjectType.status == ObjectStatus.published)
            .order_by(ObjectType.seq, ObjectType.id)
        )
    )
    out = []
    for o in rows:
        row_access = await _row_access(user, o.code, access)
        if readable_only and row_access == "none":
            continue
        out.append(
            {
                "id": o.code,
                "api": o.api_name,
                "name": o.display_name,
                "group": o.obj_group,
                "description": o.description or "",
                "rowAccess": row_access,
                "properties": _visible_props(o),
            }
        )
    return out, {o.code: o for o in rows}


async def _metrics(session, user) -> list[dict]:
    rows = list(
        await session.scalars(
            select(Metric).where(Metric.status == MetricStatus.published).order_by(Metric.seq, Metric.id)
        )
    )
    ready: dict[str, dict] = {}
    codes = [m.code for m in rows]
    for i in range(0, len(codes), READINESS_BATCH_MAX):
        batch = await metrics_readiness(session, user, codes[i : i + READINESS_BATCH_MAX])
        ready.update({item["id"]: item for item in batch["items"]})
    return [
        {
            "id": m.code,
            "api": m.api_name,
            "name": m.display_name,
            "group": m.metric_group,
            "unit": m.unit,
            "version": m.version,
            "dims": list(m.dims or []),
            "dimensions": list(ready.get(m.code, {}).get("dimensions") or []),
            "hasTimeField": bool(ready.get(m.code, {}).get("hasTimeField")),
            "query": {"method": "POST", "path": api_prefix("qa") + f"/metrics/{m.code}/query",
                      "scopes": ["meta:read", "objects:read"]},
            "trialReady": bool(ready.get(m.code, {}).get("ready")),
            **({"inputCapture": ready[m.code]["inputCapture"]} if ready.get(m.code, {}).get("inputCapture") else {}),
            "issues": list(ready.get(m.code, {}).get("issues") or []),
        }
        for m in rows
    ]


ENUM_MAX = 32


def literal_annotation_values(annotation: str) -> list | None:
    """函数入参注解 Literal["a", "b"] / typing.Literal[1, 2] → 取值列表。

    其他注解、超过 32 个取值或含非字面量 → None（不猜）。"""
    if not isinstance(annotation, str) or "Literal" not in annotation or len(annotation) > 4096:
        return None
    try:
        node = ast.parse(annotation, mode="eval").body
    except SyntaxError:
        return None
    if not isinstance(node, ast.Subscript):
        return None
    head = node.value
    if not (
        (isinstance(head, ast.Name) and head.id == "Literal")
        or (isinstance(head, ast.Attribute) and head.attr == "Literal" and isinstance(head.value, ast.Name))
    ):
        return None
    items = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
    if not 1 <= len(items) <= ENUM_MAX:
        return None
    values = []
    for item in items:
        if not isinstance(item, ast.Constant) or not isinstance(item.value, str | int | bool):
            return None
        values.append(item.value)
    return values


def _action_param(p) -> dict:
    out = {"api": p.api, "name": p.name, "type": p.type, "required": p.required}
    # 与提交校验同一解析：「枚举 / 枚举列表」类型且规则写成 a / b / c 的才算已声明取值（列表 = 元素取值）
    enum = literal_enum_choices(p.rule_text) if p.type in ("枚举", "枚举列表") else None
    if enum is not None:
        out["enum"] = enum
    return out


async def _functions(session) -> list[dict]:
    from app.modules.functions.models import FnVersion
    from app.modules.functions.runtime import definition
    from app.modules.functions.service import version_order

    fns = list(
        await session.scalars(select(Function).where(Function.status == "published").order_by(Function.name))
    )
    params: dict[int, list[FnParam]] = {}
    versions = {}
    if fns:
        for version in await session.scalars(
            select(FnVersion).where(FnVersion.function_id.in_([f.id for f in fns])).order_by(*version_order())
        ):
            versions.setdefault(version.function_id, version)
        for p in await session.scalars(
            select(FnParam)
            .where(FnParam.function_id.in_([f.id for f in fns]))
            .order_by(FnParam.function_id, FnParam.direction, FnParam.seq)
        ):
            params.setdefault(p.function_id, []).append(p)

    def shape(p: FnParam, required: set[str] | None = None) -> dict:
        enum = literal_annotation_values(p.type)
        return {
            "name": p.name,
            "type": p.type,
            **({"objectType": p.obj_type} if p.obj_type else {}),
            "desc": p.desc,
            **({"required": p.name in required} if required is not None else {}),
            **({"enum": enum} if enum is not None else {}),
        }

    result = []
    for f in fns:
        version = versions.get(f.id)
        snapshot = version.snapshot if version else {}
        required = None
        if (snapshot.get("runtimeMode", "local") == "local"
                and isinstance(snapshot.get("code"), str) and isinstance(snapshot.get("name"), str)):
            try:
                function = definition(snapshot["code"], snapshot["name"])
                required_count = len(function.args.args) - len(function.args.defaults)
                required = {arg.arg for arg in function.args.args[:required_count]}
            except AppError:
                # Legacy signatures without valid source do not advertise guessed requirements.
                required = None
        result.append({
            "id": f.code,
            "name": f.name,
            "title": f.title,
            "runtime": f.runtime,
            "runtimeMode": snapshot.get("runtimeMode", "local"),
            "resourceLabels": (snapshot.get("remote") or {}).get("resourceLabels", []),
            "version": version.ver if version else None,
            "inputSchema": (snapshot.get("remote") or {}).get("inputSchema"),
            "outputSchema": (snapshot.get("remote") or {}).get("outputSchema"),
            "description": f.description,
            "inputs": [shape(p, required) for p in params.get(f.id, []) if p.direction == "in"],
            "outputs": [shape(p) for p in params.get(f.id, []) if p.direction == "out"],
            "machine": _function_machine(f.code, snapshot.get("runtimeMode", "local")) if version else {},
        })
    return result


def _function_machine(code, mode):
    prefix = api_prefix("ontology")
    scope = "functions:invoke"
    if mode != "remote_job":
        return {"invoke": {"method": "POST", "path": f"{prefix}/machine/functions/{code}:invoke", "scope": scope}}
    return {
        "submit": {"method": "POST", "path": f"{prefix}/functions/{code}/jobs", "scope": scope,
                   "idempotencyHeader": "Idempotency-Key"},
        "status": {"method": "GET", "path": f"{prefix}/function-jobs/{{jobId}}", "scope": scope},
        "query": {"method": "POST", "path": f"{prefix}/function-jobs/{{jobId}}:query", "scope": scope},
        "cancel": {"method": "POST", "path": f"{prefix}/function-jobs/{{jobId}}:cancel", "scope": scope},
    }


def _machine(code: str, key_context) -> dict:
    prefix = api_prefix("ontology")
    out: dict[str, Any] = {
        "execute": {
            "method": "POST",
            "path": f"{prefix}/machine/actions/{code}:execute",
            "scope": "actions:execute",
            "idempotencyHeader": "Idempotency-Key",
        },
        "run": {
            "method": "GET",
            "path": f"{prefix}/machine/action-runs/{{runId}}",
            "scope": "actions:execute",
        },
    }
    if key_context is not None:  # API 密钥调用：提示这把密钥能不能直接执行
        allow = key_context.action_types
        out["keyAllowed"] = "actions:execute" in key_context.scopes and (allow is None or code in allow)
    return out


async def _actions(session, user, objects, access, key_context) -> list[dict]:
    rows = [
        a
        for a in await session.scalars(
            select(ActionType)
            .where(
                ActionType.status.in_([TypeStatus.published, TypeStatus.changing]),
                ActionType.retired_release_id.is_(None),
            )
            .order_by(ActionType.code)
        )
        if a.target_kind or a.target_api
    ]
    stored = await action_policy.version_policies(session, [(a.id, a.version) for a in rows if a.version])
    out = []
    for a in rows:
        obj = objects.get(a.target_kind or "")
        out.append(
            {
                "id": a.code,
                "api": a.api,
                "name": a.name,
                "group": a.grp,
                "version": a.version,
                "status": a.status.value,
                "object": a.target_kind,
                "objectApi": a.target_api or (obj.api_name if obj else ""),
                "rowAccess": await _row_access(user, a.target_kind, access),
                "params": [_action_param(p) for p in a.params],
                "external": a.system.name if a.system is not None else None,
                **({"httpLifecycle": a.http_mapping["lifecycle"]}
                   if isinstance(a.http_mapping, dict) and isinstance(a.http_mapping.get("lifecycle"), dict) else {}),
                "policy": action_policy.stored(stored.get(a.id)).dump(),
                "machine": _machine(a.code, key_context),
            }
        )
    return out


async def _rules(session, user, access) -> list[dict]:
    rows = list(
        await session.scalars(
            select(Rule)
            .where(Rule.status.in_([RuleStatus.published, RuleStatus.changing]), Rule.version.is_not(None))
            .order_by(Rule.code)
        )
    )
    action_codes: dict[int, str] = {}
    ids = {r.action_type_id for r in rows if r.action_type_id}
    if ids:
        action_codes = dict(
            (
                await session.execute(select(ActionType.id, ActionType.code).where(ActionType.id.in_(ids)))
            ).all()
        )
    return [
        {
            "id": r.code,
            "name": r.name,
            "desc": r.desc,
            "version": r.version,
            "status": r.status.value,
            "object": r.obj_kind,
            "rowAccess": await _row_access(user, r.obj_kind, access),
            "level": getattr(r.level, "value", r.level),
            "output": r.output.value,
            "trigger": (r.trigger or {}).get("kind"),
            "actionType": action_codes.get(r.action_type_id) if r.action_type_id else None,
        }
        for r in rows
    ]


def _ingest(et: EventType, key_context) -> dict:
    # 事件接收挂在 /internal/v1（app/api.py），不在本体前缀下；HTTP 入站只收已发布且来源为外部的类型
    # （event/ingress.py receive：非外部 → 403 EVENT_SOURCE_NOT_EXTERNAL）。复用 palantir-t4 的
    # machine.tools.INGESTIBLE（=「与入站一致：只接受外部来源」）；tools 顶层导入本模块，故函数内导入防循环。
    from app.modules.machine.tools import INGESTIBLE

    out: dict[str, Any] = {
        "method": "POST",
        "path": "/internal/v1/events",
        "scope": "events:ingest",
        "eventType": et.code,
        "accepting": et.status == TypeStatus.published and et.source in INGESTIBLE,
    }
    if key_context is not None:
        allow = getattr(key_context, "event_types", None)
        out["keyAllowed"] = "events:ingest" in key_context.scopes and (
            allow is None or et.code in allow or et.api in allow
        )
    return out


async def _events(session, user, access, key_context) -> list[dict]:
    rows = list(
        await session.scalars(
            select(EventType)
            .options(lazyload(EventType.subscribers))  # 订阅方含路由信息，目录不读也不预加载
            .where(
                EventType.status.in_([TypeStatus.published, TypeStatus.changing]),
                EventType.retired_release_id.is_(None),
            )
            .order_by(EventType.code)
        )
    )
    return [
        {
            "id": e.code,
            "api": e.api,
            "name": e.name,
            "version": e.version,
            "status": e.status.value,
            "source": e.source.value,
            "object": e.obj_kind,
            "objectApi": e.object_api,
            "rowAccess": await _row_access(user, e.obj_kind, access),
            "ruleId": e.rule_code,
            "description": e.description,
            "payload": [
                {"api": f.api, "name": f.name, "type": f.type, "required": f.required, "desc": f.description,
                 **({"schema": f.schema} if f.schema is not None else {})}
                for f in e.payload
            ],
            "ingest": _ingest(e, key_context),
        }
        for e in rows
    ]


async def capabilities(
    session,
    user: CurrentUser,
    request: Request | None = None,
    *,
    ver: str | None = None,
    readable_only: bool = False,
) -> dict[str, Any]:
    if ver:
        raise AppError(
            "能力目录只提供当前版本", code="VALIDATION_FAILED", status_code=422, details={"ver": ver}
        )
    allowed = {name: _can_view(user, page) for name, page in SECTIONS}
    if not any(allowed.values()):
        raise Forbidden("没有任何能力目录分节的查看权限", details={"pages": [p for _, p in SECTIONS]})
    key_context = getattr(request.state, "api_key", None) if request is not None else None
    access: dict[str, str] = {}
    out: dict[str, Any] = {"notes": NOTES, "omitted": []}
    objects: dict[str, ObjectType] = {}
    if allowed["objects"]:
        out["objects"], objects = await _objects(session, user, access, readable_only)
    if allowed["metrics"]:
        out["metrics"] = await _metrics(session, user)
    if allowed["functions"]:
        out["functions"] = await _functions(session)
    if allowed["actions"]:
        out["actions"] = await _actions(session, user, objects, access, key_context)
    if allowed["rules"]:
        out["rules"] = await _rules(session, user, access)
    if allowed["events"]:
        out["events"] = await _events(session, user, access, key_context)
    out["omitted"] = [
        {"section": name, "page": page, "reason": "NO_PERMISSION"}
        for name, page in SECTIONS
        if not allowed[name]
    ]
    from app.modules.governance.catalog import filter_catalog
    out = await filter_catalog(session, user, out)
    if allowed["interfaces"]:
        await _interface_catalog(session, out)
    return out


async def _interface_catalog(session, out: dict) -> None:
    """Derive interface discovery from already authorized concrete objects and properties."""
    from app.common.ontology import require_ontology_id
    from app.modules.interfaces.models import ObjectInterface, SharedProperty
    from app.modules.interfaces.service import canonical_type, shared_property_detail

    oid = require_ontology_id(session)
    shared = {row.code: row for row in await session.scalars(
        select(SharedProperty).where(SharedProperty.ontology_id == oid).order_by(SharedProperty.code))}
    out["sharedProperties"] = [shared_property_detail(row) for row in shared.values()]
    out["interfaces"] = []
    objects = {obj["id"]: obj for obj in out.get("objects", [])}
    for obj in objects.values():
        obj["interfaces"] = []
    from app.modules.interfaces.inheritance import graph, slots as inherited_slots, members as inherited_members
    definitions = await graph(session)
    for row in await session.scalars(select(ObjectInterface).where(
            ObjectInterface.ontology_id == oid).order_by(ObjectInterface.code)):
        resolved = []
        for slot in inherited_slots(row.code, definitions):
            prop = shared.get(slot.get("propertyId"))
            if prop is not None:
                resolved.append({"id": prop.code, "name": prop.name, "type": canonical_type(prop.type),
                                 "unit": prop.unit or "", "description": prop.description or "",
                                 "required": bool(slot.get("required"))})
        members = []
        required = {prop["id"] for prop in resolved if prop["required"]}
        slots = {prop["id"] for prop in resolved}
        for member in inherited_members(row.code, definitions):
            obj = objects.get(member.get("objectType"))
            if obj is None:
                continue
            visible = {prop["api"] for prop in obj["properties"]}
            mapping = {key: value for key, value in (member.get("mapping") or {}).items()
                       if key in slots and value in visible}
            if not required.issubset(mapping):
                continue
            members.append({"objectType": obj["id"], "name": obj["name"], "mapping": mapping,
                            "rowAccess": obj.get("rowAccess")})
            obj["interfaces"].append({"id": row.code, "mapping": mapping})
        out["interfaces"].append({"id": row.code, "name": row.name, "description": row.description or "",
                                  "lockVersion": row.lock_version, "parents": row.parents or [], "properties": resolved,
                                  "implementations": members,
                                  "query": {"method": "POST", "path": api_prefix("qa") + f"/interfaces/{row.code}/search",
                                            "scope": "objects:read"}})

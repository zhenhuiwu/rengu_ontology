"""问数里用到的动态层能力（全部进程内调用动态的服务，不读动态的表）：

- 单对象动态摘要：问题只点名一个对象实例时，取 `GET /object-types/{id}/objects/{objId}/dynamic-summary`
  同一个服务（`ObjectDynamicSummary`），进 prompt、回答（`answer.dynamicSummary`）和 W7 citations。
  门槛同告警引用：对象读取权限（object-search / object-detail，同该接口入口）；各段权限由动态服务按段判；
  API 密钥调用另由 mcp_tools 按 dynamic:read 兜底去掉。读失败 → 不带。
- 多对象动态摘要：问题点名了多个对象实例，或表格结果里出现了多个对象实例（code 列取值）时，逐个取同一个
  服务的摘要（最多 MULTI_SCAN 个），只留有未关闭告警的、按未关闭告警数倒序取前 MULTI_TOP 个，
  进 prompt / 回答（`answer.dynamicSummaries`）/ citations。门槛同单对象。
- 决策评估：问题是“某告警 / 某对象该怎么处理”或模型给出动作意图时，走 `POST /decisions:evaluate`
  同一个服务（`DecisionService.evaluate`），确认卡上列排序后的建议；caller 带 AI 会话 / 轮次，动态侧写
  decision_log。只建议、不暂存、不执行。读失败 / 没有建议 → 退回能力目录（capabilities）那条路。
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

SUMMARY_LIMIT = 5
MULTI_SCAN = 10  # 多对象：最多取这么多个对象的摘要
MULTI_TOP = 3  # 多对象：回答里列有告警的前几个
DECISION_LIMIT = 5
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{2,63}")
_EXPLICIT_ID = re.compile(r"(?<![A-Za-z0-9_])(?:编号|标识|ID)\s*(?:为|是)?\s*[:：#=]?\s*[\"'“]?([A-Za-z0-9][A-Za-z0-9_\-]{0,63})(?![A-Za-z0-9_\-])", re.I)


def identity_tokens(question):
    # Short numeric keys need an identity cue; arbitrary parameter numbers are not targets.
    return list(dict.fromkeys([*_EXPLICIT_ID.findall(question), *_TOKEN.findall(question)]))
# “该怎么处理”类说法：通用词，不含任何业务动作名
_ADVICE_WORDS = (
    "怎么处理",
    "如何处理",
    "怎么办",
    "处理建议",
    "建议",
    "该做什么",
    "下一步",
    "要做什么",
    "需要做什么",
    "应该做",
    "怎么应对",
    "如何应对",
    "what should",
    "recommend",
    "suggest",
    "next step",
)


def wants_advice(question: str) -> bool:
    q = question.lower()
    return any(w in q for w in _ADVICE_WORDS)


def _key(request: Any) -> Any:
    return getattr(getattr(request, "state", None), "api_key", None)


def key_scopes(request: Any) -> tuple[str, ...] | None:
    key = _key(request)
    return tuple(key.scopes) if key is not None else None


# ---------------------------------------------------------------- 单对象


async def single_object(
    session: AsyncSession, question: str, names: dict[str, list[str]], user: Any
) -> dict[str, str] | None:
    """问题只点名一个对象实例 → {kind, id, label}；点名多个 / 一个都没有 / 读失败 → None。"""
    objs = await named_objects(session, question, names, user)
    return objs[0] if len(objs) == 1 else None


async def named_objects(
    session: AsyncSession, question: str, names: dict[str, list[str]], user: Any
) -> list[dict[str, str]]:
    """问题点名的对象实例 [{kind, id, label}]（最多 MULTI_SCAN 个）；读失败 → []。"""
    try:
        async with session.begin_nested():
            return await _named_objects(session, question, names, user)
    except Exception:
        return []


def _gov(session: AsyncSession) -> dict[str, Any]:
    from app.common.ontology import require_ontology_id
    from app.common.sql_guard import governed_tables

    oid = require_ontology_id(session)
    return {
        g.table.name: g
        for g in governed_tables(oid, session).values()
        if not getattr(g, "inherit", False) and getattr(g, 'storage_kind', 'local') != 'elasticsearch'
    }


def _label_col(t: Any, public: list[str], title: str | None = None) -> Any:
    return next((t.c[key] for key in ("name", title, "code") if key and key in public), t.c["__id"])


async def _identity_access(session, user, bound, *, filter_keys):
    from app.modules.qa.explore_api import _governance_access
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity
    from app.core.errors import AppError

    await _governance_access(session, user, bound)
    primary = [key for key in bound.out if bound.cols[key].compare(bound.id_col)]
    title = next((key for key in ("name", bound.title, "code") if key and key in bound.out), None)
    keys = set(primary + ([title] if title else []) + list(filter_keys))
    decisions = await enforce(session, user, [identity("property", bound.code, k) for k in keys], "read")
    if any(d["mask"] != "none" for d in decisions.values()):
        raise AppError("脱敏对象标识不能用于问数目标解析", code="GOVERNANCE_MASK_REQUIRED", status_code=403)
    await enforce(session, user, [identity("property", bound.code, k) for k in filter_keys],
                  "filter", unmasked=True)


def action_target_source(question, target, *, filled_inputs=None):
    """Literal provenance only; AI chooses meaning, and the card still requires review."""
    if (not isinstance(question, str) or not isinstance(target, dict)
            or set(target) != {"by", "value", "quote"} or target["by"] not in ("id", "name")
            or any(not isinstance(target[k], str) or not target[k] or "\x00" in target[k]
                   for k in ("value", "quote"))):
        return False
    value, quote = target["value"], target["quote"]
    if (value != value.strip() or len(value) > (64 if target["by"] == "id" else 200)
            or len(quote) > 500 or quote not in question):
        return False
    supplemented = {
        item["value"].strip()
        for item in (filled_inputs or [])
        if isinstance(item, dict)
        and isinstance(item.get("value"), str)
        and item["value"].strip()
    }

    # Reject a bare value and punctuation-only context without guessing identity cue words.
    def identifier(char):
        return char.isascii() and (char.isalnum() or char in "_-")

    offset = question.find(quote)
    while offset >= 0:
        line_start = question.rfind("\n", 0, offset) + 1
        line_end = question.find("\n", offset + len(quote))
        if line_end < 0:
            line_end = len(question)
        line = question[line_start:line_end]
        exact_supplement = (
            bool(supplemented)
            and line_start > 0
            and line.startswith("用户补充：")
            and line[5:].strip() == quote
            and quote in supplemented
        )
        start = quote.find(value)
        while start >= 0:
            end = start + len(value)
            absolute = offset + start
            left = absolute > 0 and identifier(value[0]) and identifier(question[absolute - 1])
            right = absolute + len(value) < len(question) and identifier(value[-1]) and identifier(question[absolute + len(value)])
            context = quote[:start] + quote[end:]
            if not left and not right and (sum(c.isalpha() for c in context) >= 2 or exact_supplement):
                return True
            start = quote.find(value, start + 1)
        offset = question.find(quote, offset + 1)
    return False


async def resolve_action_target(session, user, question, proposal, catalog, *, filled_inputs=None):
    """Resolve one AI-selected target through the same governed, scoped object reader."""
    from copy import deepcopy
    from app.common.ontology import require_ontology_id
    from app.core.errors import AppError
    from app.modules.qa.explore_api import _bind
    from app.modules.qa.object_source import check_object_read

    problem = "请明确当前动作的单一目标及原句依据；目标须可读取且唯一。未暂存或执行。"
    if (not isinstance(proposal, dict) or not isinstance(catalog, list)
            or "objId" in proposal or "objLabel" in proposal
            or not action_target_source(question, proposal.get("target"), filled_inputs=filled_inputs)):
        return None, problem
    actions = [a for a in catalog if isinstance(a, dict) and a.get("id") == proposal.get("type")]
    if (len(actions) != 1 or not isinstance(proposal.get("typeVersion"), str)
            or not proposal["typeVersion"] or actions[0].get("version") != proposal["typeVersion"]
            or not isinstance(proposal.get("objKind"), str) or not proposal["objKind"]
            or actions[0].get("targetKind") != proposal["objKind"]):
        return None, "动作版本或目标类型与当前能力目录不一致，请重新确认。未暂存或执行。"
    target = proposal["target"]
    try:
        if require_ontology_id(session) != getattr(user, "ontology_id", None):
            return None, problem
        check_object_read(user)
        async with session.begin_nested():
            _, bound = await _bind(session, proposal["objKind"], allow_dm=True)
            if bound is None or bound.code != proposal["objKind"]:
                return None, problem
            if getattr(getattr(bound, 'source', None), 'is_elasticsearch', False):
                return None, 'Elasticsearch 原生对象目前只支持读取与统计，尚不支持安全解析动作写回目标。未暂存或执行。'
            primary = [key for key in bound.out if bound.cols[key].compare(bound.id_col)]
            names = [key for key in ("name", bound.title) if key and key in bound.out and key not in primary]
            keys = primary if target["by"] == "id" else names[:1]
            if not keys:
                return None, problem
            await _identity_access(session, user, bound, filter_keys=keys)
            visible = (await bound.stmt(user)).subquery()
            identity = visible.c["__id"] if target["by"] == "id" else visible.c[keys[0]]
            value = bound.id_value(target["value"]) if target["by"] == "id" else target["value"]
            stmt = sa.select(visible.c["__id"], _label_col(visible, bound.out, bound.title), identity).where(identity == value).limit(2)
            async with bound.read(session) as reader:
                rows = (await reader.execute(stmt)).all()
            if len(rows) != 1 or rows[0][0] is None:
                return None, problem
            # Never silently normalize a numeric substring, case-folded name or padded identity.
            if target["by"] == "id" and str(rows[0][0]) != target["value"]:
                return None, problem
            if target["by"] == "name" and rows[0][2] != target["value"]:
                return None, problem
            resolved = deepcopy(proposal)
            resolved.update(objId=str(rows[0][0]), objLabel=str(rows[0][1] or rows[0][0]))
            return resolved, None
    except AppError:
        return None, problem
    except Exception:
        return None, "当前无法安全读取动作目标，请稍后重新确认。未暂存或执行。"


async def _codes_in(
    session: AsyncSession, values: list[str], user: Any, *, type_labels: dict[str, str] | None = None,
) -> dict[tuple[str, str], str]:
    """Resolve visible primary identities and public legacy codes through object-search bindings."""
    found: dict[tuple[str, str], str] = {}
    if not values:
        return found
    from app.common.sql_guard import ensure_governed_tables

    await ensure_governed_tables(session)
    from app.modules.qa.explore_api import _bind

    for g in _gov(session).values():
        definition, bound = await _bind(session, g.object_type)
        if bound is None:
            continue
        if type_labels is not None:
            type_labels[g.object_type] = getattr(definition, "display_name", "")
        await _identity_access(session, user, bound, filter_keys=[k for k in bound.out
                              if bound.cols[k].compare(bound.id_col) or k == "code"])
        title = (session.info.get("title_columns") or {}).get(g.object_type)
        visible = (await bound.stmt(user)).subquery()
        columns = [visible.c["__id"]]
        if "code" in bound.out:
            columns.append(visible.c.code)
        async with bound.read(session) as reader:
            rows = await reader.execute(
                sa.select(visible.c["__id"], _label_col(visible, bound.out, title))
                .where(sa.or_(*(sa.cast(c, sa.String).in_(values) for c in columns))).limit(MULTI_SCAN)
            )
        for code, label in rows:
            found[(g.object_type, str(code))] = str(label or code)
        if len(found) >= MULTI_SCAN:
            break
    return found


def _as_list(found: dict[tuple[str, str], str], type_labels=None) -> list[dict[str, str]]:
    return [{"kind": k, "id": c, "label": label,
             **({"typeLabel": type_labels[k]} if type_labels and type_labels.get(k) else {})}
            for (k, c), label in list(found.items())[:MULTI_SCAN]]


async def _named_objects(
    session: AsyncSession, question: str, names: dict[str, list[str]], user: Any
) -> list[dict[str, str]]:
    """两种点名（都从数据推，不写死）：问题里出现某张可问表 code 列的取值；或出现名称列的完整取值
    （去掉通用后缀也算，如“张江”对“张江店”），且该名称只对应一个 code。
    """
    from app.modules.qa.chain import _strip_suffix, name_suffix

    q = re.sub(r"\s", "", question)
    tokens = identity_tokens(question)[:10]
    type_labels: dict[str, str] = {}
    found = await _codes_in(session, tokens, user, type_labels=type_labels)
    from app.common.sql_guard import ensure_governed_tables

    await ensure_governed_tables(session)
    from app.modules.qa.explore_api import _bind

    for name, g in _gov(session).items():
        vals = names.get(name) or []
        suffix = name_suffix(vals)
        hits = [
            v for v in vals if v and (v in q or (len(core := _strip_suffix(v, suffix)) >= 2 and core in q))
        ]
        # 名字互相包含时（“张江店”与“张江二店”）只认最长的那个
        hits = [v for v in hits if not any(v != w and v in w for w in hits)]
        if not hits:
            continue
        definition, bound = await _bind(session, g.object_type)
        if bound is None:
            continue
        type_labels[g.object_type] = getattr(definition, "display_name", "")
        await _identity_access(session, user, bound, filter_keys=[k for k in ("name", bound.title, "code")
                              if k and k in bound.out])
        title = (session.info.get("title_columns") or {}).get(g.object_type)
        visible = (await bound.stmt(user)).subquery()
        for hit in hits[:MULTI_SCAN]:
            async with bound.read(session) as reader:
                rows = (await reader.execute(
                    sa.select(visible.c["__id"]).where(_label_col(visible, bound.out, title) == hit).limit(2)
                )).all()
            if len(rows) == 1:
                found[(g.object_type, str(rows[0][0]))] = hit
        if len(found) >= MULTI_SCAN:
            break
    return _as_list(found, type_labels)


async def result_objects(session: AsyncSession, rows: list[Any], user: Any) -> list[dict[str, str]]:
    """表格结果里出现的对象实例（文本单元格是某张可问表的 code 取值）；读失败 → []。"""
    vals = list(
        dict.fromkeys(
            str(v)
            for r in rows
            for v in (r if isinstance(r, list | tuple) else ())
            if isinstance(v, str) and v
        )
    )[:200]
    try:
        async with session.begin_nested():
            return _as_list(await _codes_in(session, vals, user))
    except Exception:
        return []


async def object_summary(
    session: AsyncSession, user: Any, obj: dict[str, str] | None, request: Any = None
) -> dict[str, Any] | None:
    """动态摘要（同 dynamic-summary 接口的服务）；没有对象读取权限 / 不可见 / 读失败 → None。"""
    if not obj:
        return None
    from app.core.errors import AppError
    from app.modules.dynamic.catalog import get_list_catalog
    from app.modules.dynamic.summary import ObjectDynamicSummary
    from app.modules.qa.object_source import check_object_read

    try:
        check_object_read(user)
    except AppError:
        return None
    try:
        async with session.begin_nested():  # savepoint：读失败不弄坏请求事务
            svc = ObjectDynamicSummary(
                session, user, await get_list_catalog(session), None, api_scopes=key_scopes(request)
            )
            raw = await svc.get(obj["kind"], obj["id"], limit=SUMMARY_LIMIT)
    except Exception:
        return None
    return brief(raw)


async def objects_summary(
    session: AsyncSession, user: Any, objs: list[dict[str, str]], request: Any = None
) -> list[dict[str, Any]]:
    """多个对象的动态摘要：只留有未关闭告警的，按未关闭告警数倒序取前 MULTI_TOP 个。"""
    if len(objs) < 2:
        return []
    from app.core.errors import AppError
    from app.modules.qa.object_source import check_object_read

    try:
        check_object_read(user)
    except AppError:
        return []
    out = []
    for obj in objs[:MULTI_SCAN]:
        s = await object_summary(session, user, obj, request)  # 不可见 / 读失败 → None，跳过
        if s and s["alerts"].get("available") and (s["alerts"].get("openCount") or 0) > 0:
            out.append(s)
    out.sort(key=lambda s: -(s["alerts"].get("openCount") or 0))
    return out[:MULTI_TOP]


def multi_text(items: list[dict[str, Any]]) -> str:
    if not items:
        return ""
    parts = [
        f"{s.get('objLabel') or s.get('id')}（{s.get('objKindLabel') or s.get('objKind')}）"
        f"未关闭告警 {s['alerts'].get('openCount') or 0} 条"
        for s in items
    ]
    return "动态提示：" + "；".join(parts)


def multi_lines(items: list[dict[str, Any]]) -> list[str]:
    out = []
    for s in items:
        out.extend(summary_lines(s))
    return out


def _section(raw: dict[str, Any] | None, keys: tuple[str, ...]) -> dict[str, Any]:
    raw = raw or {}
    if not raw.get("available"):
        return {"available": False, "reason": raw.get("reason") or "unavailable"}
    return {"available": True, **{k: raw.get(k) for k in keys if k in raw}}


def brief(raw: dict[str, Any]) -> dict[str, Any]:
    """回答里带的精简摘要（明细到对象详情 / 接口看）。"""
    life = raw.get("lifecycle") or {}
    lifecycle = _section(life, ("defined", "changeTotal", "illegalTotal"))
    if lifecycle["available"]:
        lifecycle["state"] = (life.get("current") or {}).get("state")
    latest = [
        {k: a.get(k) for k in ("id", "ruleId", "level", "status", "triggeredAt") if k in a}
        for a in ((raw.get("alerts") or {}).get("latest") or [])[:3]
    ]
    alerts = _section(raw.get("alerts"), ("openCount", "byStatus"))
    if alerts["available"]:
        alerts["latest"] = latest
    return {
        "objKind": raw.get("objKind"),
        "objKindLabel": raw.get("objKindLabel"),
        "id": raw.get("id"),
        "objLabel": raw.get("objLabel"),
        "alerts": alerts,
        "ruleHits": _section(raw.get("ruleHits"), ("total",)),
        "lifecycle": lifecycle,
        "actionRuns": _section(raw.get("actionRuns"), ("total", "statusCounts")),
    }


def summary_text(s: dict[str, Any] | None) -> str:
    """一句话动态摘要（只写有权限的段）。"""
    if not s:
        return ""
    parts = []
    if s["alerts"].get("available"):
        parts.append(f"未关闭告警 {s['alerts'].get('openCount') or 0} 条")
    if s["ruleHits"].get("available"):
        parts.append(f"规则命中 {s['ruleHits'].get('total') or 0} 次")
    life = s["lifecycle"]
    if life.get("available") and life.get("defined") and life.get("state"):
        parts.append(f"生命周期「{life['state']}」")
    if s["actionRuns"].get("available"):
        parts.append(f"相关动作 {s['actionRuns'].get('total') or 0} 条")
    if not parts:
        return ""
    return (
        f"{s.get('objLabel') or s.get('id')}（{s.get('objKindLabel') or s.get('objKind')}）动态："
        + "，".join(parts)
    )


def summary_lines(s: dict[str, Any] | None) -> list[str]:
    if not s or not (text := summary_text(s)):
        return []
    out = [f"- {text}"]
    for a in s["alerts"].get("latest") or []:
        out.append(f"- 告警 {a.get('id')} [{a.get('level')}] 规则 {a.get('ruleId')}，{a.get('status')}")
    return out


# ---------------------------------------------------------------- 决策评估


def has_type(decision: dict[str, Any] | None, type_id: str | None) -> bool:
    return bool(decision) and any(
        (r.get("actionType") or {}).get("id") == type_id for r in decision.get("recommendations") or []
    )


def decision_target(
    question: str,
    alerts: list[dict[str, Any]],
    obj: dict[str, str] | None,
    proposal: dict[str, Any] | None = None,
) -> dict[str, str] | None:
    """评估对象：问题点名的告警 > 唯一一条相关告警 > 动作意图里的目标对象 > 问题点名的唯一对象。"""
    q = question.lower()
    named = [a for a in alerts if a.get("id") and str(a["id"]).lower() in q]
    explicit = proposal if proposal and proposal.get("objKind") and proposal.get("objId") else None
    if explicit:
        matching = [a for a in named if a.get("objKind") == explicit["objKind"] and a.get("objId") == explicit["objId"]]
        return {"alertId": matching[0]["id"]} if len(matching) == 1 else {"objectTypeId": explicit["objKind"], "objectId": explicit["objId"]}
    if len(named) == 1:
        return {"alertId": named[0]["id"]}
    if obj:
        mine = [a for a in alerts if a.get("objKind") == obj["kind"] and a.get("objId") == obj["id"]]
        if len(mine) == 1:
            return {"alertId": mine[0]["id"]}
    elif len(alerts) == 1:
        return {"alertId": alerts[0]["id"]}
    if proposal and proposal.get("objKind") and proposal.get("objId"):
        return {"objectTypeId": proposal["objKind"], "objectId": proposal["objId"]}
    if obj:
        return {"objectTypeId": obj["kind"], "objectId": obj["id"]}
    return None


async def evaluate(
    session: AsyncSession,
    user: Any,
    target: dict[str, str] | None,
    caller: dict[str, Any] | None,
    request: Any = None,
    trace: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """同 `POST /decisions:evaluate`（门槛同该接口：alerts 查看；密钥另需 dynamic:read）。

    caller = {aiSessionId, aiRoundId, agent}：动态侧据此把 caller_kind 记成 ai。
    试运行：人工会话照跑；密钥没有 actions:dry-run 时传 dryRun=false（接口对这种密钥会 403）。
    没有建议 / 读失败 → None（调用方退回能力目录）。
    """
    if not target:
        if trace is not None:
            trace["decisionStatus"] = "no_target"
        return None
    from app.common.auth import check_func
    from app.core.errors import AppError
    from app.modules.dynamic.catalog import get_catalog
    from app.modules.dynamic.decisions import DRY_RUN_SCOPE, DecisionEvaluateIn, DecisionService

    scopes = key_scopes(request)
    if scopes is not None and "dynamic:read" not in scopes:
        if trace is not None:
            trace["decisionStatus"] = "scope_unavailable"
        return None
    try:
        check_func(user, "alerts", "view")
    except AppError:
        if trace is not None:
            trace["decisionStatus"] = "permission_unavailable"
        return None
    body = DecisionEvaluateIn.model_validate(
        {
            **target,
            "caller": {"agent": "qa", **{k: v for k, v in (caller or {}).items() if v}},
            "dryRun": scopes is None or DRY_RUN_SCOPE in scopes,
            "limit": DECISION_LIMIT,
        }
    )
    req = request if request is not None else SimpleNamespace(state=SimpleNamespace(api_key=None))
    try:
        async with (
            session.begin_nested()
        ):  # savepoint：评估失败不弄坏请求事务；成功则 decision_log 随轮次提交
            out = await DecisionService(session, user, await get_catalog(session, user), None, req).evaluate(
                body
            )
    except Exception:
        if trace is not None:
            trace["decisionStatus"] = "evaluation_unavailable"
        return None
    if trace is not None:
        trace.update(decisionStatus="recommended" if out.get("recommendations") else "no_recommendations", decisionId=out.get("decisionId"))
    return out if out.get("recommendations") else None


def _positive_action_targets(question, proposal, objects):
    clauses = [re.sub(r"\s+", "", clause)
               for clause in re.split(r"[，,；;。！？!?\n]", question) if clause.strip()]
    if not any("保持不变" in clause and _EXPLICIT_ID.search(clause) for clause in clauses):
        return None, None
    positive, excluded = set(), set()
    conflict = "动作目标存在歧义或相互矛盾，请分别明确唯一执行目标和保持不变的对象"
    for clause in clauses:
        mentions = list(_EXPLICIT_ID.finditer(clause))
        if not mentions:
            header = r"(?:请)?准备[“\"']?" + re.escape(proposal.get("name") or "") + r"[”\"']?动作"
            if re.fullmatch(header, clause) or re.fullmatch(
                r"(?:请)?(?:只|仅)?(?:先)?(?:生成|展示|显示|准备)(?:确认卡|动作卡)|"
                r"(?:请)?(?:先)?(?:不|不要|勿)(?:自动)?(?:执行|提交)", clause,
            ):
                continue
            return None, conflict
        if len(mentions) != 1:
            return None, conflict
        mention = mentions[0]
        identity = mention.group(1)
        before, after = clause[:mention.start()], clause[mention.end():]
        unchanged = re.fullmatch(r'''[”"']?(?:的(?P<entity>[\w-]+))?保持不变''', after)
        if unchanged and not before:
            entity = unchanged.group("entity")
            labels = [o.get("typeLabel", "") for o in objects if o["id"] == identity]
            if entity and not any(len(entity) >= 2 and label.endswith(entity) for label in labels):
                return None, conflict
            excluded.add(identity)
        elif re.search(r"(?:只|仅)(?:对|为|针对)$", before) and not re.search(
            r"保持不变|禁止|(?:不|不要|不得|别|勿)(?:执行|操作|更新|修改|调整|设置|设为)", clause,
        ):
            positive.add(identity)
        else:
            return None, conflict
    # shortcut: 仅支持独立的整对象保持不变句；字段、代词或复合否定须人工明确。
    if len(positive) != 1 or not excluded or positive & excluded:
        return None, conflict
    if (any(o["id"] not in positive | excluded for o in objects)
            or not any(o["id"] in positive for o in objects)):
        return None, conflict
    return positive, None


def requested_action(question: str, proposal: dict[str, Any], objects: list[dict[str, str]]) -> tuple[dict[str, Any], str | None]:
    """A visible, unambiguous mention wins over a model-selected target; otherwise ask."""
    requested = {**proposal, "params": dict(proposal.get("params") or {})}
    positive, conflict = _positive_action_targets(question, proposal, objects)
    if conflict:
        return requested, conflict
    matches = [o for o in objects if o["id"] in positive] if positive is not None else objects
    if len(matches) > 1 and proposal.get("objKind"):
        # Generic mentions of other kinds (e.g. the equipment model 驱逐舰) are not
        # candidate targets for an action bound to one object kind.
        same_kind = [o for o in matches if o["kind"] == proposal["objKind"]]
        if len(same_kind) == 1:
            matches = same_kind
    if len(matches) > 1:
        return requested, "问题包含多个可见目标对象，请明确本次动作的唯一目标编号"
    if matches:
        obj = matches[0]
        requested.update(objKind=obj["kind"], objId=obj["id"], objLabel=obj["label"])
        # A param extracted from the question as the display name must reach the
        # business system as the object's identity, not the label.
        for key, value in (requested.get("params") or {}).items():
            if isinstance(value, str) and value.strip() == obj["label"]:
                requested["params"][key] = obj["id"]
    elif proposal.get("objKind"):
        identity = str(proposal.get("objId") or "")
        if not identity or identity not in identity_tokens(question):
            return requested, "无法从问题确认唯一授权目标，请用对象名称或编号指明目标后重试"
    return requested, None


def decision_conflict(proposal: dict[str, Any], chosen: dict[str, Any]) -> str | None:
    if any(proposal.get(key) != chosen.get(key) for key in ("type", "objKind", "objId")):
        return "决策建议与本次明确目标不同，请澄清后重新生成；未暂存或执行动作"
    for key, value in (proposal.get("params") or {}).items():
        if key not in chosen.get("params", {}) or json.dumps(value, sort_keys=True, ensure_ascii=False) != json.dumps(chosen["params"][key], sort_keys=True, ensure_ascii=False):
            return "决策预填参数与本次请求参数不同，请澄清后重新生成；未暂存或执行动作"
    return None


def _check_of(rec: dict[str, Any]) -> dict[str, Any]:
    dry = rec.get("dryRun") or {}
    failed = [
        {"name": p.get("name") or p.get("api"), "msg": f"参数「{p.get('name') or p.get('api')}」待填写"}
        for p in rec.get("unfilledParams") or []
    ]
    if dry.get("ran"):
        failed = list(dry.get("failed") or []) + failed
        err = dry.get("error")
        if err:
            failed.append({"name": "试运行", "msg": str(err.get("message") or err.get("code"))[:200]})
        out = {
            "passed": bool(dry.get("passed")) and not failed,
            "checked": dry.get("checked") or 0,
            "failed": failed,
        }
        if dry.get("humanChecks"):  # 外部 Webhook 动作：留给确认人人工核对的条件（不算失败）
            out["humanChecks"] = list(dry["humanChecks"])
        return out
    why = {"no-permission": "没有动作类型查看权限，未试运行", "key-allowlist": "密钥不允许该动作，未试运行"}
    reason = why.get(dry.get("reason"), "未试运行")
    return {"passed": False, "checked": 0, "failed": [*failed, {"name": "试运行", "msg": reason}]}


def _rec_view(rec: dict[str, Any]) -> dict[str, Any]:
    pol = rec.get("policy") or {}
    return {
        "rank": rec.get("rank"),
        "score": rec.get("score"),
        "actionType": rec.get("actionType"),
        "params": rec.get("params") or {},
        "paramSources": rec.get("paramSources") or {},
        "unfilledParams": rec.get("unfilledParams") or [],
        "dryRun": _check_of(rec),
        "policy": {
            "mode": pol.get("mode", "confirm"),
            "aiAllowed": pol.get("callerAllowed", True) is not False,
        },
        "rationale": [r.get("text") for r in rec.get("reasons") or [] if r.get("text")],
        "handoff": rec.get("handoff"),
    }


def decision_choice(
    decision: dict[str, Any], proposal: dict[str, Any] | None = None
) -> tuple[dict[str, Any], int, bool]:
    """主建议：第一名；模型给了动作意图且该动作在候选里时以它为主。

    返回 (动作意图, 候选下标, 是否用模型参数补了决策没填上的参数——补了要重新试运行)。
    模型参数只补待填项，不覆盖规则映射的预填值。
    """
    recs = decision["recommendations"]
    want = (proposal or {}).get("type")
    i = next((n for n, r in enumerate(recs) if (r.get("actionType") or {}).get("id") == want), 0)
    raw = recs[i]
    params = dict(raw.get("params") or {})
    unfilled = {p.get("api") for p in raw.get("unfilledParams") or []}
    if want and want == raw["actionType"]["id"]:
        params |= {
            k: v for k, v in (proposal.get("params") or {}).items() if k in unfilled and v not in (None, "")
        }
    body = (raw.get("handoff") or {}).get("body") or {}
    intent = {
        "type": raw["actionType"]["id"],
        "name": raw["actionType"]["name"],
        "objKind": body.get("objKind") or decision.get("objKind"),
        "objId": body.get("objId") or decision.get("objId"),
        "objLabel": body.get("objLabel"),
        "params": params,
        "reason": "；".join(r.get("text") for r in raw.get("reasons") or [] if r.get("text"))[:200],
    }
    return intent, i, params != (raw.get("params") or {})


def decision_snapshot(
    decision: dict[str, Any], proposal: dict[str, Any] | None = None, check: dict[str, Any] | None = None
) -> dict[str, Any]:
    """决策评估 → 建议动作卡（形状同能力目录那条路的 action 卡，多 `action.decision` 排序候选）。

    `check`：补了参数后重新试运行的结果（`intent.dry_run`）；不给就用决策评估里的试运行结果，
    并把已补的待填项去掉。
    """
    from app.modules.qa.intent import action_snapshot

    recs = [_rec_view(r) for r in decision["recommendations"]]
    intent, i, filled = decision_choice(decision, proposal)
    top = recs[i]
    if check is None:
        check = top["dryRun"]
        if filled:
            done = _names_of(top, set(intent["params"]) - set(top["params"]))
            failed = [f for f in check["failed"] if f.get("name") not in done]
            ran = (decision["recommendations"][i].get("dryRun") or {}).get("passed")
            check = {**check, "failed": failed, "passed": bool(ran) and not failed}
    snap = action_snapshot(intent, check, top["policy"])
    ans = snap["answer"]
    ans["basis"] = {
        "caliber": "决策评估（动态 decisions:evaluate）→ 排序建议；只建议，确认后由动作中心执行",
        "perm": "提交时按动作权限再校验",
    }
    if others := [r for r in recs if r is not top]:
        ans["text"] += (
            "其它候选：" + "、".join(f"{r['rank']}. {r['actionType']['name']}" for r in others) + "。"
        )
    ans["action"]["decision"] = {
        "decisionId": decision.get("decisionId"),
        "alertId": decision.get("alertId"),
        "objKind": decision.get("objKind"),
        "objId": decision.get("objId"),
        "recommendations": recs,
    }
    return snap


def _names_of(rec: dict[str, Any], apis: set[str]) -> set[str]:
    return {p.get("name") or p.get("api") for p in rec["unfilledParams"] if p.get("api") in apis}

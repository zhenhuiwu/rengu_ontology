"""问数接指标层（MetricFlow 导出 + 小白的内置编译器 `app.common.metricflow_engine`）。

题目问的是**可试算的已发布指标**（static `GET /exports/metricflow` 导出的那批）时，模型不写 SQL，
只输出 ```json {"metric": {...}} ```（指标 / 维度 / 过滤 / 时间），这里换成编译器参数，SQL 由编译器生成，
仍交给 sql_guard（`assert_single_select` + `run_guarded`，行级条件照常注入）执行。
编不出来（MetricQueryInvalid、不支持的时间粒度等）→ 回喂一次，退回原来的 SQL 路径。

不改编译器；它缺的能力见 handoff/qa.md（月 / 周粒度、跨模型维度、IN / LIKE 过滤等）。
没有任何业务硬编码：指标、维度、时间维度全部来自导出 JSON。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.common.metricflow_engine import METRIC_TIME, MetricQueryInvalid, metric_time_dimension

OPS = ("=", "<>", "!=", ">=", "<=", ">", "<")
GRAINS = ("day", "none")
MAX_METRICS = 40  # prompt 里最多列多少个指标
TIME_LABEL = "日期"
CALIBER = "指标层（MetricFlow 导出 + 内置编译器生成 SQL）"
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?)?$")

METRIC_GUIDE = (
    "\n5. 问题问的指标在“指标层”里（同一个模型）时，不写 SQL，只输出 "
    '```json {"metric": {"metrics": ["指标名"], "dimensions": ["模型__维度"], '
    '"filters": [{"dimension": "模型__维度", "op": "=", "value": "库里的取值"}], '
    '"time": {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD", "grain": "day 或 none"}}} ```；'
    "名字只能照抄“指标层”里的；end 不含当天（左闭右开）；grain=day 表示按天看趋势，"
    "none 表示整段汇总；不问时间就不写 time。已保存的程序指标按各条目声明的日/周/月、维度和筛选合同执行。"
    "程序指标的dimensions与filters.dimension必须照抄目录中的裸维度id，例如city；时间粒度写入time.grain。"
    "程序维度禁止添加源模型前缀或改写为模型__维度。"
    "普通语义模型无法表达的维度、LIKE或排序需求，需SQL时按查询理解技能返回完整query.sql与query.context JSON；信息不足应澄清。\n"
    '完整新指标问题可在metric内部明确"context":{"mode":"new","sourceTurnId":null}，即使有previous_query或previous_query_plan也不继承旧筛选；'
    '只有在用户确实开始新统计任务时使用。若延续先前筛选或关联，仍须用query/queryPlan的完整context合同，不得以metric入口静默丢掉条件。\n'
)


class MetricPlanInvalid(MetricQueryInvalid):
    """问数这边就能判定编不出的（粒度不支持、时间格式不对）：同 MetricQueryInvalid，走回喂。"""


@dataclass
class MetricPlan:
    metrics: list[str]
    group_by: list[str] = field(default_factory=list)
    where: list[str] = field(default_factory=list)
    labels: dict[str, str] = field(default_factory=dict)  # 输出列名 → 中文标题
    echo: dict[str, Any] = field(default_factory=dict)  # 回答里展示的指标查询（不含 SQL）
    caliber: str = CALIBER
    execution: dict[str, Any] = field(default_factory=dict)


async def metric_layer(session, user) -> dict[str, Any] | None:
    """当前工作空间的指标层导出；没有指标查看权限 / 导出失败 / 没有可试算指标 → None（只走 SQL）。"""
    from app.modules.static.metricflow_export import export_metricflow

    try:
        async with session.begin_nested():  # savepoint：导出失败不弄坏请求事务
            manifest = await export_metricflow(session, user)
    except Exception:
        return None
    return manifest if top_metrics(manifest) else None


def _component(m: dict[str, Any]) -> bool:
    return bool((((m.get("config") or {}).get("meta") or {}).get("rengu") or {}).get("componentOf"))


def top_metrics(manifest: dict[str, Any] | None) -> list[dict[str, Any]]:
    """对外的指标（派生指标的分项 `x__m1` 不列）。"""
    return [m for m in (manifest or {}).get("metrics") or [] if not _component(m)]


def _measure_model(manifest: dict[str, Any]) -> dict[str, str]:
    return {
        meas["name"]: model["name"]
        for model in manifest.get("semantic_models") or []
        for meas in model.get("measures") or []
    }


def metric_model(manifest: dict[str, Any], name: str) -> str | None:
    """指标所在的 semantic model（派生指标取第一个分项的）。"""
    metrics = {m["name"]: m for m in manifest.get("metrics") or []}
    by_measure = _measure_model(manifest)
    m = metrics.get(name)
    if m is None:
        return None
    params = m.get("type_params") or {}
    if m.get("type") == "derived":
        parts = [c.get("name") for c in params.get("metrics") or []]
        return next((metric_model(manifest, p) for p in parts if p), None)
    return by_measure.get(params.get("measure"))


def semantic_lines(manifest: dict[str, Any] | None) -> list[str]:
    """prompt 的“指标层”：按模型列指标（名、中文名、单位）、可分组 / 过滤的维度和默认时间维度。"""
    if not manifest:
        return []
    by_model: dict[str, list[dict[str, Any]]] = {}
    for m in top_metrics(manifest)[:MAX_METRICS]:
        if model := metric_model(manifest, m["name"]):
            by_model.setdefault(model, []).append(m)
    out = []
    for m in top_metrics(manifest)[:MAX_METRICS]:
        if m.get("type") == "program":
            meta = m.get("config", {}).get("meta", {}).get("rengu", {})
            dimensions = "、".join(f"{item['id']}（{item['label']}）" for item in meta.get("dimensions", [])) or "无"
            out.append(f"- 已保存指标 {m['name']}：{m.get('label') or m['name']}；当前口径{meta.get('version')}。"
                       f"使用metric确定性查询，允许的dimensions编号为{dimensions}。"
                       "dimensions与filters.dimension照抄上述裸id，禁止添加源模型前缀。"
                       "这些维度支持filters中相等(=)或属于(in)的真实类型条件。"
                       "时间粒度只写time.grain，支持day/week/month/none，时序须给start/end，整体快照可不写time。"
                       "明确查询旧口径可在metric.versions中按指标名指定版本，如{指标名:v1}。")
    for model in manifest.get("semantic_models") or []:
        ms = by_model.get(model["name"])
        if not ms:
            continue
        out.append(f"### 模型 {model['name']}（{model.get('label') or model['name']}）")
        for m in ms:
            unit = ((m.get("config") or {}).get("meta") or {}).get("rengu", {}).get("unit")
            try:
                time_model, time_dim = metric_time_dimension(manifest, [m["name"]])
                time_hint = f"；time 按 {time_model}__{time_dim} 过滤"
            except MetricQueryInvalid:
                time_hint = "；无唯一时间字段，不支持 time"
            out.append(
                f"- 指标 {m['name']}：{m.get('label') or m['name']}"
                + (f"（{unit}）" if unit else "") + time_hint
            )
        dims = [
            f"{model['name']}__{d['name']}（{d.get('label') or d['name']}"
            + ("，时间" if d.get("type") == "time" else "")
            + "）"
            for d in model.get("dimensions") or []
        ]
        out.append("- 维度：" + ("、".join(dims) if dims else "无"))
    return out


def query_body(obj):
    body = obj.get("metric") if isinstance(obj.get("metric"), dict) else {}
    if set(body) - {"metrics", "dimensions", "filters", "time", "versions", "context"}:
        raise MetricPlanInvalid("指标查询包含未支持的字段，请按目录提供指标、维度、筛选、时间和版本")
    for key in ("metrics", "dimensions"):
        values = body.get(key, [])
        if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
            raise MetricPlanInvalid("指标和维度须为有效名称数组")
    time = body.get("time")
    if time is not None and (not isinstance(time, dict) or set(time) - {"start", "end", "grain"}
                             or any(not isinstance(value, str) or not value.strip() for value in time.values())):
        raise MetricPlanInvalid("时间只支持start、end和grain，须使用明确的文本值")
    filters = body.get("filters", [])
    if not isinstance(filters, list) or any(
        not isinstance(item, dict) or set(item) - {"dimension", "op", "value"}
        or not isinstance(item.get("dimension"), str) or not item["dimension"].strip()
        or not isinstance(item.get("op", "="), str) or "value" not in item
        for item in filters
    ):
        raise MetricPlanInvalid("filters每项须明确dimension、文本op和value")
    return body


def metric_dimension_repair_preserves(original, candidate):
    """A repair may rename dimension references while preserving every other JSON value."""
    if any(not isinstance(value, dict) for value in (original, candidate)):
        return False
    try:
        shapes = []
        for request in (original, candidate):
            body = query_body({"metric": request})
            shape = {**body}
            if "dimensions" in body:
                shape["dimensions"] = [None] * len(body["dimensions"])
            if "filters" in body:
                shape["filters"] = [{**condition, "dimension": None} for condition in body["filters"]]
            shapes.append(json.dumps(
                shape, sort_keys=True, ensure_ascii=False, allow_nan=False,
            ))
    except (MetricPlanInvalid, TypeError, ValueError):
        return False
    return shapes[0] == shapes[1]


async def execute_program(session, user, obj, manifest, now, limit):
    from app.modules.static.metric_program import query_programs

    body = query_body(obj)
    names = body.get("metrics") or []
    result = await query_programs(session, user, manifest, names,
                                  group_by=body.get("dimensions") or [],
                                  where=body.get("filters") or [],
                                  time_range=body.get("time"), now=now, limit=limit,
                                  versions=body.get("versions"))
    if result is None:
        return None
    labels = {m["name"]: m.get("label") or m["name"] for m in manifest["metrics"]}
    labels[METRIC_TIME] = TIME_LABEL
    for metric in manifest["metrics"]:
        for dimension in metric.get("config", {}).get("meta", {}).get("rengu", {}).get("dimensions", []):
            labels[dimension["id"]] = dimension["label"]
    p = MetricPlan(names, labels=labels, echo=body, caliber="固定版本指标组合 · 受控确定性执行")
    p.execution = {"definitionVersions": result.get("definitionVersions", []), "dataMode": result.get("dataMode")}
    return p, result


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise MetricPlanInvalid("过滤值只能是字符串 / 数字 / 布尔", details={"value": str(value)[:50]})


def _time_value(raw: Any) -> str:
    text = str(raw or "").strip()
    if not _DATE.match(text):
        raise MetricPlanInvalid("时间要写成 YYYY-MM-DD", details={"time": text[:40]})
    return text.replace("T", " ")


def _dimension_index(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        f"{model['name']}__{d['name']}": d
        for model in manifest.get("semantic_models") or []
        for d in model.get("dimensions") or []
    }


def plan(obj: dict[str, Any], manifest: dict[str, Any], now: datetime) -> MetricPlan:
    """模型的 {"metric": {...}} → 编译器参数。只做结构校验，名字对不对交给编译器（报 MetricQueryInvalid）。

    时间上界不超过 now（未来的数据不存在，跟 SQL 路径的 cap_time_upper 一致）。
    """
    body = query_body(obj)
    metrics = [str(m) for m in body.get("metrics") or [] if str(m).strip()]
    if not metrics:
        raise MetricPlanInvalid("至少要一个指标")
    labels = {m["name"]: m.get("label") or m["name"] for m in manifest.get("metrics") or []}
    dims = _dimension_index(manifest)
    group_by = [str(d) for d in body.get("dimensions") or [] if str(d).strip()]
    time = body.get("time") if isinstance(body.get("time"), dict) else {}
    grain = str(time.get("grain") or "none").lower()
    if grain not in GRAINS:
        raise MetricPlanInvalid("指标层只支持按天（day）或整段汇总（none）", details={"grain": grain})
    if grain == "day" and METRIC_TIME not in group_by:
        group_by.append(METRIC_TIME)
    time_ref = None
    if METRIC_TIME in group_by or time.get("start") or time.get("end"):
        time_model, time_dim = metric_time_dimension(manifest, metrics)
        time_ref = f"{time_model}__{time_dim}"
    where = []
    for f in body.get("filters") or []:
        if not isinstance(f, dict):
            raise MetricPlanInvalid("filters 每项要是 {dimension, op, value}")
        ref, op = str(f.get("dimension") or ""), str(f.get("op") or "=").strip()
        if op not in OPS:
            raise MetricPlanInvalid("过滤只支持比较符 = <> >= <= > <", details={"op": op})
        d = dims.get(ref)
        tag = (
            f"{{{{ TimeDimension('{ref}', 'day') }}}}"
            if d is not None and d.get("type") == "time"
            else f"{{{{ Dimension('{ref}') }}}}"
        )
        where.append(f"{tag} {op} {_scalar(f.get('value'))}")
    window: dict[str, str] = {}
    if time.get("start") or time.get("end"):
        ref = f"{{{{ TimeDimension('{time_ref}', 'day') }}}}"
        if time.get("start"):
            window["start"] = _time_value(time["start"])
            where.append(f"{ref} >= '{window['start']}'")
        cap = now.strftime("%Y-%m-%d %H:%M:%S")
        end = _time_value(time["end"]) if time.get("end") else cap
        end = end if len(end) > 10 else end + " 00:00:00"
        window["end"] = end
        where.append(f"{ref} < '{end}'")
    out_labels = {m: labels.get(m, m) for m in metrics}
    out_labels |= {g: (dims.get(g) or {}).get("label") or g for g in group_by if g != METRIC_TIME}
    out_labels[METRIC_TIME] = TIME_LABEL
    echo = {
        "metrics": [{"name": m, "label": out_labels[m]} for m in metrics],
        "dimensions": [{"name": g, "label": out_labels[g]} for g in group_by],
        "filters": [
            {"dimension": str(f.get("dimension")), "op": str(f.get("op") or "="), "value": f.get("value")}
            for f in body.get("filters") or []
            if isinstance(f, dict)
        ],
        "time": {**window, "grain": grain} if window or grain == "day" else None,
    }
    return MetricPlan(metrics=metrics, group_by=group_by, where=where, labels=out_labels, echo=echo)


def compile_plan(manifest: dict[str, Any], p: MetricPlan) -> str:
    from app.common.metricflow_engine import compile_query

    return compile_query(manifest, p.metrics, p.group_by, p.where)


def fallback_message(error: MetricQueryInvalid) -> str:
    details = "；".join(f"{k}={v}" for k, v in (error.details or {}).items())
    return (
        f"上面的指标查询指标层编译不了：{error.message}"
        + (f"（{details}）" if details else "")
        + "。请按查询理解技能返回完整query.sql与query.context JSON，不要单独输出SQL；不能可靠表达原要求时应澄清。"
    )

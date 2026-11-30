"""Replay saved, version-bound SELECTs with current permissions; never generate or repair SQL."""

import asyncio
import hashlib
import json
import math
import re
from contextlib import AsyncExitStack
from datetime import timedelta
from decimal import Decimal

from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from app.common.auth import check_func, resolve_user
from app.common.ontology import require_ontology_id
from app.common.sql_guard import assert_single_select, governed_tables, normalize_read_identifiers, row_filters_for, run_guarded
from app.core.config import get_settings
from app.core.errors import AppError, Forbidden
from app.core.schema import temporal_columns
from app.db.session import QaReadonlyNotConfigured, get_qa_readonly_engine
from app.modules.qa.chain import ROW_LIMIT, _cell, wrap_limit
from app.modules.static.explorer import snapshot_flags
from app.modules.versioning.repo import ReleaseRepo

MAX_CARDS = 20
PLAN_KIND = "guarded-sql-v1"
METRIC_PLAN_KIND = "metric-query-v1"
METRIC_SYSTEM_PLAN_KIND = "metric-system-v1"
TIMESERIES_PLAN_KIND = "timeseries-query-v1"
METRIC_SYSTEM_VIZ = frozenset({"指标树", "指标网络", "指标容器图"})
METRIC_VIZ = frozenset({"指标卡", "单值卡", "表格", "折线图", "柱状图", "kpi", "table", "line", "bar"})
TIMESERIES_VIZ = "时序图"
VIZ_TO_SYSTEM_MODE = {
    "指标树": "tree",
    "指标网络": "network",
    "指标容器图": "container_map",
}
_TS_WINDOW_DELTAS = {
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}
_TS_AGG_ALIASES = {
    "last": "LAST_VALUE",
    "first": "FIRST_VALUE",
    "avg": "AVG",
    "max": "MAX_VALUE",
    "min": "MIN_VALUE",
    "sum": "SUM",
    "count": "COUNT",
}


def unavailable(message):
    return AppError(message, code="PAGE_EXECUTION_UNAVAILABLE", status_code=422)


async def fingerprint(session, user):
    from app.modules.governance.policy import access_definition, policy_graph, policy_roles
    from app.modules.qa.catalog_revision import current
    from app.common.sql_guard import ensure_governed_tables

    if user.ontology_id != require_ontology_id(session):
        raise Forbidden("来源身份与本体工作空间不一致", code="ONTOLOGY_SCOPE_CONFLICT")
    session.info["composition_viewer"] = user
    await ensure_governed_tables(session)
    definition = await access_definition(session, user)
    revision = await current(session)
    if revision is not None:
        value = {
            "schemaVersion": 2, "user": user.id, "ontology": user.ontology_id, "tenant": user.tenant_id,
            "filters": user.row_filters, "attrs": user.attrs, "func": user.func,
            "purpose": session.info.get("data_purpose"), "metadataRevision": revision,
            "roles": sorted(await policy_roles(session, user)), "governance": definition,
            "apiScopes": user.api_scopes, "functionAllowlist": user.function_allowlist,
            "actionAllowlist": user.action_allowlist, "eventAllowlist": user.event_allowlist,
        }
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    bindings = governed_tables(require_ontology_id(session), session)
    value = {
        "user": user.id,
        "ontology": user.ontology_id,
        "filters": await row_filters_for(user, session) if bindings else {"noBusinessBindings": True},
        "func": user.func,
        "purpose": session.info.get("data_purpose"),
        "roles": sorted(await policy_roles(session, user)) if definition["resources"] else [],
        "governance": definition,
        "metadataWatermark": (await policy_graph(session))["metadataWatermark"],
    }
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def saved_plan(sql, release, scope=None):
    if not sql or release is None:
        return None
    assert_single_select(sql)
    return {"kind": PLAN_KIND, "sql": sql, "releaseId": release.id, "releaseVer": release.ver, "scope": scope}


def metric_system_query(plan):
    from app.modules.static.metric_systems import EvaluateSystemIn

    raw = plan.get("query") if isinstance(plan.get("query"), dict) else plan
    try:
        return EvaluateSystemIn.model_validate(
            {
                "mode": raw.get("mode") if raw.get("mode") in ("tree", "network", "container_map") else "container_map",
                "rootMetricCode": raw.get("rootMetricCode") or raw.get("root_metric_code"),
                "containerCodes": raw.get("containerCodes") or raw.get("container_codes"),
                "filters": raw.get("filters") if isinstance(raw.get("filters"), dict) else {},
                "period": raw.get("period"),
                "days": raw.get("days"),
            }
        )
    except ValidationError:
        raise unavailable("指标体系卡片缺少有效的查询参数") from None


def timeseries_query(plan):
    from app.core import clock

    raw = plan.get("query") if isinstance(plan.get("query"), dict) else plan
    ds_code = str(raw.get("datasourceCode") or raw.get("datasource_code") or raw.get("datasourceId") or "").strip()
    path_or_table = str(
        raw.get("pathOrTable")
        or raw.get("path_or_table")
        or raw.get("devicePathTemplate")
        or raw.get("table")
        or ""
    ).strip()
    if not ds_code or not path_or_table:
        raise unavailable("时序图卡片缺少数据源编码或设备路径/表名")
    mode = str(raw.get("mode") or "downsample").strip()
    if mode not in ("latest", "aggregate", "downsample", "raw_points"):
        mode = "downsample"
    raw_meas = raw.get("measurements")
    measurements = [str(m).strip() for m in raw_meas if str(m).strip()] if isinstance(raw_meas, list) else []
    limit_val = raw.get("limit")
    limit = max(1, min(int(limit_val), 2000)) if isinstance(limit_val, int) else 300
    raw_window = raw.get("window") or raw.get("defaultWindow")
    window = str(raw_window).strip().lower() if isinstance(raw_window, str) and raw_window.strip() else None
    if window is not None and window not in _TS_WINDOW_DELTAS:
        raise unavailable("时序图窗口仅支持 1h / 6h / 24h / 7d / 30d")
    start_time = raw.get("startTime") or raw.get("start_time")
    end_time = raw.get("endTime") or raw.get("end_time")
    if mode != "latest" and not start_time and window in _TS_WINDOW_DELTAS:
        now_dt = clock.now()
        end_time = end_time or now_dt.isoformat()
        start_time = (now_dt - _TS_WINDOW_DELTAS[window]).isoformat()
    raw_agg = str(raw.get("agg") or raw.get("defaultAgg") or "AVG").strip() or "AVG"
    agg = _TS_AGG_ALIASES.get(raw_agg.lower(), raw_agg.upper())
    return {
        "datasourceCode": ds_code,
        "pathOrTable": path_or_table,
        "measurements": measurements,
        "mode": mode,
        "agg": agg,
        "window": window,
        "startTime": start_time,
        "endTime": end_time,
        "interval": raw.get("interval"),
        "tagFilters": raw.get("tagFilters") if isinstance(raw.get("tagFilters"), dict) else {},
        "limit": limit,
        "unit": str(raw.get("unit") or "").strip(),
    }


def execution(card):
    plan = (card.sem_plan or {}).get("execution")
    if isinstance(plan, dict) and plan.get("kind") == METRIC_PLAN_KIND:
        metric_query(plan)
        return plan
    if isinstance(plan, dict) and plan.get("kind") == METRIC_SYSTEM_PLAN_KIND:
        metric_system_query(plan)
        return plan
    if isinstance(plan, dict) and plan.get("kind") == TIMESERIES_PLAN_KIND:
        timeseries_query(plan)
        return plan
    if not isinstance(plan, dict) or plan.get("kind") != PLAN_KIND or not isinstance(plan.get("sql"), str):
        raise unavailable("卡片未保存可执行定义，请重新固定真实回答")
    return plan


def metric_query(plan):
    from app.modules.qa.metric_query import MetricQueryIn

    metric_id = plan.get("metricId")
    try:
        query = MetricQueryIn.model_validate(plan.get("query"))
    except ValidationError:
        raise unavailable("卡片缺少有效的原指标查询条件") from None
    if not isinstance(metric_id, str) or not 0 < len(metric_id) <= 64 or not query.metric_version:
        raise unavailable("卡片缺少固定的指标和口径版本")
    return metric_id, query


def metric_plan_from_turn(turn, original, *, table_id=None):
    table = ((turn.snapshot or {}).get("answer") or {}).get("table") or {}
    proofs = table.get("metricDrill")
    if (not isinstance(proofs, dict) or not proofs or table_id and table.get("id") != table_id
            or turn.is_seed or getattr(turn.kind, "value", turn.kind) != "answer"
            or getattr(turn.status, "value", turn.status) != "done"
            or original is None or turn.release_id != original.id):
        return None
    entries = list(proofs.values())
    proof = entries[0]
    if (not isinstance(proof, dict) or not isinstance(proof.get("query"), dict)
            or proof.get("executionId") or proof["query"].get("semantic") or any(row != proof for row in entries)):
        return None
    plan = {"kind": METRIC_PLAN_KIND, "metricId": proof.get("metricId"), "query": proof.get("query"),
            "releaseId": original.id, "releaseVer": original.ver}
    metric_query(plan)
    return plan


async def metric_definition(session, user, plan):
    from app.modules.static.metric_execution_contract import resolve_metric_revision

    metric_id, query = metric_query(plan)
    metric = await resolve_metric_revision(session, user, metric_id, query.metric_version, query.release_version)
    return metric, query


async def authorize_metric_export(session, user, plan):
    from app.modules.governance.policy import enforce
    from app.modules.qa.object_source import can_export_object
    from app.modules.static.lineage import identity
    from app.modules.static.metric_execution_contract import capture_execution_contract, validate_execution_contract

    metric, _ = await metric_definition(session, user, plan)
    contract = metric.get("executionContract")
    if contract is None:
        contract = await capture_execution_contract(session, user, metric)
    else:
        await validate_execution_contract(session, user, metric)
    pending = [contract]
    resources, objects = set(), set()
    while pending:
        current = pending.pop()
        resources.add(identity("metric", current["metric"]["id"]))
        for obj in current["objects"]:
            objects.add(obj["id"])
            resources.update(identity("property", obj["id"], field["api"]) for field in obj["fields"])
        pending.extend(item["executionContract"] for item in current["dependencies"])
    await enforce(session, user, list(resources), "export", unmasked=True)
    for object_id in objects:
        if not await can_export_object(session, user, object_id):
            raise Forbidden("没有卡片涉及对象的导出权限")


async def authorize_metric_system_export(session, user, plan):
    from app.core.schema_probe import relation_exists
    from app.modules.governance.policy import enforce
    from app.modules.qa.object_source import can_export_object
    from app.modules.static.lineage import identity
    from app.modules.static.metric_systems import MetricContainer, MetricContainerItem
    from app.modules.static.models import Metric

    check_func(user, "metrics", "view")
    req = metric_system_query(plan)
    oid = require_ontology_id(session)
    metric_codes: set[str] = set()
    object_codes: set[str] = set()
    if req.root_metric_code:
        metric_codes.add(req.root_metric_code)
    if await relation_exists(session, "public.metric_container"):
        c_stmt = select(MetricContainer).where(MetricContainer.ontology_id == oid)
        if req.container_codes:
            c_stmt = c_stmt.where(MetricContainer.code.in_(req.container_codes))
        containers = list(await session.scalars(c_stmt))
        c_ids = [c.id for c in containers]
        for c in containers:
            for obj_code in (c.bound_object_types or []):
                if isinstance(obj_code, str) and obj_code.strip():
                    object_codes.add(obj_code.strip())
        if c_ids:
            c_metrics = list(
                await session.scalars(
                    select(MetricContainerItem.metric_code).where(
                        MetricContainerItem.ontology_id == oid,
                        MetricContainerItem.container_id.in_(c_ids),
                    )
                )
            )
            metric_codes.update(code for code in c_metrics if code)
    if not metric_codes and not req.container_codes:
        all_codes = list(await session.scalars(select(Metric.code).where(Metric.ontology_id == oid)))
        metric_codes.update(code for code in all_codes if code)
    resources = [identity("metric", code) for code in sorted(metric_codes)]
    resources.extend(identity("object", code) for code in sorted(object_codes))
    if resources:
        await enforce(session, user, resources, "export", unmasked=True)
    for obj_code in sorted(object_codes):
        if not await can_export_object(session, user, obj_code):
            raise Forbidden("没有指标体系卡片涉及对象的导出权限")


async def authorize_timeseries_access(session, user, plan, *, operation: str = "read"):
    from app.modules.data.iotdb_source import _check_timeseries_read_access
    from app.modules.data.models import Datasource, DsType
    from app.modules.governance.policy import enforce
    from app.modules.qa.object_source import can_export_object
    from app.modules.static.lineage import identity
    from app.modules.static.models import ObjectType, Property

    q = timeseries_query(plan)
    _check_timeseries_read_access(user)
    oid = require_ontology_id(session)
    ds = await session.scalar(
        select(Datasource).where(
            Datasource.ontology_id == oid,
            Datasource.code == q["datasourceCode"],
            Datasource.internal.is_(False),
        )
    )
    if ds is None:
        raise unavailable(f"时序数据源不可用：{q['datasourceCode']}")
    ds_type = getattr(ds, "type", None)
    if ds_type is not None and ds_type not in (DsType.iotdb, DsType.iotdb.value, "iotdb"):
        raise unavailable(f"数据源「{ds.code}」不是受控 IoTDB 时序数据源")

    resources = [identity("datasource", ds.code)]
    bound_object_codes: set[str] = set()
    prop_rows = (
        await session.execute(
            select(ObjectType.code, Property.api_name, Property.timeseries_spec_json)
            .join(Property, Property.object_type_id == ObjectType.id)
            .where(ObjectType.ontology_id == oid, Property.timeseries_spec_json.is_not(None))
        )
    ).all()
    for obj_code, prop_api, ts_spec in prop_rows:
        if not isinstance(ts_spec, dict) or ts_spec.get("enabled") is False:
            continue
        ref_ds = str(
            ts_spec.get("datasourceCode")
            or ts_spec.get("datasource_code")
            or ts_spec.get("datasourceId")
            or ts_spec.get("datasource_id")
            or ""
        ).strip()
        if ref_ds == ds.code:
            bound_object_codes.add(obj_code)
            resources.append(identity("property", obj_code, prop_api))

    await enforce(session, user, list(dict.fromkeys(resources)), operation, unmasked=True)
    if plan.get("seriesBinding") is not None:
        from app.modules.delivery.workshop_series import authorize_saved
        await authorize_saved(session, user, plan, operation=operation)
    if operation == "export":
        for obj_code in sorted(bound_object_codes):
            if not await can_export_object(session, user, obj_code):
                raise Forbidden("没有时序卡片关联对象的导出权限")


async def metric_cache(session, user, plan, card):
    from app.core import clock
    from app.modules.static.metric_trial import evaluate_metric

    definition, query = await metric_definition(session, user, plan)
    at = query.at or (None if query.snapshot else clock.now())
    previous = session.info.get("metric_read_as_of")
    session.info["metric_read_as_of"] = query.as_of
    try:
        result = await evaluate_metric(session, user, definition["id"], _definition=definition,
                                       snapshot=query.snapshot, days=query.days, period=query.period,
                                       at=at, group_by=query.group_by, filters=query.filters)
    finally:
        if previous is None:
            session.info.pop("metric_read_as_of", None)
        else:
            session.info["metric_read_as_of"] = previous
    rows = jsonable_encoder(result["rows"], custom_encoder={Decimal: str})
    query_body = query.model_dump(mode="json", by_alias=True, exclude_unset=True, exclude_none=True)
    if at is not None:
        query_body["at"] = at.isoformat()
    target = {"metricId": definition["id"], "query": query_body}
    base = {"metric": definition.get("name") or card.metric_name or "", "version": definition["version"],
            "unit": definition.get("unit") or ""}
    viz_val = getattr(card.viz, "value", card.viz)
    if viz_val in ("指标卡", "单值卡", "kpi"):
        if len(rows) > 1:
            raise unavailable("指标返回多个分组，请使用表格卡片")
        value = rows[0]["value"] if rows else None
        anchors = [] if value is None else [{**target, "row": {
            key: rows[0][key] for key in ("date", "objectCode", "dimensions") if key in rows[0]}}]
        return {**base, "value": value, "metricDrill": anchors, "total": len(rows), "truncated": False,
                "columns": [{"key": "value", "title": base["metric"] or "指标值"}],
                "items": [{"value": value}] if rows else []}
    dimensions = {item["id"]: item.get("label") or item["id"] for item in result.get("dimensions", [])
                  if any(item["id"] in (row.get("dimensions") or {}) for row in rows)}
    columns = [{"key": "date", "title": "日期"}]
    has_objects = any(row.get("objectCode") is not None for row in rows)
    if has_objects:
        columns.append({"key": "objectCode", "title": "对象编号"})
    columns += [{"key": f"dim_{index}", "title": label} for index, label in enumerate(dimensions.values())]
    columns.append({"key": "value", "title": base["metric"] or "指标值", "align": "right"})
    dimension_columns = {key: f"dim_{index}" for index, key in enumerate(dimensions)}
    items = [{
        "date": row["date"], "objectCode": row.get("objectCode"), "value": row["value"],
        **{column: (row.get("dimensions") or {}).get(key) for key, column in dimension_columns.items()},
        "metricDrillKey": {key: row[key] for key in ("date", "objectCode", "dimensions") if key in row},
    } for row in rows[:ROW_LIMIT]]
    anchor = {**target, "dateKey": "date", "dimensions": dimension_columns,
              **({"objectKey": "objectCode"} if has_objects else {})}
    out = {**base, "columns": columns, "items": items, "total": len(items), "truncated": len(rows) > ROW_LIMIT,
           "rows": [[str(item["date"]), str(item["value"]) if item["value"] is not None else "—"] for item in items[:5]],
           "metricTable": {"columns": columns, "items": items[:5], "metricDrill": {"value": anchor}}}
    if viz_val in ("折线图", "柱状图", "line", "bar"):
        labels_out: list[str] = []
        series_out: list[float | None] = []
        drill_points: list[dict] = []
        for item in items:
            dim_parts = [str(item[col]) for col in dimension_columns.values() if item.get(col) not in (None, "")]
            label = " · ".join([str(item["date"]), *dim_parts]) if dim_parts else str(item["date"])
            labels_out.append(label)
            raw_v = item["value"]
            num_v: float | None = None
            if raw_v is not None and not isinstance(raw_v, bool):
                try:
                    num_v = float(raw_v)
                except (TypeError, ValueError):
                    num_v = None
            series_out.append(num_v)
            drill_points.append({**target, "row": item["metricDrillKey"]})
        out["labels"] = labels_out
        out["series"] = series_out
        out["metricDrill"] = drill_points
    return out


async def metric_system_cache(session, user, plan, card):
    from app.common.context import ViewContext
    from app.modules.static.metric_systems import evaluate_metric_system

    viz = getattr(card.viz, "value", card.viz)
    req = metric_system_query(plan)
    if viz in VIZ_TO_SYSTEM_MODE and not (isinstance(plan.get("query"), dict) and plan["query"].get("mode")):
        req = req.model_copy(update={"mode": VIZ_TO_SYSTEM_MODE[viz]})
    evaluated = await evaluate_metric_system(req, session, user, ViewContext())
    nodes = evaluated.get("nodes") or []
    columns = [
        {"key": "code", "title": "指标编码"},
        {"key": "name", "title": "指标名称"},
        {"key": "value", "title": "当前值", "align": "right"},
        {"key": "unit", "title": "单位"},
        {"key": "momPct", "title": "环比(%)", "align": "right"},
    ]
    items = [
        {
            "code": n.get("code", ""),
            "name": n.get("name", ""),
            "value": "无权限" if n.get("denied") else n.get("value"),
            "unit": n.get("unit", ""),
            "momPct": None if n.get("denied") else n.get("momPct"),
        }
        for n in nodes[:ROW_LIMIT]
        if isinstance(n, dict)
    ]
    return {
        "mode": evaluated.get("mode") or req.mode,
        "rootMetricCode": req.root_metric_code,
        "containerCodes": req.container_codes,
        "system": evaluated,
        "metricSystem": evaluated,
        "columns": columns,
        "items": items,
        "total": len(nodes),
        "truncated": len(nodes) > ROW_LIMIT,
    }


async def timeseries_cache(session, user, plan, card):
    from app.modules.data.iotdb_source import query_iotdb_timeseries

    await authorize_timeseries_access(session, user, plan, operation="read")
    q = timeseries_query(plan)
    res = await query_iotdb_timeseries(
        session,
        q["datasourceCode"],
        path_or_table=q["pathOrTable"],
        measurements=q["measurements"],
        mode=q["mode"],
        agg=q["agg"],
        start_time=q["startTime"],
        end_time=q["endTime"],
        interval=q["interval"],
        tag_filters=q["tagFilters"],
        limit=q["limit"],
    )
    rows = res.get("rows") if isinstance(res.get("rows"), list) else []
    raw_series = res.get("series") if isinstance(res.get("series"), dict) else {}
    labels: list[str] = []
    multi_series: list[dict] = []
    time_col_names = ("timestamp", "time", "bucket")
    dict_rows = [r for r in rows if isinstance(r, dict)]

    def _coerce_ts_value(val):
        if isinstance(val, str):
            stripped = val.strip()
            if stripped:
                try:
                    num = float(stripped)
                    if math.isfinite(num):
                        return int(num) if stripped.lstrip("+-").isdigit() else num
                except ValueError:
                    pass
        return val

    row_keys = list(dict.fromkeys(str(k) for r in dict_rows for k in r.keys()))
    t_key = None
    for candidate in time_col_names:
        matched = next((k for k in row_keys if k.lower() == candidate), None)
        if matched is not None:
            t_key = matched
            break

    ts_name_key = next((k for k in row_keys if k.lower() == "timeseries"), None)
    val_key = next((k for k in row_keys if k.lower() == "value"), None)

    if dict_rows and t_key is not None and ts_name_key is not None and val_key is not None:
        # IoTDB Tree `SELECT LAST` returns rows like {"Time": ..., "Timeseries": ..., "Value": ..., "DataType": ...}.
        # Extract `Value` keyed by `Timeseries` path instead of treating "Timeseries" as a numeric series.
        label_index: dict[str, int] = {}
        by_ts: dict[str, list] = {}
        for r in dict_rows:
            ts_label = str(r.get(t_key, ""))
            if ts_label not in label_index:
                label_index[ts_label] = len(labels)
                labels.append(ts_label)
                for bucket_pts in by_ts.values():
                    bucket_pts.append(None)
            idx = label_index[ts_label]
            full_name = str(r.get(ts_name_key) or "").strip() or val_key
            if full_name not in by_ts:
                if len(by_ts) >= 8:
                    continue
                by_ts[full_name] = [None] * len(labels)
            by_ts[full_name][idx] = _coerce_ts_value(r.get(val_key))
        for full_name, pts in by_ts.items():
            multi_series.append(
                {
                    "name": full_name.rsplit(".", 1)[-1],
                    "fullName": full_name,
                    "unit": q["unit"],
                    "data": pts,
                }
            )
    elif dict_rows and t_key is not None:
        labels = [str(r.get(t_key, "")) for r in dict_rows]
        val_cols = [
            str(c) for c in (res.get("columns") or []) if str(c).lower() not in time_col_names
        ]
        if not val_cols:
            val_cols = [k for k in row_keys if k.lower() not in time_col_names]
        for col in val_cols[:8]:
            pts = [r.get(col) for r in dict_rows]
            multi_series.append(
                {
                    "name": col.rsplit(".", 1)[-1],
                    "fullName": col,
                    "unit": q["unit"],
                    "data": pts,
                }
            )
    elif raw_series:
        ignored_meta = frozenset({"time", "timestamp", "bucket", "timeseries", "datatype"})
        for col, pts in list(raw_series.items()):
            if len(multi_series) >= 8:
                break
            if str(col).lower() in ignored_meta or not isinstance(pts, list):
                continue
            if not labels:
                labels = [str(p.get("ts", "")) for p in pts if isinstance(p, dict)]
            multi_series.append(
                {
                    "name": str(col).rsplit(".", 1)[-1],
                    "fullName": str(col),
                    "unit": q["unit"],
                    "data": [_coerce_ts_value(p.get("value")) for p in pts if isinstance(p, dict)],
                }
            )

    primary_series = (
        [v for v in multi_series[0]["data"]]
        if multi_series
        else []
    )
    columns = [{"key": "timestamp", "title": "时间"}] + [
        {"key": f"s{i}", "title": s["name"], "align": "right"} for i, s in enumerate(multi_series)
    ]
    items = [
        {
            "timestamp": ts,
            **{f"s{i}": (s["data"][r_idx] if r_idx < len(s["data"]) else None) for i, s in enumerate(multi_series)},
        }
        for r_idx, ts in enumerate(labels[:ROW_LIMIT])
    ]
    return {
        "labels": labels,
        "series": primary_series,
        "unit": q["unit"],
        "timeseries": {"timestamps": labels, "series": multi_series},
        "datasourceCode": q["datasourceCode"],
        "pathOrTable": q["pathOrTable"],
        "mode": q["mode"],
        "columns": columns,
        "items": items,
        "total": len(labels),
        "truncated": len(labels) > ROW_LIMIT,
    }


def require_knowledge_filters(question, sql, release):
    """Check necessary literals for explicitly value-defining published terms, without inferring a field."""
    from app.modules.qa.value_index import norm

    text = norm(question or "")
    values = set()
    for term in ((release.snapshot or {}).get("terms") or {}).values():
        if not isinstance(term, dict) or term.get("status") != "已发布":
            continue
        name, definition = term.get("name"), term.get("definition")
        if not isinstance(name, str) or not name.strip() or not isinstance(definition, str):
            continue
        aliases = [norm(word) for word in term.get("synonyms") or [] if isinstance(word, str)]
        if not any(len(word) >= 2 and word in text for word in aliases):
            continue
        pattern = r"(?<![不非无])(?:为|等于|=)\s*[\"'“‘]?" + re.escape(name.strip()) + r"[\"'”’]?(?=$|[\s，。；、,.;])"
        if re.search(pattern, definition):
            values.add(name.strip())
    if not values:
        return
    tree = assert_single_select(sql)
    if not isinstance(tree, exp.Select):
        raise unavailable("知识同义词条件无法验证，请重新提问并固定回答")
    where = tree.args.get("where")
    if where is None or where.find(exp.Or) or where.find(exp.Not):
        raise unavailable("知识同义词筛选条件缺失或有歧义，请重新提问并固定回答")
    pending, terms = [where.this], []
    while pending:
        node = pending.pop()
        if isinstance(node, exp.Paren):
            pending.append(node.this)
        elif isinstance(node, exp.And):
            pending.extend((node.this, node.expression))
        else:
            terms.append(node)
    found = set()
    for node in terms:
        if isinstance(node, exp.EQ):
            for column, value in ((node.this, node.expression), (node.expression, node.this)):
                if isinstance(column, exp.Column) and isinstance(value, exp.Literal) and value.is_string:
                    found.add(value.this)
        elif isinstance(node, exp.In) and isinstance(node.this, exp.Column) and len(node.expressions) == 1:
            value = node.expressions[0]
            if isinstance(value, exp.Literal) and value.is_string:
                found.add(value.this)
    if not values <= found:
        raise unavailable("原查询缺少知识同义词对应的规范值筛选，请重新提问并固定回答")


async def turn_plan(session, turn, release):
    """Legacy real successful SQL is reusable only with an explicit matching release."""
    if (
        turn.is_seed
        or getattr(turn.kind, "value", turn.kind) not in ("answer", "empty")
        or getattr(turn.status, "value", turn.status) != "done"
        or not turn.sql_text
        or release is None
        or not turn.release_id
        or not turn.answered_ver
    ):
        raise unavailable("该回答缺少真实成功查询或明确发布依据，不能固定旧结果")
    plan = (turn.sem_plan or {}).get("execution")
    original = await ReleaseRepo(session).by_ver(turn.answered_ver)
    if original is None or original.id != turn.release_id:
        raise unavailable("回答版本依据不一致，请重新提问")
    if plan is not None:
        if not isinstance(plan, dict) or plan.get("kind") != PLAN_KIND or plan.get("sql") != turn.sql_text or plan.get("releaseId") != original.id or plan.get("releaseVer") != original.ver:
            raise unavailable("回答执行定义不一致，不能固定旧结果")
    if not any(assert_single_select(turn.sql_text).find_all(exp.Table)):
        raise unavailable("回答没有明确的本体数据源，不能固定")
    from types import SimpleNamespace
    from app.common.sql_guard import ensure_governed_tables
    await ensure_governed_tables(session)
    card = SimpleNamespace(viz="表格", pending_cr=None, source_turn_id=turn.id,
                           metric_code=getattr(turn, "metric_code", None),
                           sem_plan={"execution": plan or saved_plan(turn.sql_text, original)})
    return await validate_plan(card, release, session)


async def validate_composition_versions(sql, snapshots, session):
    """Config edits invalidate replay even while the current formal release ID is unchanged."""
    from app.common.sql_guard import _real_tables
    from app.modules.data.models import ExternalReadBinding
    from app.modules.data.object_composition import external_composition

    bindings = governed_tables(require_ontology_id(session), session)
    tree = assert_single_select(sql)
    normalize_read_identifiers(tree, bindings)
    for name in {table.name for table in _real_tables(tree)}:
        binding = bindings.get(name)
        if binding is None or binding.inherit:
            continue
        code = binding.object_type
        records = [(snapshot.get("objectBindings") or {}).get(code) or {} for snapshot in snapshots]
        current = session.info.get("object_compositions", {}).get(code)
        if current is None and not any((record.get("supplementary") or {}).get("version") == 2 for record in records):
            continue
        if any(record.get("supplementary") != current for record in records):
            raise unavailable("多来源关联、基数、聚合或冲突策略已变化，请重新确认回答")
        if binding.storage_kind == "mirror":
            _, version = await external_composition(session, code)
            external = await session.scalar(select(ExternalReadBinding).where(
                ExternalReadBinding.ontology_id == require_ontology_id(session), ExternalReadBinding.object_code == code,
            ))
            if external is None:
                raise unavailable("原生读取授权已不可用")
            native_source = {"datasource": external.datasource_code, "schema": external.schema_name,
                             "table": external.table_name, "declaredUniqueKey": external.declared_unique_key}
            if any(record.get("mainKind") != "mirror" or record.get("mainSource") != native_source
                   or record.get("nativeVersion") != external.lock_version
                   or record.get("compositionVersion") != version for record in records):
                raise unavailable("原生主来源授权或补充来源配置版本已变化，请重新确认回答")


async def validate_plan(card, release, session):
    plan = execution(card)
    viz = getattr(card.viz, "value", card.viz)
    kind = plan.get("kind")
    if kind == METRIC_SYSTEM_PLAN_KIND:
        if viz not in METRIC_SYSTEM_VIZ:
            raise unavailable("指标体系卡片须使用指标树、指标网络或指标容器图展示")
        if card.pending_cr:
            raise unavailable("卡片口径待更新，请先确认已发布口径")
        if release is not None:
            return {**plan, "releaseId": release.id, "releaseVer": release.ver}
        return plan
    if kind == TIMESERIES_PLAN_KIND:
        if viz != TIMESERIES_VIZ:
            raise unavailable("时序查询卡片须使用时序图展示")
        if card.pending_cr:
            raise unavailable("卡片口径待更新，请先确认已发布口径")
        if release is not None:
            return {**plan, "releaseId": release.id, "releaseVer": release.ver}
        return plan
    if kind == METRIC_PLAN_KIND:
        if viz not in METRIC_VIZ:
            raise unavailable("指标卡片须使用指标卡、表格、折线图或柱状图展示")
    elif viz != "表格":
        raise unavailable("卡片未保存明确的图形映射，不能推断展示结果")
    if release is None or not isinstance(plan.get("releaseVer"), str):
        raise unavailable("卡片缺少明确的原始版本")
    original = await ReleaseRepo(session).by_ver(plan["releaseVer"])
    if original is None or plan.get("releaseId") != original.id:
        raise unavailable("卡片原始版本依据不一致")
    if card.pending_cr:
        raise unavailable("卡片口径待更新，请先确认已发布口径")
    if kind == METRIC_PLAN_KIND:
        return plan
    public_columns(plan["sql"], original, session)
    public_columns(plan["sql"], release, session)
    await validate_composition_versions(plan["sql"], (original.snapshot or {}, release.snapshot or {}), session)
    from app.modules.qa.models import QaTurn
    turn_id = getattr(card, "source_turn_id", None)
    turn = await session.scalar(select(QaTurn).where(QaTurn.id == turn_id)) if turn_id else None
    if turn_id and (turn is None or turn.is_seed or getattr(turn.kind, "value", turn.kind) not in ("answer", "empty")
                    or getattr(turn.status, "value", turn.status) != "done" or turn.sql_text != plan["sql"]):
        raise unavailable("卡片来源不是一致的真实成功查询，请重新固定回答")
    if turn is not None:
        require_knowledge_filters(turn.question, plan["sql"], release)
    delivered = False
    if isinstance(plan.get("deliveryProof"), str):
        import hmac
        from app.modules.delivery.workshop_sql import proof
        delivered = hmac.compare_digest(plan["deliveryProof"], proof(plan, original.ontology_id))
    if original.id != release.id:
        from app.common.sql_guard import _real_tables
        if not delivered:
            if turn is None:
                raise unavailable("缺少真实成功查询的来源，不能跨版本重算")
            turn_release = await ReleaseRepo(session).by_ver(turn.answered_ver) if turn.answered_ver else None
            if turn_release is None or turn_release.id != turn.release_id:
                raise unavailable("原始回答的版本依据不一致")
            turn_plan_data = (turn.sem_plan or {}).get("execution")
            if turn_plan_data is not None and (not isinstance(turn_plan_data, dict) or turn_plan_data.get("kind") != PLAN_KIND
                or turn_plan_data.get("sql") != turn.sql_text or turn_plan_data.get("releaseId") != turn.release_id
                or turn_plan_data.get("releaseVer") != turn.answered_ver):
                raise unavailable("原始回答执行依据不一致")
        tree = assert_single_select(plan["sql"])
        bindings = governed_tables(require_ontology_id(session), session)
        normalize_read_identifiers(tree, bindings)
        names = {table.name for table in _real_tables(tree)}
        if not names or any(name not in bindings for name in names):
            raise unavailable("查询引用的受控来源已变化")
        referenced = {name: set() for name in names}
        for scope in traverse_scope(tree):
            sources = {alias: source.name for alias, (_, source) in scope.selected_sources.items() if isinstance(source, exp.Table)}
            for column in scope.columns:
                if column.table in sources:
                    referenced[sources[column.table]].add(column.name)
                elif not column.table:
                    candidates = [name for name in sources.values() if column.name in bindings[name].table.c]
                    if len(candidates) == 1:
                        referenced[candidates[0]].add(column.name)
        old, new = original.snapshot or {}, release.snapshot or {}
        for table, columns in referenced.items():
            binding = bindings[table]
            code = binding.object_type
            old_obj = (old.get("objectTypes") or {}).get(code) or {}
            new_obj = (new.get("objectTypes") or {}).get(code) or {}
            if any(old_obj.get(k) != new_obj.get(k) for k in ("api", "source", "table", "pk", "status")):
                raise unavailable("查询引用的对象来源或主键已变化")
            if not binding.inherit:
                if binding.storage_kind in ("mirror", "elasticsearch"):
                    from app.modules.data.models import ExternalReadBinding
                    external = await session.scalar(select(ExternalReadBinding).where(ExternalReadBinding.object_code == code))
                    if external is None or old_obj.get("table") != f"{external.schema_name}.{external.table_name}":
                        raise unavailable("历史对象来源与当前外部绑定不一致")
                elif old_obj.get("table") not in (table, f"public.{table}"):
                    raise unavailable("历史对象来源与当前受控主表不一致")
            if binding.inherit and binding.object_type == binding.inherit.parent.object_type:
                if not (old.get("objectBindings") or {}).get(code) or not (new.get("objectBindings") or {}).get(code):
                    raise unavailable("历史版本缺少补充表绑定依据")
            if old.get("objectBindings") is not None or new.get("objectBindings") is not None:
                old_binding = (old.get("objectBindings") or {}).get(code)
                new_binding = (new.get("objectBindings") or {}).get(code)
                if old_binding is not None and new_binding is None:
                    raise unavailable("当前版本缺少原受控绑定依据")
                if new_binding is not None:
                    parent = binding.inherit.parent if binding.inherit and binding.object_type == binding.inherit.parent.object_type else binding
                    if new_binding.get("table") != parent.name:
                        raise unavailable("当前主表与发布绑定不一致")
                    if binding is parent:
                        def approved(record):
                            result = set((record or {}).get("readColumns") or [])
                            spec = (record or {}).get("supplementary") or {}
                            if spec.get("version") == 2:
                                for source in spec.get("sources", []):
                                    for api in source.get("fields", {}):
                                        prop = ((new.get("properties") or {}).get(code) or {}).get(api) or {}
                                        flags = snapshot_flags(code, {**prop, "api": api}, 0, release.ontology_id)
                                        result.update(value for value in (flags.get("backing_column"), prop.get("source"), ((binding.source_metadata or {}).get("fields", {}).get(api) or {}).get("outputColumn")) if value)
                            return result
                        if (binding.source_metadata or {}).get("kind") == "composition":
                            current_spec = session.info.get("object_compositions", {}).get(code)
                            if (old_binding or {}).get("supplementary") != current_spec or new_binding.get("supplementary") != current_spec:
                                raise unavailable("多来源组合的关联、基数、聚合或冲突策略已变化，请重新确认回答")
                        if not columns <= approved(new_binding):
                            raise unavailable("当前版本未授权查询引用的字段")
                        if old_binding is not None and (old_binding.get("table") != parent.name or not columns <= approved(old_binding)):
                            raise unavailable("原版本未授权查询引用的字段")
                    else:
                        current_spec = (session.info.get("supplementary_bindings", {}).get(code) or ({}, None))[0]
                        new_spec = new_binding.get("supplementary") or {}
                        old_spec = (old_binding or {}).get("supplementary") or {}
                        keys = ("table", "mainKey", "joinKey")
                        if any(old_spec.get(k) != new_spec.get(k) or new_spec.get(k) != current_spec.get(k) for k in keys):
                            raise unavailable("补充表关联绑定已变化")
                        for column in columns:
                            if column == new_spec.get("joinKey"):
                                continue
                            def mapped(spec):
                                return {api for api, value in (spec.get("fields") or {}).items() if value == column}
                            if not mapped(old_spec) or mapped(old_spec) != mapped(new_spec) or mapped(new_spec) != mapped(current_spec):
                                raise unavailable("补充表字段映射已变化")
            for column in columns:
                if binding.inherit and binding.object_type == binding.inherit.parent.object_type and column == binding.inherit.local.key:
                    continue
                def definition(snapshot):
                    props = (snapshot.get("properties") or {}).get(code) or {}
                    matches = []
                    for n, (api, prop) in enumerate(props.items()):
                        flags = snapshot_flags(code, {**prop, "api": api}, n, release.ontology_id)
                        if (prop.get("source") if binding.storage_kind in ("mirror", "elasticsearch") else flags.get("backing_column") or prop.get("source")) == column or ((binding.source_metadata or {}).get("fields", {}).get(api) or {}).get("outputColumn") == column:
                            matches.append((api, prop, flags))
                    if len(matches) != 1:
                        return None
                    api, prop, flags = matches[0]
                    return (api, prop.get("source"), prop.get("type"), bool(prop.get("sensitive")), flags["visibility"], prop.get("enumName"))
                if definition(old) is None or definition(old) != definition(new):
                    raise unavailable("查询引用的属性映射、类型或权限已变化")
        objects = {bindings[name].object_type for name in names}
        if len(names) > 1:
            def related(snapshot):
                return {key: value for key, value in (snapshot.get("links") or {}).items() if value.get("from") in objects and value.get("to") in objects}
            if related(old) != related(new):
                raise unavailable("查询涉及的关系定义已变化")
        metric_code = getattr(card, "metric_code", None)
        if metric_code:
            if (old.get("metrics") or {}).get(metric_code) != (new.get("metrics") or {}).get(metric_code):
                raise unavailable("卡片引用的指标口径已变化")
        elif any(tree.find_all(exp.AggFunc)) and old.get("metrics") != new.get("metrics"):
            raise unavailable("聚合卡片未记录指标来源，口径变化后不能安全重算")
    updated = saved_plan(plan["sql"], release, plan.get("scope"))
    if delivered:
        updated["deliveryProof"] = proof(updated, release.ontology_id)
    return updated


def public_property_columns(release, bindings):
    """Published property APIs and the SQL column names the page reader can actually use."""
    snapshot = release.snapshot or {}
    allowed = {}
    for name, binding in bindings.items():
        obj = (snapshot.get("objectTypes") or {}).get(binding.object_type) or {}
        if obj.get("status") != "已发布":
            continue
        allowed[name] = {}
        for n, (api, raw) in enumerate(
            ((snapshot.get("properties") or {}).get(binding.object_type) or {}).items()
        ):
            prop = {**raw, "api": api}
            flags = snapshot_flags(binding.object_type, prop, n, release.ontology_id)
            column = ((binding.source_metadata or {}).get("fields", {}).get(api) or {}).get("outputColumn") or (prop.get("source") if binding.storage_kind in ("mirror", "elasticsearch") else flags.get("backing_column") or prop.get("source"))
            if (
                isinstance(column, str)
                and not prop.get("sensitive")
                and flags["visibility"] != "hidden"
                and column in binding.table.c
                and (binding.projection is None or column in binding.projection)
            ):
                allowed[name][api] = [column]
                if (binding.source_metadata or {}).get("kind") == "composition" and binding.projection and prop.get("source") in binding.projection:
                    allowed[name][api].append(prop["source"])
    return allowed


def public_columns(sql, release, session):
    """Reject unprovable fields; replay never expands stars or invents mappings."""
    tree = assert_single_select(sql)
    bindings = governed_tables(release.ontology_id, session)
    normalize_read_identifiers(tree, bindings)
    for star in tree.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count) or star.parent.this is not star:
            raise unavailable("原查询包含未明确的字段投影，请重新固定使用公开字段的回答")
    allowed = {name: {column for columns in properties.values() for column in columns}
               for name, properties in public_property_columns(release, bindings).items()}
    for scope in traverse_scope(tree):
        sources = {}
        join_only = set()
        for alias, (_, source) in scope.selected_sources.items():
            if isinstance(source, exp.Table):
                if source.name not in allowed:
                    raise unavailable("原查询引用的对象尚未发布或缺少公开字段映射")
                sources[alias] = allowed[source.name]
            elif isinstance(source, Scope):
                sources[alias] = set(source.expression.named_selects) - {"*"}
            else:
                raise unavailable("无法验证原查询的公开字段")
        for alias, (_, source) in scope.selected_sources.items():
            child = bindings.get(source.name) if isinstance(source, exp.Table) else None
            if not child or not child.inherit or child.object_type != child.inherit.parent.object_type:
                continue
            spec, loaded = session.info.get("supplementary_bindings", {}).get(child.object_type) or ({}, None)
            parents = [name for name, (_, table) in scope.selected_sources.items()
                       if isinstance(table, exp.Table) and table.name == child.inherit.parent.name]
            if loaded is not child or len(parents) != 1 or spec.get("table") != child.name or spec.get("joinKey") != child.inherit.local.key or spec.get("mainKey") != child.inherit.parent_key.key:
                continue
            expected = {(alias, spec["joinKey"]), (parents[0], spec["mainKey"])}
            for join in scope.expression.args.get("joins") or []:
                pending = [join.args.get("on")]
                while pending:
                    term = pending.pop()
                    if isinstance(term, exp.Paren):
                        pending.append(term.this)
                    elif isinstance(term, exp.And):
                        pending.extend((term.this, term.expression))
                    elif isinstance(term, exp.EQ) and isinstance(term.this, exp.Column) and isinstance(term.expression, exp.Column):
                        if {(term.this.table, term.this.name), (term.expression.table, term.expression.name)} == expected:
                            # A configured supplementary key is readable only at this exact approved ON equality.
                            join_only.update(id(column) for column in (term.this, term.expression) if column.table == alias)
        for column in scope.columns:
            if column.table:
                valid = column.name in sources.get(column.table, set()) or id(column) in join_only
            else:
                matches = sum(column.name in names for names in sources.values())
                # GROUP/ORDER aliases only name already-checked SELECT expressions.
                output_alias = any(item.alias == column.name for item in scope.expression.selects)
                valid = matches == 1 or (
                    matches == 0 and output_alias and isinstance(column.parent, (exp.Ordered, exp.Group))
                )
            if not valid:
                raise unavailable("原查询引用未公开、敏感或无法确认的字段，请重新确认回答")


def result_cache(result, card=None):
    names = list(result.keys())
    raw_rows = result.fetchall()
    column_types = temporal_columns(raw_rows)
    values = [[_cell(value) for value in row] for row in raw_rows]
    truncated = len(values) > ROW_LIMIT
    values = values[:ROW_LIMIT]
    columns = [{"key": f"c{i}", "title": str(name),
        **({"dataType": column_types[i]} if i in column_types else {})} for i, name in enumerate(names)]
    items = [{f"c{i}": value for i, value in enumerate(row)} for row in values]
    preview = [
        [
            str(row[0]) if row and row[0] is not None else "—",
            " · ".join(f"{names[i]}：{row[i]}" for i in range(1, len(row))) if len(row) > 1 else "",
        ]
        for row in values[:5]
    ]
    cache = {"columns": columns, "items": items, "rows": preview, "total": len(values), "truncated": truncated}
    proof = (card.sem_plan or {}).get("metricColumns") if card is not None else None
    if proof:
        anchors = {key: anchor for key, anchor in proof.items() if anchor.get("sourceColumns") == names}
        if anchors:
            first = next(iter(anchors.values()))
            anchors = {key: anchor for key, anchor in anchors.items() if all(anchor.get(field) == first.get(field)
                       for field in ("date", "dateKey", "dimensions", "objectKey", "objectCode"))}
            for item, raw in zip(items[:5], raw_rows[:5], strict=True):
                exact = dict(zip((column["key"] for column in columns),
                                 jsonable_encoder(list(raw), custom_encoder={Decimal: str}), strict=True))
                date_value = exact.get(first.get("dateKey"), first.get("date"))
                object_code = exact.get(first.get("objectKey"), first.get("objectCode"))
                item["metricDrillKey"] = {"date": str(date_value) if date_value is not None else "无日期", "dimensions": {
                    dim: exact[column] for dim, column in first.get("dimensions", {}).items()},
                    **({"objectCode": str(object_code)} if object_code is not None else {})}
            cache["metricTable"] = {"columns": columns, "items": items[:5], "metricDrill": anchors}
    return cache


async def execute_cards(session, user, cards, *, release=None):
    from app.core import clock

    if not cards or len(cards) > MAX_CARDS:
        raise unavailable(f"页面须包含1至{MAX_CARDS}张可执行卡片")
    if user.ontology_id != require_ontology_id(session):
        raise unavailable("页面身份与当前本体不一致")
    check_func(user, "qa-pages", "view")
    release = release or await ReleaseRepo(session).latest()
    from app.common.sql_guard import ensure_governed_tables

    await ensure_governed_tables(session)
    plans = [await validate_plan(card, release, session) for card in cards]
    needs_readonly_engine = any(
        plan.get("kind") not in (METRIC_SYSTEM_PLAN_KIND, TIMESERIES_PLAN_KIND) for plan in plans
    )
    if not needs_readonly_engine:
        caches = []
        for card, plan in zip(cards, plans, strict=True):
            if plan.get("kind") == METRIC_SYSTEM_PLAN_KIND:
                caches.append(await metric_system_cache(session, user, plan, card))
            else:
                caches.append(await timeseries_cache(session, user, plan, card))
        return caches, clock.now()
    try:
        engine = get_qa_readonly_engine()
        from app.modules.qa.readonly import local_read, scope_readonly_conn, shared_local_reads

        # One existing query timeout bounds the whole page, including connection acquisition.
        async with asyncio.timeout(max(0.001, get_settings().qa_statement_timeout_ms / 1000)):
            async with engine.connect() as connection, connection.begin(), AsyncExitStack() as stack:
                await connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
                await scope_readonly_conn(connection, user.ontology_id)
                as_of = await connection.scalar(text("SELECT transaction_timestamp()"))
                if any(plan.get("kind") == METRIC_PLAN_KIND for plan in plans):
                    await stack.enter_async_context(shared_local_reads(session))
                    await stack.enter_async_context(local_read(session, connection))
                caches = []
                for card, plan in zip(cards, plans, strict=True):
                    if plan.get("kind") == METRIC_PLAN_KIND:
                        caches.append(await metric_cache(session, user, plan, card))
                        continue
                    if plan.get("kind") == METRIC_SYSTEM_PLAN_KIND:
                        caches.append(await metric_system_cache(session, user, plan, card))
                        continue
                    if plan.get("kind") == TIMESERIES_PLAN_KIND:
                        caches.append(await timeseries_cache(session, user, plan, card))
                        continue
                    tree = assert_single_select(plan["sql"])
                    result = await run_guarded(
                        connection, wrap_limit(tree, ROW_LIMIT + 1), user, session=session
                    )
                    caches.append(result_cache(result, card))
                latest = await ReleaseRepo(session).latest()
                if release is not None and (latest is None or latest.id != release.id):
                    raise unavailable("查询期间发布版本已变化，原结果保持不变")
                return caches, as_of
    except QaReadonlyNotConfigured:
        raise unavailable("只读数据连接未配置，原结果保持不变") from None
    except TimeoutError:
        raise unavailable("页面查询超时，原结果保持不变") from None
    except DBAPIError:
        raise unavailable("原查询当前无法执行，原结果保持不变") from None


async def current_viewer(session, user):
    if user.ontology_ids is not None or user.is_service_account:
        raise Forbidden("页面数据仅供已授权的当前用户读取")
    viewer = await resolve_user(session, user.id, user.tenant_id)
    check_func(viewer, "qa-pages", "view")
    return viewer


async def projected_cards(session, user, page, ctx, *, temporary=False, fresh=False):
    from app.modules.governance.query_guard import check_sql
    from app.modules.qa.service import card_out, denied_card

    viewer = await current_viewer(session, user)
    if not page.cards:
        return []
    repo = ReleaseRepo(session)
    history = await repo.by_ver_or_404(ctx.ver) if ctx.ver and getattr(page, "workshop", None) else None
    release = history or await repo.latest()
    from app.common.sql_guard import ensure_governed_tables
    await ensure_governed_tables(session)
    rendered, pending, indexes = [], [], []
    try:
        current = await fingerprint(session, viewer)
    except AppError:
        current = None
    governed = governed_tables(require_ontology_id(session), session)
    for card in page.cards:
        frame = denied_card(card_out(card))
        try:
            if ctx.ver and history is None:
                raise unavailable("历史模式不能用当前数据重算页面")
            if history is not None and (current is None or card.perm_fingerprint != current
                                        or execution(card).get("releaseId") != history.id):
                raise unavailable("该版本暂无当前身份可读取的卡片快照")
            plan = await validate_plan(card, release, session)
            plan_kind = plan.get("kind")
            if plan_kind == METRIC_PLAN_KIND:
                from app.modules.governance.policy import enforce
                from app.modules.static.lineage import identity
                from app.modules.static.metric_execution_contract import validate_execution_contract

                definition, _ = await metric_definition(session, viewer, plan)
                await enforce(session, viewer, [identity("metric", definition["id"])], "read", unmasked=True)
                await validate_execution_contract(session, viewer, definition)
            elif plan_kind == METRIC_SYSTEM_PLAN_KIND:
                pass  # Permission intersection is enforced live inside evaluate_metric_system
            elif plan_kind == TIMESERIES_PLAN_KIND:
                await authorize_timeseries_access(session, viewer, plan, operation="read")
            else:
                tree = assert_single_select(plan["sql"])
                normalize_read_identifiers(tree, governed)
                await check_sql(session, viewer, tree, governed)
            if current is None:
                raise unavailable("当前身份没有可执行的数据范围")
            if history is not None or (
                not fresh
                and card.perm_fingerprint == current
                and (
                    plan_kind in (METRIC_SYSTEM_PLAN_KIND, TIMESERIES_PLAN_KIND)
                    or (release is not None and execution(card).get("releaseId") == release.id)
                )
            ):
                rendered.append(card_out(card))
                continue
            if temporary and len(page.cards) <= MAX_CARDS:
                indexes.append(len(rendered))
                pending.append(card)
            else:
                frame["unavailable"] = "需要按当前数据权限重新读取"
        except AppError as error:
            frame["unavailable"] = error.message
        rendered.append(frame)
    for index, card in zip(indexes, pending, strict=True):
        try:
            caches, _ = await execute_cards(session, viewer, [card], release=release)
            rendered[index] = {**denied_card(card_out(card)), **caches[0], "denied": False}
        except AppError as error:
            rendered[index]["unavailable"] = error.message
    return rendered


async def template_capability(session, template, *, include_workshop=False):
    if include_workshop and getattr(template, "workshop", None):
        return True, None
    try:
        if not template.cards or len(template.cards) > MAX_CARDS:
            raise unavailable("尚无可执行卡片")
        release = await ReleaseRepo(session).latest()
        from app.common.sql_guard import ensure_governed_tables

        await ensure_governed_tables(session)
        errors = []
        for card in template.cards:
            try:
                await validate_plan(card, release, session)
            except AppError as error:
                errors.append(error.message)
        return (True, None) if len(errors) < len(template.cards) else (False, errors[0])
    except AppError as error:
        return False, error.message


async def refresh_compatible_cards(session, user, cards):
    """Re-execute each compatible card and update plans only after the head remains stable."""
    if not cards or len(cards) > MAX_CARDS:
        raise unavailable(f"页面须包含1至{MAX_CARDS}张可执行卡片")
    from app.db.dialects import get_adapter
    from app.modules.versioning.service import PUBLISH_LOCK
    from app.common.sql_guard import ensure_governed_tables
    await get_adapter(session).xact_lock(session, PUBLISH_LOCK)
    await ensure_governed_tables(session)
    release = await ReleaseRepo(session).latest()
    if release is None:
        raise unavailable("当前本体没有可执行版本")
    permission = await fingerprint(session, user)
    successes, failures = [], []
    for card in cards:
        try:
            plan = await validate_plan(card, release, session)
            caches, as_of = await execute_cards(session, user, [card], release=release)
            successes.append((card, caches[0], plan, as_of))
        except AppError as error:
            failures.append((card, error.message))
    latest = await ReleaseRepo(session).latest()
    if latest is None or latest.id != release.id:
        raise unavailable("查询期间发布版本已变化，原结果保持不变")
    for card, cache, plan, _ in successes:
        card.result_cache, card.perm_fingerprint = cache, permission
        card.sem_plan = {**(card.sem_plan or {}), "execution": plan}
    return successes, failures

"""Wave 5: Metric Systems — Metric Tree, Metric Network, Metric Containers & Cross-Container Linkages.

Supports:
- CRUD for `MetricContainer`, `MetricContainerItem`, `MetricRelation`, and `MetricContainerLink`
- Auto-extraction of `derived_from` metric relations from existing `METRIC(...)` formulas
- Batch live evaluation (`POST /api/qa/v1/metric-systems:evaluate`) returning tree, network, or
  container_map payloads with automatic cross-container bridge aggregation and per-user permission
  intersection (`denied: true` preserves topology without leaking restricted numbers!)
- Structural AI Metric System Recommendation (`POST /api/qa/v1/metric-systems:recommend`)
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import ConfigDict, Field
from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.common.auth import CurrentUser, CurrentUserDep, check_func, owns_current_workspace, resolve_user
from app.common.context import ViewContext, get_view_context, readonly_extra
from app.common.ontology import require_ontology_id
from app.common.row_filter import is_deny_all
from app.core import clock
from app.core.errors import AppError, Conflict, Forbidden, NotFound
from app.core.schema import ApiModel
from app.core.schema_probe import relation_exists
from app.db.base import Base
from app.db.session import SessionDep
from app.db.types import JsonType
from app.modules.static.models import Metric, ObjectType

logger = logging.getLogger(__name__)
ontology_router = APIRouter(tags=["metric-systems"])
qa_router = APIRouter(tags=["metric-systems-qa"])

_FORMULA_METRIC_REF_RE = re.compile(r"METRIC\s*\(\s*['\"]([A-Za-z0-9_-]+)['\"]", re.IGNORECASE)
_DAYS_PERIOD_RE = re.compile(r"^(\d{1,2})d$", re.IGNORECASE)


class MetricContainer(Base):
    __tablename__ = "metric_container"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ontology_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    owner: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    bound_object_types: Mapped[list[str]] = mapped_column(JsonType, nullable=False, default=list)
    headline_metric_codes: Mapped[list[str]] = mapped_column(JsonType, nullable=False, default=list)
    default_layout: Mapped[str] = mapped_column(String(16), nullable=False, default="tree")
    position_json: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MetricContainerItem(Base):
    __tablename__ = "metric_container_item"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ontology_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    container_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("metric_container.id", ondelete="CASCADE"), nullable=False)
    metric_code: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="core")
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class MetricRelation(Base):
    __tablename__ = "metric_relation"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ontology_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    from_metric_code: Mapped[str] = mapped_column(String(64), nullable=False)
    to_metric_code: Mapped[str] = mapped_column(String(64), nullable=False)
    relation_kind: Mapped[str] = mapped_column(String(24), nullable=False, default="decomposes_into")
    operator: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    polarity: Mapped[str] = mapped_column(String(16), nullable=False, default="positive")
    weight: Mapped[Decimal | None] = mapped_column(Numeric(8, 4), nullable=True)
    expression_note: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    auto_derived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MetricContainerLink(Base):
    __tablename__ = "metric_container_link"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ontology_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    from_container_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("metric_container.id", ondelete="CASCADE"), nullable=False)
    to_container_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("metric_container.id", ondelete="CASCADE"), nullable=False)
    link_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="upstream_supply")
    label: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    polarity: Mapped[str] = mapped_column(String(16), nullable=False, default="positive")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ContainerIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    code: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_-]{1,62}$")
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    owner: str = Field(default="", max_length=64)
    bound_object_types: list[str] = Field(default_factory=list, max_length=24)
    headline_metric_codes: list[str] = Field(default_factory=list, max_length=4)
    metric_codes: list[str] = Field(default_factory=list, max_length=64)
    default_layout: Literal["tree", "network"] = "tree"
    position: dict[str, Any] = Field(default_factory=dict)


class ContainerUpdateIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=1000)
    owner: str | None = Field(default=None, max_length=64)
    bound_object_types: list[str] | None = Field(default=None, max_length=24)
    headline_metric_codes: list[str] | None = Field(default=None, max_length=4)
    metric_codes: list[str] | None = Field(default=None, max_length=64)
    default_layout: Literal["tree", "network"] | None = None
    position: dict[str, Any] | None = None
    status: Literal["active", "disabled"] | None = None


class MetricRelationIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    from_metric_code: str = Field(min_length=1, max_length=64)
    to_metric_code: str = Field(min_length=1, max_length=64)
    relation_kind: Literal["decomposes_into", "drives", "constrains", "derived_from"] = "decomposes_into"
    operator: str = Field(default="", max_length=16)
    polarity: Literal["positive", "negative", "neutral"] = "positive"
    weight: float | None = None
    expression_note: str = Field(default="", max_length=300)


class MetricRelationUpdateIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    from_metric_code: str | None = Field(default=None, min_length=1, max_length=64)
    to_metric_code: str | None = Field(default=None, min_length=1, max_length=64)
    relation_kind: Literal["decomposes_into", "drives", "constrains", "derived_from"] | None = None
    operator: str | None = Field(default=None, max_length=16)
    polarity: Literal["positive", "negative", "neutral"] | None = None
    weight: float | None = None
    expression_note: str | None = Field(default=None, max_length=300)
    status: Literal["active", "disabled"] | None = None


class ContainerLinkIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    from_container_code: str = Field(min_length=1, max_length=64)
    to_container_code: str = Field(min_length=1, max_length=64)
    link_kind: Literal["upstream_supply", "risk_propagation", "cost_allocation", "goal_alignment", "custom"] = "upstream_supply"
    label: str = Field(default="", max_length=128)
    description: str = Field(default="", max_length=500)
    polarity: Literal["positive", "negative", "neutral"] = "positive"


class ContainerLinkUpdateIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    from_container_code: str | None = Field(default=None, min_length=1, max_length=64)
    to_container_code: str | None = Field(default=None, min_length=1, max_length=64)
    link_kind: Literal["upstream_supply", "risk_propagation", "cost_allocation", "goal_alignment", "custom"] | None = None
    label: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=500)
    polarity: Literal["positive", "negative", "neutral"] | None = None
    status: Literal["active", "disabled"] | None = None


class EvaluateSystemIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    mode: Literal["tree", "network", "container_map"] = "container_map"
    root_metric_code: str | None = None
    container_codes: list[str] | None = None
    filters: dict[str, Any] = Field(default_factory=dict)
    period: str | None = Field(default=None, max_length=16)
    days: int | None = Field(default=None, ge=1, le=93)


class RecommendSystemIn(ApiModel):
    goal: str = Field(default="", max_length=500)


async def _next_code(session: AsyncSession, model: Any, oid: int, prefix: str) -> str:
    """Allocate `PREFIX-NNN` using max(existing numeric suffix) + 1 to avoid collisions after deletes."""
    codes = list(
        await session.scalars(
            select(model.code).where(model.ontology_id == oid, model.code.like(f"{prefix}%"))
        )
    )
    pattern = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    max_num = 0
    for code in codes:
        m = pattern.match(str(code or ""))
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"{prefix}{max_num + 1:03d}"


def _container_out(c: MetricContainer, metric_codes: list[str]) -> dict[str, Any]:
    return {
        "id": c.id,
        "code": c.code,
        "name": c.name,
        "description": c.description,
        "owner": c.owner,
        "boundObjectTypes": c.bound_object_types or [],
        "headlineMetricCodes": c.headline_metric_codes or [],
        "metricCodes": metric_codes,
        "defaultLayout": c.default_layout,
        "position": c.position_json or {},
        "status": c.status,
    }


def _relation_out(r: MetricRelation) -> dict[str, Any]:
    return {
        "id": r.id,
        "code": r.code,
        "from": r.from_metric_code,
        "to": r.to_metric_code,
        "relationKind": r.relation_kind,
        "operator": r.operator,
        "polarity": r.polarity,
        "weight": float(r.weight) if r.weight is not None else None,
        "expressionNote": r.expression_note,
        "autoDerived": r.auto_derived,
        "status": r.status,
    }


def _container_link_out(lk: MetricContainerLink, id_to_code: dict[int, str]) -> dict[str, Any]:
    return {
        "id": lk.id,
        "code": lk.code,
        "fromContainer": id_to_code.get(lk.from_container_id, ""),
        "toContainer": id_to_code.get(lk.to_container_id, ""),
        "linkKind": lk.link_kind,
        "label": lk.label,
        "description": lk.description,
        "polarity": lk.polarity,
        "status": lk.status,
    }


def _metric_node(
    m: Metric,
    *,
    denied: bool,
    live_value: float | None = None,
    live_prev: float | None = None,
    is_live: bool = False,
    evaluated_at: str | None = None,
    error: str | None = None,
    allow_stored: bool = True,
) -> dict[str, Any]:
    if denied or error or (not is_live and not allow_stored):
        val = None
        prev = None
    elif is_live:
        val = live_value
        prev = live_prev
    else:
        val = None if m.value is None else float(m.value)
        prev = None if m.prev is None else float(m.prev)
    mom = None
    if val is not None and prev is not None and prev != 0:
        mom = round((val - prev) / abs(prev) * 100.0, 2)
    tone = "default" if denied or mom is None else ("error" if mom <= -10 else "warning" if mom < 0 else "success")
    node: dict[str, Any] = {
        "code": m.code,
        "api": m.api_name,
        "name": m.display_name,
        "group": m.metric_group,
        "unit": m.unit,
        "version": m.version,
        "formula": m.formula,
        "value": val,
        "prev": prev,
        "momPct": mom,
        "tone": tone,
        "denied": denied,
        "access": "denied" if denied else "allowed",
        "live": False if denied else is_live,
        "evaluatedAt": None if denied else evaluated_at,
    }
    if error and not denied:
        node["error"] = error
    return node


def _parse_eval_window(period: str | None, days: int | None) -> tuple[bool, str, int]:
    """Return `(snapshot, eval_period, eval_days)` from flexible `EvaluateSystemIn` period/days."""
    p = (period or "").strip().lower()
    if p in ("quarter", "90d", "近一季度", "近90天"):
        return False, "month", max(1, min(days or 90, 93))
    if p in ("day", "week", "month"):
        return False, p, max(1, min(days or 30, 93))
    m = _DAYS_PERIOD_RE.fullmatch(p) if p else None
    if m and 1 <= int(m.group(1)) <= 93:
        return False, "day", int(m.group(1))
    if p not in ("", "all", "none"):
        raise AppError("指标计算周期无效", code="METRIC_PERIOD_INVALID", status_code=422)
    if days is not None and p != "none":
        return False, "day", max(1, min(days, 93))
    return True, "none", max(1, min(days or 30, 93))


async def _resolve_preview_viewer(
    session: AsyncSession, user: CurrentUser, ctx: ViewContext
) -> CurrentUser:
    """Resolve effective viewer; `?previewAs=` requires `roles:manage` permission."""
    if not ctx.preview_as:
        return user
    check_func(user, "roles", "manage")
    return await resolve_user(session, ctx.preview_as)


def _bind_governance_user(session: AsyncSession, viewer: CurrentUser) -> tuple[bool, Any]:
    """Bind `session.info['governance_user']` to `viewer` and return restore token."""
    info = getattr(session, "info", None)
    if not isinstance(info, dict):
        return False, None
    had_prev = "governance_user" in info
    prev = info.get("governance_user")
    info["governance_user"] = viewer
    return had_prev, prev


def _restore_governance_user(session: AsyncSession, token: tuple[bool, Any]) -> None:
    info = getattr(session, "info", None)
    if not isinstance(info, dict):
        return
    had_prev, prev = token
    if had_prev:
        info["governance_user"] = prev
    else:
        info.pop("governance_user", None)


def _normalize_eval_filters(raw_filters: dict[str, Any] | None) -> dict[str, list[Any]] | None:
    out = {}
    for key, raw in (raw_filters or {}).items():
        values = raw if isinstance(raw, list) else [raw]
        if (not key.strip() or len(key) > 64 or not 1 <= len(values) <= 100
                or any(v is not None and not isinstance(v, (str, float, int, bool)) for v in values)):
            raise AppError("指标筛选字段或取值无效", code="METRIC_FILTER_INVALID", status_code=422)
        out[key] = values
    if len(out) > 6:
        raise AppError("单次查询最多支持六个筛选字段", code="METRIC_FILTER_INVALID", status_code=422)
    return out or None


def _has_executable_definition(m: Metric) -> bool:
    if (m.formula or "").strip():
        return True
    for row in (m.def_rows or []):
        if isinstance(row, dict) and row.get("k") == "relationPlan" and row.get("v"):
            return True
    return False


def _extract_numeric_series(rows: list[dict[str, Any]]) -> list[float | None]:
    nums: list[float | None] = []
    for row in rows:
        try:
            nums.append(float(row.get("value")) if isinstance(row, dict) else None)
        except (TypeError, ValueError):
            nums.append(None)
    return nums


async def _evaluate_live_metric(
    session: AsyncSession,
    viewer: CurrentUser,
    metric: Metric,
    *,
    ver: str | None,
    snapshot: bool,
    eval_period: str,
    eval_days: int,
    norm_filters: dict[str, list[Any]] | None,
) -> dict[str, Any]:
    """Execute real metric query engine for a single metric; never aborts the whole graph on error."""
    from app.modules.static.metric_trial import evaluate_metric

    if not ver and not _has_executable_definition(metric):
        reason = "指标缺少可按当前条件计算的定义" if norm_filters or not snapshot else None
        return {"denied": False, "live": False, "value": None, "prev": None, "evaluatedAt": None, "error": reason}

    cutoff = None if snapshot else clock.now()

    async def query():
        return await evaluate_metric(
            session, viewer, metric.code, ver=ver, days=eval_days, period=eval_period,
            at=cutoff, snapshot=snapshot, group_by=[], filters=norm_filters,
        )

    try:
        if hasattr(session, "begin_nested"):
            async with session.begin_nested():
                result = await query()
        else:
            result = await query()
        rows = result.get("rows") or []
        nums = _extract_numeric_series(rows)
        live_val = nums[-1] if nums else None
        if not snapshot and len(nums) >= 2:
            live_prev = nums[-2]
        else:
            live_prev = None
        evaluated_at = result.get("dataCutoff") or clock.now().isoformat()
        drill = None
        if live_val is not None and rows[-1].get("date") is not None:
            query_args = {"snapshot": snapshot, "period": eval_period, "groupBy": [], "page": 1, "size": 20}
            if cutoff is not None:
                query_args.update(at=cutoff.isoformat(), days=eval_days)
            if norm_filters:
                query_args["filters"] = norm_filters
            if ver:
                query_args["releaseVersion"] = ver
            version = result.get("definitionVersion")
            if version and re.fullmatch(r"v[1-9][0-9]{0,14}", version):
                query_args["metricVersion"] = version
            drill = {"metricId": metric.code, "query": query_args,
                     "row": {k: rows[-1][k] for k in ("date", "dimensions", "objectCode") if k in rows[-1]}}
        return {
            "denied": False,
            "live": True,
            "value": live_val,
            "prev": live_prev,
            "evaluatedAt": evaluated_at,
            "drill": drill,
            "error": None,
        }
    except AppError as err:
        if err.status_code == 403 or err.code in ("GOVERNANCE_DENIED", "FORBIDDEN", "NO_PERMISSION"):
            return {"denied": True, "live": False, "value": None, "prev": None, "evaluatedAt": None, "error": None}
        return {
            "denied": False,
            "live": False,
            "value": None,
            "prev": None,
            "evaluatedAt": None,
            "error": err.message,
        }
    except Exception as exc:
        logger.warning("Live metric evaluation failed for %s (%s)", metric.code, type(exc).__name__)
        return {
            "denied": False,
            "live": False,
            "value": None,
            "prev": None,
            "evaluatedAt": None,
            "error": f"实时求值异常：{type(exc).__name__}",
        }


@ontology_router.get("/metric-containers", summary="查询指标容器列表及其包含的指标与跨容器关联")
async def list_containers(session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "view")
    oid = require_ontology_id(session)
    if not await relation_exists(session, "public.metric_container"):
        return {"containers": [], "relations": [], "containerLinks": []}
    containers = list(await session.scalars(select(MetricContainer).where(MetricContainer.ontology_id == oid).order_by(MetricContainer.seq, MetricContainer.id)))
    items = list(await session.scalars(select(MetricContainerItem).where(MetricContainerItem.ontology_id == oid).order_by(MetricContainerItem.seq, MetricContainerItem.id)))
    rels = list(await session.scalars(select(MetricRelation).where(MetricRelation.ontology_id == oid, MetricRelation.status == "active").order_by(MetricRelation.id)))
    clinks = list(await session.scalars(select(MetricContainerLink).where(MetricContainerLink.ontology_id == oid, MetricContainerLink.status == "active").order_by(MetricContainerLink.id)))

    by_cid: dict[int, list[str]] = {}
    for it in items:
        by_cid.setdefault(it.container_id, []).append(it.metric_code)
    id_to_code = {c.id: c.code for c in containers}

    return {
        "containers": [_container_out(c, by_cid.get(c.id, [])) for c in containers],
        "relations": [_relation_out(r) for r in rels],
        "containerLinks": [_container_link_out(lk, id_to_code) for lk in clinks],
    }


@ontology_router.post("/metric-containers", summary="创建指标容器", status_code=201)
async def create_container(body: ContainerIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "manage")
    oid = require_ontology_id(session)
    code = body.code or await _next_code(session, MetricContainer, oid, "MC-")
    dup = await session.scalar(select(MetricContainer).where(MetricContainer.ontology_id == oid, MetricContainer.code == code))
    if dup is not None:
        raise Conflict("指标容器编码已存在", code="DUPLICATE_KEY")
    now = clock.now()
    c = MetricContainer(
        ontology_id=oid,
        code=code,
        name=body.name.strip(),
        description=body.description.strip(),
        owner=body.owner.strip() or user.name,
        bound_object_types=body.bound_object_types,
        headline_metric_codes=body.headline_metric_codes,
        default_layout=body.default_layout,
        position_json=body.position,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(c)
    await session.flush()
    merged_codes = list(dict.fromkeys([*body.headline_metric_codes, *body.metric_codes]))
    for seq, mcode in enumerate(merged_codes):
        role = "headline" if mcode in body.headline_metric_codes else "core"
        session.add(MetricContainerItem(ontology_id=oid, container_id=c.id, metric_code=mcode, role=role, seq=seq))
    await session.flush()
    return {"id": c.id, "code": c.code, "name": c.name, "metricCodes": merged_codes}


@ontology_router.put("/metric-containers/{code}", summary="更新指标容器及其指标成员")
async def update_container(code: str, body: ContainerUpdateIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "manage")
    oid = require_ontology_id(session)
    row = await session.scalar(select(MetricContainer).where(MetricContainer.ontology_id == oid, MetricContainer.code == code))
    if row is None:
        raise NotFound("指标容器不存在")
    fields = body.model_fields_set
    if "name" in fields and body.name is not None:
        row.name = body.name.strip()
    if "description" in fields and body.description is not None:
        row.description = body.description.strip()
    if "owner" in fields and body.owner is not None:
        row.owner = body.owner.strip()
    if "bound_object_types" in fields and body.bound_object_types is not None:
        row.bound_object_types = list(body.bound_object_types)
    if "default_layout" in fields and body.default_layout is not None:
        row.default_layout = body.default_layout
    if "position" in fields and body.position is not None:
        row.position_json = dict(body.position)
    if "status" in fields and body.status is not None:
        row.status = body.status

    existing_items = list(
        await session.scalars(
            select(MetricContainerItem.metric_code)
            .where(MetricContainerItem.ontology_id == oid, MetricContainerItem.container_id == row.id)
            .order_by(MetricContainerItem.seq, MetricContainerItem.id)
        )
    )
    if "headline_metric_codes" in fields or "metric_codes" in fields:
        headlines = list(body.headline_metric_codes) if ("headline_metric_codes" in fields and body.headline_metric_codes is not None) else list(row.headline_metric_codes or [])
        mcodes = list(body.metric_codes) if ("metric_codes" in fields and body.metric_codes is not None) else existing_items
        merged_codes = list(dict.fromkeys([*headlines, *mcodes]))
        row.headline_metric_codes = headlines
        await session.execute(
            delete(MetricContainerItem).where(
                MetricContainerItem.ontology_id == oid,
                MetricContainerItem.container_id == row.id,
            )
        )
        for seq, mcode in enumerate(merged_codes):
            role = "headline" if mcode in headlines else "core"
            session.add(MetricContainerItem(ontology_id=oid, container_id=row.id, metric_code=mcode, role=role, seq=seq))
    else:
        merged_codes = existing_items

    row.lock_version = int(row.lock_version or 1) + 1
    row.updated_at = clock.now()
    await session.flush()
    return _container_out(row, merged_codes)


@ontology_router.delete("/metric-containers/{code}", summary="删除指标容器")
async def delete_container(code: str, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "manage")
    oid = require_ontology_id(session)
    row = await session.scalar(select(MetricContainer).where(MetricContainer.ontology_id == oid, MetricContainer.code == code))
    if row is None:
        raise NotFound("指标容器不存在")
    await session.delete(row)
    await session.flush()
    return {"deleted": True, "code": code}


@ontology_router.get("/metric-relations", summary="查询指标间语义关系列表")
async def list_metric_relations(
    session: SessionDep,
    user: CurrentUserDep,
    metric_code: str | None = Query(default=None, alias="metricCode"),
    relation_kind: str | None = Query(default=None, alias="relationKind"),
) -> dict[str, Any]:
    check_func(user, "metrics", "view")
    oid = require_ontology_id(session)
    if not await relation_exists(session, "public.metric_relation"):
        return {"items": [], "total": 0}
    stmt = select(MetricRelation).where(MetricRelation.ontology_id == oid)
    if metric_code:
        stmt = stmt.where((MetricRelation.from_metric_code == metric_code) | (MetricRelation.to_metric_code == metric_code))
    if relation_kind:
        stmt = stmt.where(MetricRelation.relation_kind == relation_kind)
    rows = list(await session.scalars(stmt.order_by(MetricRelation.id)))
    items = [_relation_out(r) for r in rows]
    return {"items": items, "total": len(items)}


@ontology_router.post("/metric-relations", summary="创建指标间语义关系（拆解/驱动/制约/派生）", status_code=201)
async def create_metric_relation(body: MetricRelationIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "manage")
    oid = require_ontology_id(session)
    dup = await session.scalar(
        select(MetricRelation).where(
            MetricRelation.ontology_id == oid,
            MetricRelation.from_metric_code == body.from_metric_code,
            MetricRelation.to_metric_code == body.to_metric_code,
            MetricRelation.relation_kind == body.relation_kind,
        )
    )
    if dup is not None:
        raise Conflict("该指标关系已存在", code="DUPLICATE_KEY")
    next_code = await _next_code(session, MetricRelation, oid, "MR-")
    now = clock.now()
    row = MetricRelation(
        ontology_id=oid,
        code=next_code,
        from_metric_code=body.from_metric_code,
        to_metric_code=body.to_metric_code,
        relation_kind=body.relation_kind,
        operator=body.operator.strip(),
        polarity=body.polarity,
        weight=Decimal(str(body.weight)) if body.weight is not None else None,
        expression_note=body.expression_note.strip(),
        auto_derived=False,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return {"id": row.id, "code": row.code, "from": row.from_metric_code, "to": row.to_metric_code, "relationKind": row.relation_kind}


@ontology_router.put("/metric-relations/{code}", summary="更新指标间语义关系")
async def update_metric_relation(code: str, body: MetricRelationUpdateIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "manage")
    oid = require_ontology_id(session)
    row = await session.scalar(select(MetricRelation).where(MetricRelation.ontology_id == oid, MetricRelation.code == code))
    if row is None:
        raise NotFound("指标关系不存在")
    fields = body.model_fields_set
    new_from = body.from_metric_code if ("from_metric_code" in fields and body.from_metric_code is not None) else row.from_metric_code
    new_to = body.to_metric_code if ("to_metric_code" in fields and body.to_metric_code is not None) else row.to_metric_code
    new_kind = body.relation_kind if ("relation_kind" in fields and body.relation_kind is not None) else row.relation_kind
    if (new_from, new_to, new_kind) != (row.from_metric_code, row.to_metric_code, row.relation_kind):
        dup = await session.scalar(
            select(MetricRelation).where(
                MetricRelation.ontology_id == oid,
                MetricRelation.id != row.id,
                MetricRelation.from_metric_code == new_from,
                MetricRelation.to_metric_code == new_to,
                MetricRelation.relation_kind == new_kind,
            )
        )
        if dup is not None:
            raise Conflict("该指标关系已存在", code="DUPLICATE_KEY")
        row.from_metric_code, row.to_metric_code, row.relation_kind = new_from, new_to, new_kind
    if "operator" in fields and body.operator is not None:
        row.operator = body.operator.strip()
    if "polarity" in fields and body.polarity is not None:
        row.polarity = body.polarity
    if "weight" in fields:
        row.weight = Decimal(str(body.weight)) if body.weight is not None else None
    if "expression_note" in fields and body.expression_note is not None:
        row.expression_note = body.expression_note.strip()
    if "status" in fields and body.status is not None:
        row.status = body.status
    row.updated_at = clock.now()
    await session.flush()
    return _relation_out(row)


@ontology_router.delete("/metric-relations/{code}", summary="删除指标间语义关系")
async def delete_metric_relation(code: str, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "manage")
    oid = require_ontology_id(session)
    row = await session.scalar(select(MetricRelation).where(MetricRelation.ontology_id == oid, MetricRelation.code == code))
    if row is None:
        raise NotFound("指标关系不存在")
    await session.delete(row)
    await session.flush()
    return {"deleted": True, "code": code}


@ontology_router.post("/metric-relations:extract-from-formulas", summary="从已有指标公式自动提取派生依赖关系")
async def extract_formula_relations(session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "manage")
    oid = require_ontology_id(session)
    metrics = list(await session.scalars(select(Metric).where(Metric.ontology_id == oid)))
    by_code_or_api = {}
    for m in metrics:
        by_code_or_api[m.code] = m.code
        by_code_or_api[m.api_name] = m.code
    existing_codes = list(
        await session.scalars(
            select(MetricRelation.code).where(MetricRelation.ontology_id == oid, MetricRelation.code.like("MR-AUTO-%"))
        )
    )
    auto_pat = re.compile(r"^MR-AUTO-(\d+)$")
    next_seq = max((int(mt.group(1)) for c in existing_codes if (mt := auto_pat.match(str(c or "")))), default=0)
    created = 0
    now = clock.now()
    for m in metrics:
        if not m.formula:
            continue
        for ref in _FORMULA_METRIC_REF_RE.findall(m.formula):
            target = by_code_or_api.get(ref)
            if not target or target == m.code:
                continue
            exists = await session.scalar(
                select(MetricRelation.id).where(
                    MetricRelation.ontology_id == oid,
                    MetricRelation.from_metric_code == m.code,
                    MetricRelation.to_metric_code == target,
                    MetricRelation.relation_kind == "derived_from",
                )
            )
            if exists is None:
                next_seq += 1
                session.add(
                    MetricRelation(
                        ontology_id=oid,
                        code=f"MR-AUTO-{next_seq:03d}",
                        from_metric_code=m.code,
                        to_metric_code=target,
                        relation_kind="derived_from",
                        operator="公式",
                        polarity="neutral",
                        expression_note=f"自动解析自公式：{m.formula[:120]}",
                        auto_derived=True,
                        created_by=user.id,
                        created_at=now,
                        updated_at=now,
                    )
                )
                created += 1
    await session.flush()
    return {"extractedCount": created}


@ontology_router.get("/metric-container-links", summary="查询指标容器跨容器关联列表")
async def list_container_links(session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "view")
    oid = require_ontology_id(session)
    if not await relation_exists(session, "public.metric_container_link"):
        return {"items": [], "total": 0}
    containers = list(await session.scalars(select(MetricContainer).where(MetricContainer.ontology_id == oid)))
    id_to_code = {c.id: c.code for c in containers}
    rows = list(await session.scalars(select(MetricContainerLink).where(MetricContainerLink.ontology_id == oid).order_by(MetricContainerLink.id)))
    items = [_container_link_out(lk, id_to_code) for lk in rows]
    return {"items": items, "total": len(items)}


@ontology_router.post("/metric-container-links", summary="创建指标容器与容器之间的传导关联", status_code=201)
async def create_container_link(body: ContainerLinkIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "manage")
    oid = require_ontology_id(session)
    src = await session.scalar(select(MetricContainer).where(MetricContainer.ontology_id == oid, MetricContainer.code == body.from_container_code))
    dst = await session.scalar(select(MetricContainer).where(MetricContainer.ontology_id == oid, MetricContainer.code == body.to_container_code))
    if src is None or dst is None:
        raise NotFound("源或目标指标容器不存在")
    if src.id == dst.id:
        raise Conflict("不能将指标容器连接到自身")
    dup = await session.scalar(
        select(MetricContainerLink).where(
            MetricContainerLink.ontology_id == oid,
            MetricContainerLink.from_container_id == src.id,
            MetricContainerLink.to_container_id == dst.id,
            MetricContainerLink.link_kind == body.link_kind,
        )
    )
    if dup is not None:
        raise Conflict("该容器关联已存在", code="DUPLICATE_KEY")
    next_code = await _next_code(session, MetricContainerLink, oid, "MCL-")
    now = clock.now()
    row = MetricContainerLink(
        ontology_id=oid,
        code=next_code,
        from_container_id=src.id,
        to_container_id=dst.id,
        link_kind=body.link_kind,
        label=body.label.strip() or f"{src.name} → {dst.name}",
        description=body.description.strip(),
        polarity=body.polarity,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return {"id": row.id, "code": row.code, "fromContainer": src.code, "toContainer": dst.code, "label": row.label}


@ontology_router.put("/metric-container-links/{code}", summary="更新指标容器跨容器关联")
async def update_container_link(code: str, body: ContainerLinkUpdateIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "manage")
    oid = require_ontology_id(session)
    row = await session.scalar(select(MetricContainerLink).where(MetricContainerLink.ontology_id == oid, MetricContainerLink.code == code))
    if row is None:
        raise NotFound("指标容器关联不存在")
    fields = body.model_fields_set
    src_id = row.from_container_id
    dst_id = row.to_container_id
    if "from_container_code" in fields and body.from_container_code is not None:
        src = await session.scalar(select(MetricContainer).where(MetricContainer.ontology_id == oid, MetricContainer.code == body.from_container_code))
        if src is None:
            raise NotFound("源指标容器不存在")
        src_id = src.id
    if "to_container_code" in fields and body.to_container_code is not None:
        dst = await session.scalar(select(MetricContainer).where(MetricContainer.ontology_id == oid, MetricContainer.code == body.to_container_code))
        if dst is None:
            raise NotFound("目标指标容器不存在")
        dst_id = dst.id
    if src_id == dst_id:
        raise Conflict("不能将指标容器连接到自身")
    new_kind = body.link_kind if ("link_kind" in fields and body.link_kind is not None) else row.link_kind
    if (src_id, dst_id, new_kind) != (row.from_container_id, row.to_container_id, row.link_kind):
        dup = await session.scalar(
            select(MetricContainerLink).where(
                MetricContainerLink.ontology_id == oid,
                MetricContainerLink.id != row.id,
                MetricContainerLink.from_container_id == src_id,
                MetricContainerLink.to_container_id == dst_id,
                MetricContainerLink.link_kind == new_kind,
            )
        )
        if dup is not None:
            raise Conflict("该容器关联已存在", code="DUPLICATE_KEY")
        row.from_container_id, row.to_container_id, row.link_kind = src_id, dst_id, new_kind
    if "label" in fields and body.label is not None:
        row.label = body.label.strip()
    if "description" in fields and body.description is not None:
        row.description = body.description.strip()
    if "polarity" in fields and body.polarity is not None:
        row.polarity = body.polarity
    if "status" in fields and body.status is not None:
        row.status = body.status
    row.updated_at = clock.now()
    await session.flush()
    containers = list(await session.scalars(select(MetricContainer).where(MetricContainer.ontology_id == oid, MetricContainer.id.in_([row.from_container_id, row.to_container_id]))))
    id_to_code = {c.id: c.code for c in containers}
    return _container_link_out(row, id_to_code)


@ontology_router.delete("/metric-container-links/{code}", summary="删除指标容器跨容器关联")
async def delete_container_link(code: str, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "metrics", "manage")
    oid = require_ontology_id(session)
    row = await session.scalar(select(MetricContainerLink).where(MetricContainerLink.ontology_id == oid, MetricContainerLink.code == code))
    if row is None:
        raise NotFound("指标容器关联不存在")
    await session.delete(row)
    await session.flush()
    return {"deleted": True, "code": code}


@qa_router.post(
    "/metric-systems:evaluate",
    summary="批量求值指标树 / 指标网络 / 指标容器全景关联图（含实时求值与权限交集收敛）",
    openapi_extra=readonly_extra("history", "preview"),
)
async def evaluate_metric_system(
    body: EvaluateSystemIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContext = Depends(get_view_context),
) -> dict[str, Any]:
    oid = require_ontology_id(session)
    effective_ctx = ctx if isinstance(ctx, ViewContext) else ViewContext()
    viewer = await _resolve_preview_viewer(session, user, effective_ctx)
    gov_token = _bind_governance_user(session, viewer) if effective_ctx.preview_as else None
    try:
        return await _evaluate_metric_system_for_viewer(body, session, oid, viewer, effective_ctx)
    finally:
        if gov_token is not None:
            _restore_governance_user(session, gov_token)


async def _evaluate_metric_system_for_viewer(
    body: EvaluateSystemIn,
    session: AsyncSession,
    oid: int,
    viewer: CurrentUser,
    effective_ctx: ViewContext,
) -> dict[str, Any]:
    from app.common.auth import row_filter
    from app.modules.governance.catalog import filter_catalog

    # Preserve topology intersection: check metrics:view via check_func; unauthorized viewers still receive
    # topology skeleton with `denied=True, access="denied"` and zero leaked numbers.
    can_view_metrics = False
    try:
        check_func(viewer, "metrics", "view")
        can_view_metrics = True
    except Forbidden:
        can_view_metrics = False

    metrics = list(await session.scalars(select(Metric).where(Metric.ontology_id == oid).order_by(Metric.seq, Metric.id)))
    has_tables = await relation_exists(session, "public.metric_container")
    containers = (
        list(await session.scalars(select(MetricContainer).where(MetricContainer.ontology_id == oid).order_by(MetricContainer.seq, MetricContainer.id)))
        if has_tables else []
    )
    items = (
        list(await session.scalars(select(MetricContainerItem).where(MetricContainerItem.ontology_id == oid).order_by(MetricContainerItem.seq, MetricContainerItem.id)))
        if has_tables else []
    )
    rels = (
        list(await session.scalars(select(MetricRelation).where(MetricRelation.ontology_id == oid, MetricRelation.status == "active").order_by(MetricRelation.id)))
        if has_tables else []
    )
    clinks = (
        list(await session.scalars(select(MetricContainerLink).where(MetricContainerLink.ontology_id == oid, MetricContainerLink.status == "active").order_by(MetricContainerLink.id)))
        if has_tables else []
    )

    # Per-metric governance catalog visibility intersection
    allowed_metric_codes: set[str] = set()
    if can_view_metrics and metrics:
        filtered = await filter_catalog(session, viewer, {"metrics": [{"id": m.code} for m in metrics]})
        allowed_metric_codes = {row["id"] for row in filtered.get("metrics", [])}

    # Map metrics to container-declared bound object types for row-level intersection checks on non-owner members
    metric_bound_objs: dict[str, set[str]] = {}
    if containers and items:
        c_objs = {c.id: list(c.bound_object_types or []) for c in containers}
        for it in items:
            if c_objs.get(it.container_id):
                metric_bound_objs.setdefault(it.metric_code, set()).update(c_objs[it.container_id])

    is_owner = owns_current_workspace(session, viewer)
    obj_access_cache: dict[str, dict | None] = {}

    async def _has_bound_object_access(mcode: str) -> bool:
        if is_owner:
            return True
        bound = metric_bound_objs.get(mcode)
        if not bound:
            return True
        for obj_code in bound:
            if obj_code not in obj_access_cache:
                obj_access_cache[obj_code] = await row_filter(viewer, obj_code)
        return any(not is_deny_all(obj_access_cache[code]) for code in bound)

    # Determine target evaluation set when container_codes filter is provided
    eval_set: set[str] | None = None
    if body.container_codes and containers:
        wanted = set(body.container_codes)
        wanted_cids = {c.id for c in containers if c.code in wanted}
        eval_set = {it.metric_code for it in items if it.container_id in wanted_cids}

    metric_codes = {m.code for m in metrics}
    edges = [
        {
            "code": r.code,
            "from": r.from_metric_code,
            "to": r.to_metric_code,
            "relationKind": r.relation_kind,
            "operator": r.operator,
            "polarity": r.polarity,
            "weight": float(r.weight) if r.weight is not None else None,
            "expressionNote": r.expression_note,
            "autoDerived": r.auto_derived,
        }
        for r in rels
        if r.from_metric_code in metric_codes and r.to_metric_code in metric_codes
    ]

    # Auto-infer formula links when no explicit relations exist yet
    if not edges:
        by_api = {m.api_name: m.code for m in metrics}
        for m in metrics:
            if not m.formula:
                continue
            for ref in _FORMULA_METRIC_REF_RE.findall(m.formula):
                target = ref if ref in metric_codes else by_api.get(ref)
                if target and target != m.code:
                    edges.append({
                        "code": f"AUTO-{m.code}-{target}",
                        "from": m.code,
                        "to": target,
                        "relationKind": "derived_from",
                        "operator": "公式",
                        "polarity": "neutral",
                        "autoDerived": True,
                    })

    if body.mode == "tree" and body.root_metric_code in metric_codes:
        children: dict[str, list[str]] = {}
        for edge in edges:
            children.setdefault(edge["from"], []).append(edge["to"])
        reachable: set[str] = set()
        pending = [body.root_metric_code]
        while pending:
            code = pending.pop()
            if code not in reachable:
                reachable.add(code)
                pending.extend(children.get(code, ()))
        eval_set = reachable if eval_set is None else reachable & eval_set

    snapshot, eval_period, eval_days = _parse_eval_window(body.period, body.days)
    filters = dict(body.filters)
    if body.period and filters.get("period") == body.period:
        filters.pop("period")  # Older canvas clients echo their selected window here.
    norm_filters = _normalize_eval_filters(filters)

    nodes: dict[str, dict[str, Any]] = {}
    for m in metrics:
        if not can_view_metrics or m.code not in allowed_metric_codes or not await _has_bound_object_access(m.code):
            nodes[m.code] = _metric_node(m, denied=True)
            continue
        if eval_set is not None and m.code not in eval_set:
            nodes[m.code] = _metric_node(m, denied=False, allow_stored=False)
            continue
        live_res = await _evaluate_live_metric(
            session,
            viewer,
            m,
            ver=effective_ctx.ver,
            snapshot=snapshot,
            eval_period=eval_period,
            eval_days=eval_days,
            norm_filters=norm_filters,
        )
        if live_res["denied"]:
            nodes[m.code] = _metric_node(m, denied=True)
        else:
            nodes[m.code] = _metric_node(
                m,
                denied=False,
                live_value=live_res["value"],
                live_prev=live_res["prev"],
                is_live=live_res["live"],
                evaluated_at=live_res["evaluatedAt"],
                error=live_res["error"],
                allow_stored=snapshot and not norm_filters and not effective_ctx.ver and (
                    is_owner or all(obj_access_cache[code] is None for code in metric_bound_objs.get(m.code, ()))
                ),
            )
            if live_res.get("drill") is not None:
                nodes[m.code]["drill"] = live_res["drill"]

    # Auto-synthesize virtual containers by `metric_group` if user hasn't created custom containers yet
    container_list: list[dict[str, Any]] = []
    metric_to_containers: dict[str, list[str]] = {}
    if containers:
        by_cid: dict[int, list[str]] = {}
        for it in items:
            by_cid.setdefault(it.container_id, []).append(it.metric_code)
        id_to_code = {c.id: c.code for c in containers}
        for c in containers:
            if body.container_codes and c.code not in body.container_codes:
                continue
            mcodes = [mc for mc in by_cid.get(c.id, []) if mc in nodes]
            for mc in mcodes:
                metric_to_containers.setdefault(mc, []).append(c.code)
            headlines = [nodes[mc] for mc in (c.headline_metric_codes or mcodes[:3]) if mc in nodes][:3]
            tones = [h["tone"] for h in headlines]
            health = "error" if "error" in tones else "warning" if "warning" in tones else "success" if "success" in tones else "default"
            container_list.append({
                "code": c.code,
                "name": c.name,
                "description": c.description,
                "owner": c.owner,
                "boundObjectTypes": c.bound_object_types or [],
                "defaultLayout": c.default_layout,
                "position": c.position_json or {},
                "health": health,
                "headlines": headlines,
                "metricCodes": mcodes,
                "metricCount": len(mcodes),
                "virtual": False,
            })
        explicit_links = [
            {
                "code": lk.code,
                "fromContainer": id_to_code.get(lk.from_container_id, ""),
                "toContainer": id_to_code.get(lk.to_container_id, ""),
                "linkKind": lk.link_kind,
                "label": lk.label,
                "polarity": lk.polarity,
                "explicit": True,
                "bridges": [],
            }
            for lk in clinks
            if id_to_code.get(lk.from_container_id) and id_to_code.get(lk.to_container_id)
        ]
    else:
        grouped: dict[str, list[str]] = {}
        for m in metrics:
            grp = (m.metric_group or "默认指标域").strip()
            grouped.setdefault(grp, []).append(m.code)
        for idx, (grp, mcodes) in enumerate(grouped.items(), start=1):
            ccode = f"VMC-{idx:03d}"
            for mc in mcodes:
                metric_to_containers.setdefault(mc, []).append(ccode)
            headlines = [nodes[mc] for mc in mcodes[:3]]
            tones = [h["tone"] for h in headlines]
            health = "error" if "error" in tones else "warning" if "warning" in tones else "success" if "success" in tones else "default"
            container_list.append({
                "code": ccode,
                "name": grp,
                "description": f"按指标分组自动汇聚（{len(mcodes)} 项）",
                "owner": "",
                "defaultLayout": "tree",
                "position": {},
                "health": health,
                "headlines": headlines,
                "metricCodes": mcodes,
                "metricCount": len(mcodes),
                "virtual": True,
            })
        explicit_links = []

    # Aggregate cross-container metric bridges onto container-to-container links!
    clink_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    explicit_by_pair: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for lk in explicit_links:
        key = (lk["fromContainer"], lk["toContainer"], str(lk.get("linkKind") or ""))
        clink_map[key] = lk
        explicit_by_pair.setdefault((lk["fromContainer"], lk["toContainer"]), []).append(lk)
    for e in edges:
        for fc in metric_to_containers.get(e["from"], []):
            for tc in metric_to_containers.get(e["to"], []):
                if fc == tc:
                    continue
                pair = (fc, tc)
                bridge_entry = {
                    "fromMetric": e["from"],
                    "fromMetricName": nodes[e["from"]]["name"],
                    "toMetric": e["to"],
                    "toMetricName": nodes[e["to"]]["name"],
                    "relationKind": e["relationKind"],
                    "polarity": e["polarity"],
                    "operator": e.get("operator", ""),
                }
                existing_explicit = explicit_by_pair.get(pair)
                if existing_explicit:
                    existing_explicit[0]["bridges"].append(bridge_entry)
                else:
                    bridge_key = (fc, tc, "derived_bridge")
                    if bridge_key not in clink_map:
                        clink_map[bridge_key] = {
                            "code": f"BRIDGE-{fc}-{tc}",
                            "fromContainer": fc,
                            "toContainer": tc,
                            "linkKind": "derived_bridge",
                            "label": "跨容器指标传导",
                            "polarity": e["polarity"],
                            "explicit": False,
                            "bridges": [],
                        }
                    clink_map[bridge_key]["bridges"].append(bridge_entry)

    return {
        "mode": body.mode,
        "rootMetricCode": body.root_metric_code,
        "period": body.period,
        "filters": body.filters,
        "nodes": list(nodes.values()),
        "edges": edges,
        "containers": container_list,
        "containerLinks": list(clink_map.values()),
    }


async def _try_llm_recommend(
    session: AsyncSession,
    objects: list[ObjectType],
    metrics: list[Metric],
    goal: str,
) -> dict[str, Any] | None:
    """Attempt tailored metric hierarchy recommendation via configured fast/qa LLM with strict 10s timeout & JSON check."""
    from app.modules.admin.model_settings import load_model_runtime
    from app.modules.qa.llm import DashScopeLLM, extract_json_object_text

    if not objects and not metrics:
        return None
    try:
        runtime = await load_model_runtime(session, "qa")
    except Exception:
        return None
    api_key = runtime.api_key.get_secret_value() if runtime.api_key else ""
    if not runtime.value.enabled or (runtime.value.auth_mode == "key" and not api_key):
        return None

    obj_summary = [
        {
            "code": o.code,
            "api": o.api_name,
            "name": o.display_name,
            "group": o.obj_group or o.domain or "",
            "properties": [
                {"api": p.api_name, "name": p.display_name, "type": p.data_type, "unit": p.unit or ""}
                for p in (o.properties or [])[:12]
                if not p.is_sensitive and p.visibility != "hidden"
            ],
        }
        for o in objects[:15]
    ]
    metric_summary = [
        {
            "code": m.code,
            "api": m.api_name,
            "name": m.display_name,
            "group": m.metric_group or "",
            "unit": m.unit or "",
            "formula": (m.formula or "")[:160],
        }
        for m in metrics[:24]
    ]

    system_prompt = (
        "你是企业本体指标体系规划专家。仅基于给定的已发布对象类型、属性与已有指标，"
        "结合用户目标，设计一套结构化的指标容器（containers）、指标节点（nodes）、指标拆解/驱动关系（edges）"
        "与跨容器传导关系（containerLinks）。\n"
        "要求：\n"
        "1. 优先复用已有指标编码（recommended=false），只补充有业务依据的缺失核心指标（recommended=true）。\n"
        "2. 严禁虚构不存在的对象类型或属性 API。\n"
        "3. 只返回合法 JSON 对象，结构为：\n"
        '{"containers":[{"code":"REC-MC-01","name":"...","boundObjectTypes":[...],"metricCodes":[...]}],'
        '"nodes":[{"code":"...","name":"...","group":"...","unit":"...","objectType":"...","suggestedFormula":"...","recommended":true}],'
        '"edges":[{"code":"REC-E-1","from":"...","to":"...","relationKind":"decomposes_into|drives|constrains|derived_from","operator":"...","polarity":"positive|negative|neutral"}],'
        '"containerLinks":[{"code":"REC-CL-1","fromContainer":"...","toContainer":"...","linkKind":"upstream_supply|risk_propagation|cost_allocation|goal_alignment|custom","label":"...","polarity":"positive|negative|neutral"}]}'
    )
    user_payload = {
        "goal": (goal or "构建全面可观测的指标体系")[:400],
        "objects": obj_summary,
        "existingMetrics": metric_summary,
    }
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]

    try:
        client = DashScopeLLM(
            api_key,
            runtime.value.model,
            runtime.value.base_url,
            min(float(runtime.value.timeout_sec or 10.0), 10.0),
            fast_model=runtime.value.fast_model,
        )
        llm = client.for_fast_model() if hasattr(client, "for_fast_model") else client
        raw = await asyncio.wait_for(llm.generate_json(messages, thinking="off", max_tokens=2048), timeout=10.0)
        parsed = json.loads(extract_json_object_text(raw))
    except Exception:
        return None

    if not isinstance(parsed, dict):
        return None
    raw_nodes = parsed.get("nodes")
    raw_containers = parsed.get("containers")
    if not isinstance(raw_nodes, list) or not raw_nodes or not isinstance(raw_containers, list) or not raw_containers:
        return None

    existing_by_code = {m.code: m for m in metrics}
    valid_rel_kinds = {"decomposes_into", "drives", "constrains", "derived_from"}
    valid_link_kinds = {"upstream_supply", "risk_propagation", "cost_allocation", "goal_alignment", "custom"}
    valid_polarities = {"positive", "negative", "neutral"}

    clean_nodes: list[dict[str, Any]] = []
    seen_node_codes: set[str] = set()
    for item in raw_nodes[:40]:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip()[:64]
        name = str(item.get("name") or "").strip()[:128]
        if not code or not name or code in seen_node_codes:
            continue
        seen_node_codes.add(code)
        if code in existing_by_code:
            clean_nodes.append({**_metric_node(existing_by_code[code], denied=False), "recommended": False})
        else:
            clean_nodes.append({
                "code": code,
                "name": name,
                "group": str(item.get("group") or "核心业务域")[:64],
                "unit": str(item.get("unit") or "")[:16],
                "version": "推荐",
                "value": None,
                "prev": None,
                "momPct": None,
                "tone": "default",
                "denied": False,
                "access": "allowed",
                "recommended": True,
                "objectType": str(item.get("objectType") or "")[:64] or None,
                "suggestedFormula": str(item.get("suggestedFormula") or "")[:300],
            })
    if not clean_nodes:
        return None

    clean_containers: list[dict[str, Any]] = []
    seen_c_codes: set[str] = set()
    for idx, c in enumerate(raw_containers[:12], start=1):
        if not isinstance(c, dict):
            continue
        ccode = str(c.get("code") or f"REC-MC-{idx:02d}").strip()[:64]
        cname = str(c.get("name") or "").strip()[:128]
        if not ccode or not cname or ccode in seen_c_codes:
            continue
        seen_c_codes.add(ccode)
        mcodes = [str(mc).strip() for mc in (c.get("metricCodes") or []) if str(mc).strip() in seen_node_codes]
        clean_containers.append({
            "code": ccode,
            "name": cname,
            "boundObjectTypes": [str(o).strip() for o in (c.get("boundObjectTypes") or []) if str(o).strip()][:12],
            "metricCodes": list(dict.fromkeys(mcodes)),
            "recommended": True,
        })
    if not clean_containers:
        return None

    clean_edges: list[dict[str, Any]] = []
    for idx, e in enumerate((parsed.get("edges") or [])[:60], start=1):
        if not isinstance(e, dict):
            continue
        fr = str(e.get("from") or "").strip()
        to = str(e.get("to") or "").strip()
        if fr not in seen_node_codes or to not in seen_node_codes or fr == to:
            continue
        rk = str(e.get("relationKind") or "decomposes_into")
        pol = str(e.get("polarity") or "positive")
        clean_edges.append({
            "code": str(e.get("code") or f"REC-E-{idx:02d}")[:64],
            "from": fr,
            "to": to,
            "relationKind": rk if rk in valid_rel_kinds else "decomposes_into",
            "operator": str(e.get("operator") or "")[:16],
            "polarity": pol if pol in valid_polarities else "positive",
            "recommended": True,
        })

    clean_clinks: list[dict[str, Any]] = []
    for idx, lk in enumerate((parsed.get("containerLinks") or [])[:24], start=1):
        if not isinstance(lk, dict):
            continue
        fc = str(lk.get("fromContainer") or "").strip()
        tc = str(lk.get("toContainer") or "").strip()
        if fc not in seen_c_codes or tc not in seen_c_codes or fc == tc:
            continue
        lkind = str(lk.get("linkKind") or "upstream_supply")
        pol = str(lk.get("polarity") or "positive")
        clean_clinks.append({
            "code": str(lk.get("code") or f"REC-CL-{idx:02d}")[:64],
            "fromContainer": fc,
            "toContainer": tc,
            "linkKind": lkind if lkind in valid_link_kinds else "upstream_supply",
            "label": str(lk.get("label") or f"{fc} → {tc}")[:128],
            "polarity": pol if pol in valid_polarities else "positive",
            "recommended": True,
            "bridges": [],
        })

    return {
        "goal": goal,
        "vizType": "metric_tree",
        "source": "llm",
        "nodes": clean_nodes,
        "edges": clean_edges,
        "containers": clean_containers,
        "containerLinks": clean_clinks,
    }


def _structural_recommend(objects: list[ObjectType], metrics: list[Metric], goal: str) -> dict[str, Any]:
    """Domain-agnostic structural metric tree & container recommendation based on published objects, properties & metrics."""
    rec_nodes: list[dict[str, Any]] = []
    rec_edges: list[dict[str, Any]] = []
    rec_containers: list[dict[str, Any]] = []
    existing_by_name = {m.display_name: m for m in metrics}
    seen_codes: set[str] = set()

    for m in metrics[:20]:
        rec_nodes.append({**_metric_node(m, denied=False), "recommended": False})
        seen_codes.add(m.code)

    groups: dict[str, list[ObjectType]] = {}
    for obj in objects[:12]:
        groups.setdefault(obj.obj_group or obj.domain or "核心业务域", []).append(obj)

    for g_idx, (grp, objs) in enumerate(groups.items(), start=1):
        c_code = f"REC-MC-{g_idx:02d}"
        c_metrics: list[str] = []
        root_code = f"REC-ROOT-{g_idx:02d}"
        root_name = f"{grp}综合健康度"
        if root_name in existing_by_name:
            root_code = existing_by_name[root_name].code
        elif root_code not in seen_codes:
            seen_codes.add(root_code)
            rec_nodes.append({
                "code": root_code,
                "name": root_name,
                "group": grp,
                "unit": "%",
                "version": "推荐",
                "value": None,
                "prev": None,
                "momPct": None,
                "tone": "default",
                "denied": False,
                "access": "allowed",
                "recommended": True,
                "suggestedFormula": "按域内关键效率与异常指标加权合成",
            })
        c_metrics.append(root_code)

        for obj in objs[:4]:
            m_code = f"REC-CNT-{obj.code}"
            m_name = f"{obj.display_name}总量"
            if m_name in existing_by_name:
                target_code = existing_by_name[m_name].code
            else:
                target_code = m_code
                if target_code not in seen_codes:
                    seen_codes.add(target_code)
                    rec_nodes.append({
                        "code": target_code,
                        "name": m_name,
                        "group": grp,
                        "unit": "个",
                        "version": "推荐",
                        "value": None,
                        "prev": None,
                        "momPct": None,
                        "tone": "default",
                        "denied": False,
                        "access": "allowed",
                        "recommended": True,
                        "objectType": obj.code,
                        "suggestedFormula": f"COUNT({obj.api_name})",
                    })
            c_metrics.append(target_code)
            rec_edges.append({
                "code": f"REC-E-{root_code}-{target_code}",
                "from": root_code,
                "to": target_code,
                "relationKind": "decomposes_into",
                "operator": "组成",
                "polarity": "positive",
                "recommended": True,
            })

            # Recommend an aggregate metric for the first public numeric property on this object
            num_prop = next(
                (
                    p for p in (obj.properties or [])
                    if not p.is_sensitive
                    and p.visibility != "hidden"
                    and not p.is_pk
                    and p.data_type in ("decimal", "number", "float", "double", "integer", "int")
                ),
                None,
            )
            if num_prop is not None:
                agg_code = f"REC-SUM-{obj.code}-{num_prop.api_name}"[:64]
                agg_name = f"{obj.display_name}{num_prop.display_name}汇总"
                if agg_name not in existing_by_name and agg_code not in seen_codes:
                    seen_codes.add(agg_code)
                    rec_nodes.append({
                        "code": agg_code,
                        "name": agg_name,
                        "group": grp,
                        "unit": num_prop.unit or "",
                        "version": "推荐",
                        "value": None,
                        "prev": None,
                        "momPct": None,
                        "tone": "default",
                        "denied": False,
                        "access": "allowed",
                        "recommended": True,
                        "objectType": obj.code,
                        "suggestedFormula": f"SUM({obj.api_name}.{num_prop.api_name})",
                    })
                    c_metrics.append(agg_code)
                    rec_edges.append({
                        "code": f"REC-E-{root_code}-{agg_code}"[:64],
                        "from": root_code,
                        "to": agg_code,
                        "relationKind": "drives",
                        "operator": "驱动",
                        "polarity": "positive",
                        "recommended": True,
                    })

        rec_containers.append({
            "code": c_code,
            "name": f"{grp}指标容器",
            "boundObjectTypes": [o.code for o in objs],
            "metricCodes": list(dict.fromkeys(c_metrics)),
            "recommended": True,
        })

    # Link adjacent containers to illustrate cross-domain flow
    rec_clinks = []
    for i in range(len(rec_containers) - 1):
        rec_clinks.append({
            "code": f"REC-CL-{i + 1}",
            "fromContainer": rec_containers[i]["code"],
            "toContainer": rec_containers[i + 1]["code"],
            "linkKind": "upstream_supply",
            "label": f"{rec_containers[i]['name']} → {rec_containers[i + 1]['name']}",
            "polarity": "positive",
            "recommended": True,
            "bridges": [],
        })

    return {
        "goal": goal,
        "vizType": "metric_tree",
        "source": "structural",
        "nodes": rec_nodes,
        "edges": rec_edges,
        "containers": rec_containers,
        "containerLinks": rec_clinks,
    }


@qa_router.post(
    "/metric-systems:recommend",
    summary="基于当前本体对象与已有指标推荐结构化指标树与容器体系（优先模型生成，无模型无缝降级）",
    openapi_extra=readonly_extra("history", "preview"),
)
async def recommend_metric_system(
    body: RecommendSystemIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContext = Depends(get_view_context),
) -> dict[str, Any]:
    """Generate a domain-agnostic structured metric tree & container recommendation based on current published ontology objects & metrics."""
    from app.modules.governance.catalog import filter_catalog

    effective_ctx = ctx if isinstance(ctx, ViewContext) else ViewContext()
    viewer = await _resolve_preview_viewer(session, user, effective_ctx)
    check_func(viewer, "metrics", "view")

    oid = require_ontology_id(session)
    gov_token = _bind_governance_user(session, viewer) if effective_ctx.preview_as else None
    try:
        objects = list(await session.scalars(select(ObjectType).where(ObjectType.ontology_id == oid).order_by(ObjectType.seq, ObjectType.id)))
        metrics = list(await session.scalars(select(Metric).where(Metric.ontology_id == oid).order_by(Metric.seq, Metric.id)))

        # Governance catalog intersection so restricted objects/metrics are never leaked to LLM or caller
        filtered = await filter_catalog(
            session,
            viewer,
            {
                "objects": [{"id": o.code} for o in objects],
                "metrics": [{"id": m.code} for m in metrics],
            },
        )
        allowed_objs = {row["id"] for row in filtered.get("objects", [])}
        allowed_metrics = {row["id"] for row in filtered.get("metrics", [])}
        visible_objects = [o for o in objects if o.code in allowed_objs]
        visible_metrics = [m for m in metrics if m.code in allowed_metrics]

        llm_rec = await _try_llm_recommend(session, visible_objects, visible_metrics, body.goal)
        if llm_rec is not None:
            return llm_rec
        return _structural_recommend(visible_objects, visible_metrics, body.goal)
    finally:
        if gov_token is not None:
            _restore_governance_user(session, gov_token)

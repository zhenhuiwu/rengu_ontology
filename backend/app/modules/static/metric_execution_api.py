"""Capture and replay real metric execution inputs without reconstructing uncaptured history."""

import hashlib
import json
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import ConfigDict, Field
from sqlalchemy import select, text

from app.common.auth import CurrentUserDep, check_func
from app.common.context import ViewContextDep, readonly_extra
from app.common.ontology import require_ontology_id
from app.common.source_read import capture, snapshot
from app.core import clock
from app.core.config import get_settings
from app.core.errors import AppError, Forbidden, NotFound
from app.core.schema import ApiModel, display_time
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.data.secrets import decrypt_password, encrypt_password
from app.modules.qa.metric_query import MetricQueryIn, public_metric_rows
from app.modules.qa.readonly import shared_local_reads
from app.modules.static.metric_drill import DrilldownIn, run_drilldown
from app.modules.static.metric_execution_contract import capture_execution_contract, resolve_metric_revision, validate_execution_contract
from app.modules.static.metric_execution_models import MetricInputSnapshot
from app.modules.static.metric_inputs import MAX_INPUT_BYTES, authorization, canonical, decode_value, unavailable
from app.modules.static.metric_trial import evaluate_metric

router = APIRouter(tags=["metric-executions"], dependencies=[
    Depends(require_api_scope("meta:read")), Depends(require_api_scope("objects:read")),
])


class ReplayIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    page: int = Field(1, strict=True, ge=1)
    size: int = Field(10, strict=True, ge=1, le=200)


def authorize_request(session, request, user):
    if not request.headers.get("X-Ontology-Id"):
        raise unavailable("执行输入接口必须显式携带X-Ontology-Id")
    check_func(user, "metrics", "view")
    session.info["data_purpose"] = request.headers.get("X-Data-Purpose") or None
    purpose = session.info["data_purpose"]
    if purpose and (len(purpose) > 128 or any(ord(char) < 32 for char in purpose)):
        raise unavailable("数据用途必须为有效的128字符以内编码")


async def available(session, request, user):
    authorize_request(session, request, user)
    if not await session.scalar(text("SELECT to_regclass('public.metric_input_snapshot') IS NOT NULL")):
        raise AppError("指标输入快照存储尚未升级，请应用gap_0064后重新捕获；旧执行没有历史输入",
                       code="METRIC_INPUT_STORAGE_UNAVAILABLE", status_code=503)


def public(row):
    return {"executionId": row.id, "metricId": row.metric_code, "metricVersion": row.metric_version,
            "capturedAt": display_time(row.captured_at, "timestamp"), "inputDigest": row.input_digest,
            "proof": {key: value for key, value in row.proof.items() if key != "authorizationDigest"}}


def paged(result, page, size):
    start = (page - 1) * size
    return {**result, "rows": public_metric_rows(result["rows"][start:start + size]), "total": len(result["rows"]),
            "page": page, "size": size}


@router.post("/metrics/{id}/drilldown", openapi_extra=readonly_extra("history", "preview"))
async def metric_drilldown(id: str, body: DrilldownIn, request: Request, session: SessionDep,
                           user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.qa.service import effective_viewer

    if body.execution_id:
        await available(session, request, user)
    else:
        authorize_request(session, request, user)
    if ctx.ver and body.query.release_version and ctx.ver != body.query.release_version:
        raise unavailable("页面历史版本与下钻查询发布版本不一致")
    viewer = (await effective_viewer(session, user, ctx))[2] if ctx.preview_as else user
    if body.execution_id and viewer.id != user.id:
        raise Forbidden("固定执行输入属于实际捕获账号")
    session.info["governance_user"] = viewer
    result = await run_drilldown(session, viewer, id, body, release_version=ctx.ver)
    return {**result, "historical": result["historical"] or ctx.read_only}


@router.post("/metrics/{id}/executions", openapi_extra=readonly_extra("history"))
async def capture_metric(id: str, body: MetricQueryIn, request: Request, session: SessionDep,
                         user: CurrentUserDep, ctx: ViewContextDep):
    await available(session, request, user)
    if ctx.preview_as:
        raise Forbidden("固定执行输入需要真实调用者身份")
    if ctx.ver and body.release_version and ctx.ver != body.release_version:
        raise unavailable("页面历史版本与查询发布版本不一致")
    metric = await resolve_metric_revision(session, user, id, body.metric_version, body.release_version or ctx.ver)
    if metric.get("executionContract") is None:
        metric["executionContract"] = await capture_execution_contract(session, user, metric)
    params = {"days": body.days, "period": body.period, "snapshot": body.snapshot,
              "at": body.at or (None if body.snapshot else clock.now()),
              "timezone": get_settings().display_tz, "group_by": body.group_by, "filters": body.filters}
    inputs = {}
    session.info["metric_input_capture"] = inputs
    session.info["metric_read_as_of"] = body.as_of
    try:
        with capture(session):
            async with shared_local_reads(session):
                result = await evaluate_metric(session, user, metric["id"], _definition=metric, **params)
            source_read = snapshot(session)
    finally:
        session.info.pop("metric_input_capture", None)
        session.info.pop("metric_read_as_of", None)
    if not inputs or not source_read:
        raise unavailable("本次执行没有捕获完整真实输入和来源证明")
    if params["filters"]:
        from app.modules.qa.federated_query import _typed

        dimensions = {item["id"]: item["type"] for item in result.get("dimensions", [])}
        params["filters"] = {key: [_typed(value, dimensions[key]) for value in values]
                             for key, values in params["filters"].items()}
    auth = authorization(user, session.info.get("data_purpose"))
    payload = {"schema": 1, "ontologyId": require_ontology_id(session), "definition": metric,
               "params": params, "asOf": body.as_of, "inputs": inputs, "sourceRead": source_read, "authorizationDigest": auth}
    encoded = canonical(payload)
    if len(encoded.encode("utf-8")) > MAX_INPUT_BYTES:
        raise unavailable("指标完整执行快照超过8MB，未保存不完整历史输入")
    proof = {"schema": 1, "complete": True, "authorizationDigest": auth,
             "definitionDigest": metric["executionContract"]["digest"], "sourceRead": source_read,
             "inputs": [{"objectType": item["objectType"], "alias": alias,
                         "rowCount": len(item["rows"]), "columns": item["columns"], "bound": item.get("bound")}
                        for leaf in inputs.values() for alias, item in leaf.items()]}
    row = MetricInputSnapshot(id=str(uuid4()), ontology_id=require_ontology_id(session), metric_code=metric["id"],
        metric_version=metric["version"], actor_id=user.id, purpose=session.info.get("data_purpose"),
        captured_at=clock.now(), input_digest=hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        payload_cipher=encrypt_password(encoded), proof=proof)
    session.add(row)
    await session.flush()
    return paged({**result, **public(row), "dataMode": "execution_snapshot",
                  "execution": {**(result.get("execution") or {}), "dataMode": "execution_snapshot", "complete": True}},
                 body.page, body.size)


@router.get("/metrics/{id}/executions", openapi_extra=readonly_extra("history"))
async def list_executions(id: str, request: Request, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    await available(session, request, user)
    if ctx.preview_as:
        raise Forbidden("固定执行输入列表需要真实调用者身份")
    metric = await resolve_metric_revision(session, user, id)
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    await enforce(session, user, [identity("metric", metric["id"])], "read", unmasked=True)
    rows = list(await session.scalars(select(MetricInputSnapshot).where(
        MetricInputSnapshot.ontology_id == require_ontology_id(session), MetricInputSnapshot.metric_code == metric["id"],
        MetricInputSnapshot.actor_id == user.id,
        MetricInputSnapshot.purpose == session.info.get("data_purpose"),
    ).order_by(MetricInputSnapshot.captured_at.desc(), MetricInputSnapshot.id.desc()).limit(100)))
    auth = authorization(user, session.info.get("data_purpose"))
    return {"items": [{key: value for key, value in public(row).items() if key != "proof"}
                      for row in rows if row.proof.get("authorizationDigest") == auth],
            "scope": "当前调用者与用途下最近100次真实捕获；未捕获历史无法重建"}


async def load_execution(id, execution_id, session, user):
    row = await session.scalar(select(MetricInputSnapshot).where(
        MetricInputSnapshot.id == execution_id, MetricInputSnapshot.ontology_id == require_ontology_id(session),
        MetricInputSnapshot.metric_code == id, MetricInputSnapshot.actor_id == user.id,
    ))
    if row is None:
        raise NotFound("没有当前调用者实际捕获的该指标执行输入")
    auth = authorization(user, session.info.get("data_purpose"))
    if row.purpose != session.info.get("data_purpose") or row.proof.get("authorizationDigest") != auth:
        raise Forbidden("当前调用者、用途或行级授权与捕获时不一致，固定输入结果已隐藏")
    plain = decrypt_password(row.payload_cipher)
    if plain is None or hashlib.sha256(plain.encode("utf-8")).hexdigest() != row.input_digest:
        raise unavailable("执行输入密文或摘要不可用，请恢复原加密密钥后核对原执行")
    try:
        payload = decode_value(json.loads(plain))
    except (ValueError, TypeError, KeyError):
        raise unavailable("执行输入格式不完整，不能读取当前行补造历史") from None
    if (not isinstance(payload, dict) or payload.get("schema") != 1
            or payload.get("ontologyId") != require_ontology_id(session) or payload.get("authorizationDigest") != auth
            or not isinstance(payload.get("definition"), dict) or payload["definition"].get("id") != row.metric_code
            or not isinstance(payload.get("params"), dict) or not isinstance(payload.get("inputs"), dict)
            or not isinstance(payload.get("sourceRead"), dict)):
        raise unavailable("执行输入身份或授权证明不完整")
    if set(payload["params"]) != {"days", "period", "snapshot", "at", "timezone", "group_by", "filters"}:
        raise unavailable("固定执行参数合同不完整，不能使用当前配置补造历史")
    await validate_execution_contract(session, user, payload["definition"])
    return payload, row


@router.post("/metrics/{id}/executions/{execution_id}/replay", openapi_extra=readonly_extra("history"))
async def replay_metric(id: str, execution_id: str, body: ReplayIn, request: Request, session: SessionDep,
                        user: CurrentUserDep):
    await available(session, request, user)
    payload, row = await load_execution(id, execution_id, session, user)
    metric = payload["definition"]
    session.info["metric_input_replay"] = payload["inputs"]
    session.info["metric_read_as_of"] = payload.get("asOf")
    try:
        result = await evaluate_metric(session, user, metric["id"], _definition=metric, **payload["params"])
    finally:
        session.info.pop("metric_input_replay", None)
        session.info.pop("metric_read_as_of", None)
    return paged({**result, **public(row), "dataMode": "execution_snapshot",
                  "execution": {**(result.get("execution") or {}), "dataMode": "execution_snapshot", "complete": True},
                  "scope": "固定执行输入重算 · 原始查询参数 · 当前授权复核",
                  "sourceRead": payload["sourceRead"]}, body.page, body.size)

"""动作类型只读接口（action-event-api §3.1），挂在 /api/ontology/v1。

全部支持 `?ver=`（读发布快照）和 `?previewAs=`（只读；行级过滤对定义类数据不适用）。
功能权限：action-types · view。
"""

import time
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Path, Query
from pydantic import ConfigDict, Field, model_validator
from sqlalchemy import select

from app.common.auth import CurrentUser, CurrentUserDep, check_func, require_func, resolve_user
from app.common.context import ViewContext, ViewContextDep, get_view_context, readonly_extra
from app.common.ontology import require_ontology_id
from app.common.pagination import MAX_PAGE_SIZE, Page, PageParams
from app.core.errors import AppError, Forbidden, NotFound
from app.core.schema import ApiModel
from app.core.schema_probe import relation_exists
from app.db.session import SessionDep
from app.modules.action.checker import DatabaseSubmissionChecker, definition
from app.modules.action.models import ActionType
from app.modules.action.schemas import (
    ActionTypeDetailOut,
    ActionTypeListOut,
    ActionTypeOut,
    CriterionOut,
    DryRunIn,
    DryRunOut,
    ItemsOut,
    ParamOut,
    RunDailyOut,
    TypeVersionOut,
    UsedByOut,
    WritebackOut,
)
from app.modules.action.service import ActionTypeService, run_daily
from app.modules.admin.api_keys import require_api_scope

_ACTION_TYPES_VIEW = [Depends(require_func("action-types", "view"))]
router = APIRouter(tags=["action"])


def _check_prefetch_access(user: CurrentUser) -> None:
    """Allow operational callers (`action-center:view`, `qa-workbench:view`, `actions:execute`) and `action-types:view`."""
    ranks = {"none": 0, "view": 1, "manage": 2}
    for page_key in ("action-types", "action-center", "qa-workbench"):
        actual = user.func.get(page_key, "none")
        if isinstance(actual, str) and ranks.get(actual, 0) >= 1:
            return
    if user.func.get("actions") in ("execute", "manage", "view"):
        return
    if user.api_scopes and "actions:execute" in user.api_scopes:
        return
    raise Forbidden(
        "没有执行动作前置信息获取的操作权限",
        details={"required": ["action-types:view", "action-center:view", "qa-workbench:view", "actions:execute"]},
    )


class ActionTypeDetailWithPrefetchOut(ActionTypeDetailOut):
    prefetch_enrichments: list[dict[str, Any]] | None = None


class PrefetchEnrichmentItem(ApiModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    id: str | None = Field(default=None, max_length=64)
    alias: str | None = Field(default=None, max_length=64)
    title: str = Field(default="", max_length=128)
    system_code: str | None = Field(default=None, max_length=64)
    operation_code: str | None = Field(default=None, max_length=64)
    connector_op: str | None = Field(default=None, max_length=128)
    input_mapping: dict[str, Any] = Field(default_factory=dict)
    inputs: dict[str, Any] | None = None
    timeout_ms: int = Field(default=8000, ge=500, le=60000)
    required: bool = False
    ui_card: dict[str, Any] | None = None
    param_bindings: dict[str, Any] | None = None

    @model_validator(mode="after")
    def resolve_target_op(self) -> "PrefetchEnrichmentItem":
        sys_code = (self.system_code or "").strip()
        op_code = (self.operation_code or "").strip()
        if (not sys_code or not op_code) and self.connector_op and "." in self.connector_op:
            sys_code, op_code = (p.strip() for p in self.connector_op.split(".", 1))
        if not sys_code or not op_code:
            raise ValueError("预取项须指定 systemCode 与 operationCode（或 connectorOp）")
        self.system_code = sys_code
        self.operation_code = op_code
        self.connector_op = f"{sys_code}.{op_code}"
        return self


class PrefetchConfigIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    prefetch_enrichments: list[PrefetchEnrichmentItem] = Field(default_factory=list, max_length=12)


class PrefetchRunIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    object_id: str | None = Field(default=None, max_length=128)
    obj_id: str | None = Field(default=None, max_length=128)
    obj_kind: str | None = Field(default=None, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    object_values: dict[str, Any] | None = None

    @property
    def resolved_object_id(self) -> str | None:
        return (self.object_id or self.obj_id or "").strip() or None


def _normalize_enrichment_item(item: PrefetchEnrichmentItem, idx: int) -> dict[str, Any]:
    alias = (item.alias or item.id or f"prefetch_{idx + 1}").strip()
    sys_code = (item.system_code or "").strip()
    op_code = (item.operation_code or "").strip()
    title = (item.title or "").strip() or f"{sys_code}.{op_code}"
    input_mapping = dict(item.input_mapping or item.inputs or {})
    out: dict[str, Any] = {
        "id": (item.id or alias).strip(),
        "alias": alias,
        "title": title,
        "systemCode": sys_code,
        "operationCode": op_code,
        "connectorOp": f"{sys_code}.{op_code}",
        "inputMapping": input_mapping,
        "inputs": dict(input_mapping),
        "timeoutMs": item.timeout_ms,
        "required": item.required,
    }
    if item.ui_card is not None:
        out["uiCard"] = item.ui_card
    if item.param_bindings is not None:
        out["paramBindings"] = item.param_bindings
    return out


def _mirror_enrichment_inputs(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    mirrored: list[dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        mapping = dict(raw.get("inputMapping") if isinstance(raw.get("inputMapping"), dict) else (raw.get("inputs") if isinstance(raw.get("inputs"), dict) else {}))
        mirrored.append({**raw, "inputMapping": mapping, "inputs": dict(mapping)})
    return mirrored


def _resolve_prefetch_inputs(
    raw_mapping: dict[str, Any],
    object_values: dict[str, Any],
    params: dict[str, Any],
    object_id: str | None,
) -> dict[str, Any]:
    from app.modules.models.adapters import extract_json_path, render_template

    ctx = {"object": object_values, "params": params, "objectId": object_id}
    resolved: dict[str, Any] = {}
    for k, src in (raw_mapping or {}).items():
        if isinstance(src, str):
            s = src.strip()
            if s == "objectId":
                resolved[k] = object_id
            elif s.startswith("params."):
                resolved[k] = extract_json_path(params, s[7:])
            elif s.startswith("object."):
                # Preserve `object.<prop>` for single-level keys or pre-resolve nested paths cleanly
                sub = s[7:]
                resolved[k] = f"object.{sub}" if "." not in sub else extract_json_path(object_values, sub)
            elif "{{" in s and "}}" in s:
                resolved[k] = render_template(s, ctx)
            else:
                resolved[k] = src
        elif isinstance(src, (dict, list)):
            resolved[k] = render_template(src, ctx)
        else:
            resolved[k] = src
    return resolved


@router.get("/action-execution-options", dependencies=_ACTION_TYPES_VIEW, summary="已发布的受控操作与副作用映射候选")
async def get_execution_options(session: SessionDep, ctx: ViewContextDep) -> dict:
    from app.modules.action.execution_options import execution_options

    # Editing binds current published definitions; a historical view cannot retarget execution.
    if ctx.ver or ctx.preview_as:
        from app.core.errors import AppError

        raise AppError("历史或预览视图不能编辑执行映射", code="READ_ONLY_VIEW", status_code=409)
    return await execution_options(session)


@router.post(
    "/action-types/{type_id}:dry-run",
    response_model=DryRunOut,
    # Machine callers: API key scope actions:dry-run + per-key action type allowlist.
    dependencies=[*_ACTION_TYPES_VIEW, Depends(require_api_scope("actions:dry-run", action_type="{type_id}"))],
    openapi_extra=readonly_extra("history"),
    summary="只读校验真实提交条件，不调用外部或创建动作",
)
async def dry_run(
    type_id: Annotated[str, Path(pattern=r"^[^\x00]+$", max_length=64)],
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    body: DryRunIn = Body(default_factory=DryRunIn),
    view: str = "published",
    cr: str | None = Query(None, max_length=64),
) -> dict:
    if cr is not None and "\x00" in cr:
        from app.core.errors import AppError

        raise AppError("变更单编号无效", code="VALIDATION_FAILED", status_code=422)
    value = await definition(session, type_id, ctx, view, cr)
    if bool(body.obj_kind) != bool(body.obj_id) or (
        body.obj_kind is not None and body.obj_kind != value.get("targetKind")
    ):
        from app.core.errors import AppError

        raise AppError("目标对象须完整指定且匹配动作定义", code="VALIDATION_FAILED", status_code=422)
    return await DatabaseSubmissionChecker(session, user).run(
        value,
        {"params": body.params, "objKind": body.obj_kind, "objId": body.obj_id, "alertId": body.alert_id},
    )


@router.post(
    "/action-types/{type_id}:prefetch",
    dependencies=[Depends(require_api_scope("actions:execute", action_type="{type_id}"))],
    openapi_extra=readonly_extra("history", "preview"),
    summary="执行动作前置信息获取（预取外部决策辅助信息与参数预填）",
)
async def prefetch_action_context(
    type_id: Annotated[str, Path(pattern=r"^[^\x00]+$", max_length=64)],
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContext = Depends(get_view_context),
    body: PrefetchRunIn = Body(default_factory=PrefetchRunIn),
) -> dict[str, Any]:
    from app.modules.functions.ontology_sdk import OntologySdk
    from app.modules.integration.protocol_transports import execute_action_prefetches

    _check_prefetch_access(user)
    effective_ctx = ctx if isinstance(ctx, ViewContext) else ViewContext()
    if effective_ctx.preview_as:
        check_func(user, "roles", "manage")
        effective_viewer = await resolve_user(session, effective_ctx.preview_as)
    else:
        effective_viewer = user

    at = await session.scalar(
        select(ActionType).where(ActionType.code == type_id, ActionType.retired_release_id.is_(None))
    )
    if at is None:
        raise NotFound("动作类型不存在", details={"id": type_id})

    info = getattr(session, "info", None)
    had_prev_gov = isinstance(info, dict) and "governance_user" in info
    prev_gov = info.get("governance_user") if isinstance(info, dict) else None
    if isinstance(info, dict) and effective_ctx.preview_as:
        info["governance_user"] = effective_viewer

    try:
        target_obj_id = body.resolved_object_id
        target_kind = (body.obj_kind or at.target_kind or "").strip() or None
        object_values: dict[str, Any] = dict(body.object_values or {})
        if target_obj_id and target_kind:
            try:
                loaded = await OntologySdk(session, effective_viewer).get_object(target_kind, target_obj_id)
                if isinstance(loaded, dict):
                    object_values = {**loaded, **object_values}
            except Exception:
                pass
        if target_obj_id:
            object_values.setdefault("id", target_obj_id)

        raw_enrichments = list(at.prefetch_enrichments_json or [])
        items: list[dict[str, Any]] = []
        all_cards: list[dict[str, Any]] = []
        merged_defaults: dict[str, Any] = {}
        merged_options: dict[str, list[Any]] = {}
        merged_prefetch: dict[str, Any] = {}

        for idx, spec in enumerate(raw_enrichments[:12]):
            if not isinstance(spec, dict):
                continue
            sys_code = str(spec.get("systemCode") or "").strip()
            op_code = str(spec.get("operationCode") or "").strip()
            conn_op = str(spec.get("connectorOp") or "").strip()
            if (not sys_code or not op_code) and "." in conn_op:
                sys_code, op_code = (p.strip() for p in conn_op.split(".", 1))
            if not sys_code or not op_code:
                continue

            item_id = str(spec.get("id") or spec.get("alias") or f"prefetch_{idx + 1}").strip()
            alias = str(spec.get("alias") or item_id).strip()
            title = str(spec.get("title") or (spec.get("uiCard") or {}).get("title") or f"{sys_code}.{op_code}").strip()
            required = bool(spec.get("required", False))
            raw_mapping = spec.get("inputMapping") if isinstance(spec.get("inputMapping"), dict) else (
                spec.get("inputs") if isinstance(spec.get("inputs"), dict) else {}
            )
            mapped_inputs = _resolve_prefetch_inputs(raw_mapping, object_values, body.params, target_obj_id)
            ui_card = spec.get("uiCard") if isinstance(spec.get("uiCard"), dict) else {"title": title, "fields": []}
            param_bindings = spec.get("paramBindings") if isinstance(spec.get("paramBindings"), dict) else {}

            pf_spec: dict[str, Any] = {
                "alias": alias,
                "connectorOp": f"{sys_code}.{op_code}",
                "inputs": mapped_inputs,
                "uiCard": ui_card,
                "paramBindings": param_bindings,
            }
            raw_timeout_ms = spec.get("timeoutMs") if spec.get("timeoutMs") is not None else spec.get("timeout_ms")
            if raw_timeout_ms is not None:
                pf_spec["timeoutMs"] = raw_timeout_ms
            started = time.monotonic()
            try:
                pf_out = await execute_action_prefetches(session, effective_viewer, [pf_spec], object_values)
                latency_ms = max(0, int((time.monotonic() - started) * 1000))
                card = (pf_out.get("cards") or [{}])[0]
                data = (pf_out.get("preFetch") or {}).get(alias)
                ok = bool(card.get("ok", True))
                err_msg = card.get("errorMessage")
                items.append({
                    "id": item_id,
                    "alias": alias,
                    "title": card.get("title") or title,
                    "ok": ok,
                    "data": data,
                    "error": err_msg,
                    "latencyMs": latency_ms,
                    "systemCode": sys_code,
                    "operationCode": op_code,
                    "required": required,
                    "degraded": bool(card.get("degraded", False)),
                    "protocol": card.get("protocol"),
                    "fetchedAt": card.get("fetchedAt"),
                    "fields": card.get("fields") or [],
                })
                all_cards.extend(pf_out.get("cards") or [])
                merged_defaults.update(pf_out.get("paramDefaults") or {})
                merged_options.update(pf_out.get("paramOptions") or {})
                merged_prefetch.update(pf_out.get("preFetch") or {})
            except Exception as err:
                latency_ms = max(0, int((time.monotonic() - started) * 1000))
                err_msg = err.message if isinstance(err, AppError) else str(err)[:240]
                items.append({
                    "id": item_id,
                    "alias": alias,
                    "title": title,
                    "ok": False,
                    "data": None,
                    "error": err_msg,
                    "latencyMs": latency_ms,
                    "systemCode": sys_code,
                    "operationCode": op_code,
                    "required": required,
                    "degraded": True,
                    "protocol": None,
                    "fetchedAt": None,
                    "fields": [],
                })
                all_cards.append({
                    "id": item_id,
                    "alias": alias,
                    "title": title,
                    "systemCode": sys_code,
                    "operationCode": op_code,
                    "ok": False,
                    "degraded": True,
                    "required": required,
                    "protocol": None,
                    "fetchedAt": None,
                    "error": err_msg,
                    "errorMessage": err_msg,
                    "fields": [],
                    "raw": None,
                })
                merged_prefetch[alias] = None

        return {
            "items": items,
            "hasErrors": any(not it["ok"] for it in items),
            "cards": all_cards,
            "paramDefaults": merged_defaults,
            "paramOptions": merged_options,
            "preFetch": merged_prefetch,
        }
    finally:
        if isinstance(info, dict) and effective_ctx.preview_as:
            if had_prev_gov:
                info["governance_user"] = prev_gov
            else:
                info.pop("governance_user", None)


@router.put(
    "/action-types/{type_id}/prefetch-config",
    dependencies=_ACTION_TYPES_VIEW,
    summary="保存动作前置信息获取配置（prefetchEnrichments）",
)
async def save_prefetch_config(
    type_id: Annotated[str, Path(pattern=r"^[^\x00]+$", max_length=64)],
    body: PrefetchConfigIn,
    session: SessionDep,
    user: CurrentUserDep,
) -> dict[str, Any]:
    from app.modules.integration.models import ExtSystem
    from app.modules.integration.protocol_transports import ExtOperation

    check_func(user, "action-types", "manage")
    if user.ontology_role not in ("owner", "editor"):
        raise AppError("当前本体工作空间为只读，不能修改动作预取配置", code="READONLY", status_code=403)
    at = await session.scalar(
        select(ActionType).where(ActionType.code == type_id, ActionType.retired_release_id.is_(None))
    )
    if at is None:
        raise NotFound("动作类型不存在", details={"id": type_id})
    normalized = [_normalize_enrichment_item(item, idx) for idx, item in enumerate(body.prefetch_enrichments)]
    if normalized and await relation_exists(session, "public.ext_operation"):
        oid = require_ontology_id(session)
        for entry in normalized:
            sys_code = entry["systemCode"]
            op_code = entry["operationCode"]
            op = await session.scalar(
                select(ExtOperation)
                .join(ExtSystem, ExtSystem.id == ExtOperation.sys_id)
                .where(
                    ExtOperation.ontology_id == oid,
                    ExtSystem.ontology_id == oid,
                    ExtSystem.code == sys_code,
                    ExtOperation.code == op_code,
                )
            )
            if op is not None and op.purpose not in ("fetch", "probe"):
                raise AppError(
                    f"动作前置预取仅允许绑定只读操作（fetch / probe），禁止绑定 {sys_code}.{op_code}（用途：{op.purpose}）",
                    code="PREFETCH_PURPOSE_INVALID",
                    status_code=422,
                )
    at.prefetch_enrichments_json = normalized
    await session.flush()
    return {"id": at.code, "prefetchEnrichments": normalized}


def _list_page(
    page: Annotated[int, Query()] = 1,
    size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 10,
) -> PageParams:
    """默认10条；page ≤ 0 收成 1。"""
    return PageParams(page=page, size=size)


def _nested_page(
    page: Annotated[int, Query()] = 1,
    size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 10,
) -> PageParams:
    """参数默认10条。"""
    return PageParams(page=page, size=size)


@router.get(
    "/action-types",
    response_model=ActionTypeListOut,
    dependencies=_ACTION_TYPES_VIEW,
    summary="动作类型列表（分组 / 关键字筛选，分页）",
)
async def list_action_types(
    session: SessionDep,
    ctx: ViewContextDep,
    page: Annotated[PageParams, Depends(_list_page)],
    group: Annotated[str | None, Query(description="分组（中文）；全部 / 不传 = 不过滤")] = None,
    kw: Annotated[str | None, Query(description="名称包含")] = None,
) -> ActionTypeListOut:
    result, groups = await ActionTypeService(session).search_page(ctx, page, group, kw)
    return ActionTypeListOut(
        items=[ActionTypeOut.model_validate(r) for r in result.items],
        groups=groups,
        total=result.total,
        page=result.page,
        size=result.size,
    )


@router.get(
    "/action-types/{type_id}",
    response_model=ActionTypeDetailWithPrefetchOut,
    dependencies=_ACTION_TYPES_VIEW,
    summary="动作类型详情（概览）",
)
async def get_action_type(type_id: str, session: SessionDep, ctx: ViewContextDep) -> ActionTypeDetailWithPrefetchOut:
    detail = await ActionTypeService(session).detail(ctx, type_id)
    if not ctx.ver:
        prefetch_cfg = await session.scalar(
            select(ActionType.prefetch_enrichments_json).where(
                ActionType.code == type_id, ActionType.retired_release_id.is_(None)
            )
        )
        if prefetch_cfg is not None:
            detail = {**detail, "prefetchEnrichments": _mirror_enrichment_inputs(list(prefetch_cfg))}
    return ActionTypeDetailWithPrefetchOut.model_validate(detail)


@router.get(
    "/action-types/{type_id}/params",
    response_model=Page[ParamOut],
    dependencies=_ACTION_TYPES_VIEW,
    summary="动作参数（分页）",
)
async def list_params(
    type_id: str,
    session: SessionDep,
    ctx: ViewContextDep,
    page: Annotated[PageParams, Depends(_nested_page)],
) -> Page[ParamOut]:
    result = await ActionTypeService(session).params_page(ctx, type_id, page)
    return Page.of([ParamOut.model_validate(r) for r in result.items], result.total, page)


@router.get(
    "/action-types/{type_id}/stats",
    summary="当前类型近N日执行记录的真实聚合",
    dependencies=[*_ACTION_TYPES_VIEW, Depends(require_func("action-center", "view"))],
)
async def action_stats(
    type_id: str, session: SessionDep, days: Annotated[int, Query(ge=1, le=90)] = 30
) -> dict:
    return await ActionTypeService(session).stats(type_id, days)


@router.get(
    "/action-types/{type_id}/submission-criteria",
    response_model=ItemsOut[CriterionOut],
    dependencies=_ACTION_TYPES_VIEW,
    summary="提交条件",
)
async def list_criteria(type_id: str, session: SessionDep, ctx: ViewContextDep) -> ItemsOut[CriterionOut]:
    rows = (await ActionTypeService(session).one(ctx, type_id)).get("conds") or []
    return ItemsOut[CriterionOut](items=[CriterionOut.model_validate(r) for r in rows])


@router.get(
    "/action-types/{type_id}/writeback",
    response_model=WritebackOut,
    dependencies=_ACTION_TYPES_VIEW,
    summary="写回与副作用（含执行顺序）",
)
async def get_writeback(type_id: str, session: SessionDep, ctx: ViewContextDep) -> WritebackOut:
    return WritebackOut.model_validate(await ActionTypeService(session).writeback(ctx, type_id))


@router.get(
    "/action-types/{type_id}/versions",
    response_model=ItemsOut[TypeVersionOut],
    dependencies=_ACTION_TYPES_VIEW,
    summary="版本记录",
)
async def list_versions(type_id: str, session: SessionDep, ctx: ViewContextDep) -> ItemsOut[TypeVersionOut]:
    rows = await ActionTypeService(session).versions(ctx, type_id)
    return ItemsOut[TypeVersionOut](items=[TypeVersionOut.model_validate(r) for r in rows])


@router.get(
    "/action-types/{type_id}/stats/daily",
    response_model=ItemsOut[RunDailyOut],
    dependencies=_ACTION_TYPES_VIEW,
    summary="近 N 天每日执行量（成功 / 失败 / 结果未知）",
)
async def get_run_daily(
    type_id: str,
    session: SessionDep,
    days: Annotated[int, Query(ge=1, le=90, description="天数，默认 14（前端图表）")] = 14,
) -> ItemsOut[RunDailyOut]:
    rows = await run_daily(session, type_id, days)
    return ItemsOut[RunDailyOut](items=[RunDailyOut.model_validate(r) for r in rows])


@router.get(
    "/action-types/{type_id}/used-by",
    response_model=ItemsOut[UsedByOut],
    dependencies=_ACTION_TYPES_VIEW,
    summary="引用规则与实时告警统计",
)
async def used_by(
    type_id: Annotated[str, Path(pattern=r"^[^\x00]+$")],
    session: SessionDep,
    ctx: ViewContextDep,
    user: CurrentUserDep,
) -> ItemsOut[UsedByOut]:
    rows = await ActionTypeService(session).used_by(ctx, type_id, user=user)
    return ItemsOut[UsedByOut](items=[UsedByOut.model_validate(r) for r in rows])

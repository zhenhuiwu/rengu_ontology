"""HTTP API routes for the ObjectSet Relational Algebra & Ontology IR Compiler."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from app.common.auth import CurrentUserDep, require_func
from app.common.context import ViewContextDep, readonly_extra
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.ontology_algebra.ast import ObjectSetEvaluateIn
from app.modules.ontology_algebra.bitemporal import read_object_bitemporal_ledger
from app.modules.ontology_algebra.compiler import evaluate_object_set
from app.modules.ontology_algebra.ir_compiler import build_ir_summary
from app.modules.ontology_algebra.what_if import (
    WhatIfSimulateIn,
    get_action_simulation_schema,
    simulate_action_what_if,
)
from app.modules.qa import service as qa_service
from app.modules.qa.ontology_subgraph import build_authorized_graph

qa_algebra_router = APIRouter(tags=["ontology-object-sets"])
ontology_ir_router = APIRouter(tags=["ontology-ir"])


@qa_algebra_router.post(
    "/object-sets/evaluate",
    dependencies=[Depends(require_api_scope("objects:read"))],
    summary="编译并下推执行对象集代数表达式（Filter / Traverse / WITH RECURSIVE / SetOp / Aggregate）",
    openapi_extra=readonly_extra("preview"),
)
async def evaluate_object_set_endpoint(
    body: ObjectSetEvaluateIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
):
    if ctx.ver:
        from app.core.errors import AppError

        raise AppError("历史版本暂不支持实时对象集下推读取，请切换至当前版本", code="HISTORICAL_BINDING_UNAVAILABLE", status_code=422)
    _, _, viewer = await qa_service.effective_viewer(session, user, ctx)
    session.info["governance_user"] = viewer
    return await evaluate_object_set(session, viewer, body)


@qa_algebra_router.get(
    "/object-sets/timeline/{object_code}",
    dependencies=[Depends(require_api_scope("objects:read"))],
    summary="读取对象的双时态状态变更账本、Writeback Overlay 覆盖项及历史回放时点",
)
async def get_object_bitemporal_timeline(
    object_code: str,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    object_id: str | None = Query(default=None, alias="objectId", max_length=256),
    limit: int = Query(default=40, ge=1, le=100),
):
    _, _, viewer = await qa_service.effective_viewer(session, user, ctx)
    session.info["governance_user"] = viewer
    history = None
    if ctx.ver:
        from app.modules.qa.workshop_history import WorkshopHistory
        from app.modules.versioning.repo import ReleaseRepo

        history = WorkshopHistory(await ReleaseRepo(session).by_ver_or_404(ctx.ver))
    return await read_object_bitemporal_ledger(
        session,
        viewer,
        object_code,
        object_id=object_id,
        limit=limit,
        history=history,
        allow_baseline=not ctx.read_only,
    )


@qa_algebra_router.get(
    "/object-sets/action-form/{action_id}",
    dependencies=[Depends(require_api_scope("objects:read"))],
    summary="读取动作的反事实沙盘推演输入表单元数据与候选目标实例",
)
async def get_action_what_if_form_endpoint(
    action_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
):
    _, _, viewer = await qa_service.effective_viewer(session, user, ctx)
    return await get_action_simulation_schema(session, viewer, action_id)


@qa_algebra_router.post(
    "/object-sets/what-if",
    dependencies=[Depends(require_api_scope("actions:dry-run"))],
    summary="执行本体动作反事实沙盘推演（SAVEPOINT 零副作用回滚 + 下游监控规则与条件影响预测）",
    openapi_extra=readonly_extra("preview"),
)
async def simulate_action_what_if_endpoint(
    body: WhatIfSimulateIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
):
    if ctx.ver:
        from app.core.errors import AppError

        raise AppError("历史版本暂不支持实时动作反事实沙盘推演，请切换至当前版本", code="HISTORICAL_BINDING_UNAVAILABLE", status_code=422)
    _, _, viewer = await qa_service.effective_viewer(session, user, ctx)
    return await simulate_action_what_if(session, viewer, body)


@ontology_ir_router.get(
    "/object-sets/ir-summary",
    dependencies=[Depends(require_func("ontology-overview", "view"))],
    summary="读取当前本体的编译期语义 IR 与 OBDA SQL 下推就绪度摘要",
)
async def get_ontology_ir_summary(
    request: Request,
    session: SessionDep,
    user: CurrentUserDep,
):
    graph = await build_authorized_graph(session, user, request=request)
    return build_ir_summary(graph)

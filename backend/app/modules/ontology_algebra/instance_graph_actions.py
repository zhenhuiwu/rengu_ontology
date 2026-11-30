"""Published actions for an authorized instance, with existing execution and scenario services."""

import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Header, Path, Query
from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import select

from app.common.auth import CurrentUserDep, check_func
from app.common.context import ViewContextDep, check_writable, readonly_extra
from app.core.errors import AppError, Conflict, Forbidden, NotFound
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.action import policy
from app.modules.action.checker import definition
from app.modules.action.models import ActionType, TypeStatus
from app.modules.action.sections import action_def
from app.modules.automation.plan import bounded_json
from app.modules.dynamic.catalog import get_meta_catalog
from app.modules.dynamic.router import _dispatch_confirmed_action
from app.modules.dynamic.schemas import StageIn
from app.modules.governance.policy import enforce
from app.modules.integration.action_edits import is_create_only_action
from app.modules.ontology_algebra.instance_graph import read_instance
from app.modules.ontology_algebra.what_if import WhatIfSimulateIn, get_action_simulation_schema, preview_action
from app.modules.qa.service import effective_viewer
from app.modules.qa.task_service import contains_credentials
from app.modules.qa.workshop_actions import service
from app.modules.static.lineage import identity

router = APIRouter(tags=["qa-instance-graph-actions"])

TypeCode = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^\x00]+$")]
ObjectId = Annotated[str, Field(min_length=1, max_length=512, pattern=r"^[^\x00]+$")]
ActionCode = Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[^\x00]+$")]
NodeTypeQuery = Annotated[str, Query(alias="objectType", min_length=1, max_length=64, pattern=r"^[^\x00]+$")]
NodeIdQuery = Annotated[str, Query(alias="objectId", min_length=1, max_length=512, pattern=r"^[^\x00]+$")]


class NodeAction(ApiModel):
    model_config = ConfigDict(extra="forbid")
    object_type: TypeCode
    object_id: ObjectId
    action_version: Annotated[str, Field(min_length=1, max_length=64)]
    params: dict[str, Any] = Field(default_factory=dict, max_length=100)

    @field_validator("params")
    @classmethod
    def valid_params(cls, value):
        bounded_json(value)
        if contains_credentials(value):
            raise ValueError("动作参数不能包含访问凭据")
        return value


class NodeSimulation(NodeAction):
    outcome: str | None = Field(default=None, min_length=1, max_length=80)


async def node_viewer(session, user, ctx, object_type, object_id):
    if user.is_service_account or user.api_scopes is not None or user.api_key_prefix:
        raise Forbidden("实例动作需要当前用户的登录会话")
    _, _, viewer = await effective_viewer(session, user, ctx)
    session.info["governance_user"] = viewer
    check_func(viewer, "object-search", "view")
    check_func(viewer, "action-types", "view")
    if await read_instance(session, viewer, object_type, object_id) is None:
        raise NotFound("实例不存在或当前不可见")
    return viewer


async def node_definition(session, viewer, ctx, action_id, object_type):
    await enforce(session, viewer, [identity("action", action_id)], "read")
    published = await definition(session, action_id, ctx, "published", None)
    if published.get("targetKind") != object_type or is_create_only_action(published):
        raise NotFound("当前实例没有此动作")
    return published


def can_launch(viewer, ctx, object_id):
    return (not ctx.read_only and viewer.ontology_role in ("owner", "editor")
            and viewer.func.get("action-center") == "manage" and len(object_id) <= 64 and object_id != "__new__")


@router.get("/instance-graph/actions")
async def instance_actions(object_type: NodeTypeQuery, object_id: NodeIdQuery,
                           session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    # The canvas may display a historical instance. Action forms always target current published state.
    if ctx.ver:
        return {"actions": []}
    viewer = await node_viewer(session, user, ctx, object_type, object_id)
    candidates = list(await session.scalars(select(ActionType).where(
        ActionType.target_kind == object_type, ActionType.retired_release_id.is_(None),
        ActionType.status.in_((TypeStatus.published, TypeStatus.changing)), ActionType.version.is_not(None),
    ).order_by(ActionType.name, ActionType.code)))
    policies = await policy.version_policies(session, [(item.id, item.version) for item in candidates if item.version])
    output = []
    can_execute = can_launch(viewer, ctx, object_id)
    for candidate in candidates:
        try:
            await enforce(session, viewer, [identity("action", candidate.code)], "read")
        except Forbidden:
            continue
        if is_create_only_action(action_def(candidate)):
            continue
        configured = policy.stored(policies.get(candidate.id))
        allowed = can_execute
        if allowed:
            try:
                policy.gate(configured, "人")
                await enforce(session, viewer, [identity("action", candidate.code)], "execute")
            except AppError:
                allowed = False
        output.append({"id": candidate.code, "name": candidate.name, "version": candidate.version,
                       "policyMode": configured.mode, "canExecute": allowed})
    return {"actions": output}


@router.get("/instance-graph/actions/{action_id}/form")
async def action_form(action_id: ActionCode, object_type: NodeTypeQuery, object_id: NodeIdQuery,
                      session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    if ctx.ver:
        raise Conflict("请切换到当前版本查看动作参数", code="INSTANCE_GRAPH_CURRENT_REQUIRED")
    viewer = await node_viewer(session, user, ctx, object_type, object_id)
    await node_definition(session, viewer, ctx, action_id, object_type)
    return await get_action_simulation_schema(session, viewer, action_id, include_samples=False)


@router.post("/instance-graph/actions/{action_id}:simulate", openapi_extra=readonly_extra("preview"))
async def simulate_action(action_id: ActionCode, body: NodeSimulation, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    if ctx.ver:
        raise Conflict("推演使用当前业务基线，请切换到当前版本", code="INSTANCE_GRAPH_CURRENT_REQUIRED")
    viewer = await node_viewer(session, user, ctx, body.object_type, body.object_id)
    await node_definition(session, viewer, ctx, action_id, body.object_type)
    _, _, result = await preview_action(session, viewer, WhatIfSimulateIn(
        action_id=action_id, object_id=body.object_id, params=body.params, action_version=body.action_version, outcome=body.outcome))
    return result


@router.post("/instance-graph/actions/{action_id}:execute")
async def execute_action(action_id: ActionCode, body: NodeAction, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                         background: BackgroundTasks, request_key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    check_writable(ctx.ver, ctx.preview_as)
    if user.is_service_account or user.api_scopes is not None or user.api_key_prefix:
        raise Forbidden("实例动作需要当前用户的登录会话")
    if user.ontology_role not in ("owner", "editor"):
        raise Forbidden("当前工作空间仅可读取")
    check_func(user, "action-center", "manage")
    check_func(user, "object-search", "view")
    check_func(user, "action-types", "view")
    if body.object_id == "__new__" or len(body.object_id) > 64:
        raise Conflict("所选实例编号不适用此动作", code="INSTANCE_GRAPH_TARGET_INVALID")
    await node_definition(session, user, ctx, action_id, body.object_type)
    await enforce(session, user, [identity("action", action_id)], "execute")
    svc = service(session, user, await get_meta_catalog(session))
    staged = StageIn(typeId=action_id, objKind=body.object_type, objId=body.object_id, objLabel=body.object_id,
                     source={"type": "手动"}, params=json.dumps(body.params, ensure_ascii=False, sort_keys=True,
                     allow_nan=False, separators=(",", ":")), idempotencyKey=f"graph-{request_key}")
    run, created = await svc.stage(staged, expected_type_version=body.action_version, guard_unresolved=True)
    if created:
        run = await svc.apply_policy(run)
    details = await svc.detail(run)
    response = {"runId": run.code, "detail": details}
    if created and run.result_code == "QUEUED":
        await session.commit()
        background.add_task(_dispatch_confirmed_action, run.code, user.ontology_id)
    return response

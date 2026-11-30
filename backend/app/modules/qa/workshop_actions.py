"""Run published actions from an authenticated Workshop page, one durable receipt per target."""
import hashlib
import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from pydantic import ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.exc import DataError, IntegrityError

from app.common.auth import CurrentUserDep, check_func, require_func, resolve_user
from app.common.context import ViewContextDep, check_writable
from app.core.errors import AppError, Forbidden, IdempotencyConflict, NotFound
from app.core.schema import ApiModel
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.jobs.scope import scoped_sessions
from app.modules.action.checker import structured_params
from app.modules.action.condition_expr import Unavailable
from app.modules.action.models import ActionType, TypeStatus
from app.modules.dynamic.catalog import get_list_catalog, get_meta_catalog
from app.modules.dynamic.models import ActionRun, ActionStatus
from app.modules.dynamic.ports import get_checker, get_emitter, get_ports, get_scheduler, get_submitter
from app.modules.dynamic.router import _dispatch_confirmed_action
from app.modules.dynamic.row_scope import scoped_instances
from app.modules.dynamic.run_visibility import params_unavailable
from app.modules.dynamic.schemas import StageIn
from app.modules.dynamic.service import ActionService
from app.modules.governance.query_guard import bind_request_context
from app.modules.qa.workshop_batch import QaWorkshopBatch

router = APIRouter(dependencies=[Depends(require_func("qa-pages", "view"))])
Identifier = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^\x00]+$")]


class BatchIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    batch_request_id: UUID
    object_type: Identifier
    expected_type_version: Annotated[str, Field(min_length=1, max_length=16)]
    object_ids: list[Annotated[str, Field(min_length=1, max_length=512, pattern=r"^[^\x00]+$")]] = Field(min_length=1, max_length=200)
    params: dict[str, Any] = Field(default_factory=dict, max_length=100)
    target_params: list[Identifier] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check_input(self):
        from app.modules.automation.plan import bounded_json
        from app.modules.qa.task_service import contains_credentials
        bounded_json(self.params)
        if contains_credentials([self.object_ids, self.params, self.target_params]):
            raise ValueError("动作参数不能包含访问凭据")
        if len(set(self.object_ids)) != len(self.object_ids) or len(set(self.target_params)) != len(self.target_params):
            raise ValueError("所选对象或目标参数重复")
        if set(self.target_params) & self.params.keys():
            raise ValueError("逐行主键参数不能同时设置固定值")
        return self


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                                     separators=(",", ":")).encode()).hexdigest()


def batch_actor(session, user):
    if user.is_service_account or user.api_key_prefix or user.api_scopes is not None:
        raise Forbidden("操作页需要当前登录用户的会话")
    return fingerprint([user.id, user.tenant_id, session.info.get("data_purpose")])


def service(session, user, catalog):
    ports = get_ports(get_submitter(session, user), get_emitter(session), get_scheduler(session), get_checker(session, user))
    return ActionService(session, user, catalog, ports)


def batch_query(user, actor, request_id):
    return select(QaWorkshopBatch).where(QaWorkshopBatch.ontology_id == user.ontology_id,
                                         QaWorkshopBatch.actor == actor, QaWorkshopBatch.request_id == str(request_id))


def params_for(body, object_id, param_types):
    params = dict(body.params)
    for key in body.target_params:
        kind = param_types.get(key)
        try:
            if kind == "整数":
                value = int(object_id)
            elif kind in ("小数", "金额", "百分比", "数值"):
                value = float(object_id)
            elif kind in ("字符串", "文本", "枚举") or (kind or "").startswith("对象引用 ·"):
                value = object_id
            elif kind == "枚举列表" or (kind or "").startswith("对象引用列表 ·"):
                value = [object_id]
            else:
                raise ValueError
            params[key] = value
        except ValueError:
            raise AppError(f"目标主键不能作为参数「{key}」的值", code="INVALID_TARGET_PARAM", status_code=422) from None
    try:
        encoded = json.dumps(params, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except ValueError:
        raise AppError("动作参数必须是有限数值", code="INVALID_TARGET_PARAM", status_code=422) from None
    if len(encoded.encode()) > 65536:
        raise AppError("单行参数超过 64 KiB", code="INVALID_TARGET_PARAM", status_code=422)
    return encoded


def rejection(error):
    from app.modules.qa.task_service import contains_credentials
    details = error.details if isinstance(error.details, dict) else {}
    notes = [str(row.get("message") or row.get("fail") or "") for row in
             (details.get("fields") or details.get("failed") or []) if isinstance(row, dict)]
    reason = "；".join([error.message, *filter(None, notes)])[:500]
    return {"status": "失败", "code": error.code, "reason": "参数未通过校验" if contains_credentials(reason) else reason}


def same_parameters(original, submitted):
    try:
        return fingerprint(structured_params(original)) == fingerprint(structured_params(submitted))
    except (ValueError, TypeError):
        return original == submitted


async def unresolved_receipt(svc: ActionService, stage: StageIn) -> dict[str, str] | None:
    """A fresh batch cannot send the same effect while its previous outcome is still unknown."""
    from app.modules.integration.reconcile import lock_run

    tx = svc.session
    target = [svc.user.ontology_id, stage.type_id, stage.obj_kind, stage.obj_id, structured_params(stage.params)]
    await get_adapter(tx).xact_lock(tx, "qa.workshop.effect." + fingerprint(target))
    statement = select(ActionRun.code, ActionRun.params_text, ActionRun.params).where(
        ActionRun.ontology_id == svc.user.ontology_id, ActionRun.action_type_code == stage.type_id,
        ActionRun.obj_kind == stage.obj_kind, ActionRun.obj_id == stage.obj_id,
        ActionRun.is_seed.is_(False), ActionRun.status == ActionStatus.unknown,
    ).order_by(ActionRun.id.desc())
    for code, original_text, original_value in await tx.execute(statement):
        if not same_parameters(original_text if original_text is not None else original_value, stage.params):
            continue
        try:
            run = await lock_run(tx, code)
            if run.status != ActionStatus.unknown:
                continue
            await svc.get(code)
            if not await params_unavailable(tx, svc.user, run):
                return {"runId": run.code, "reason": "已保留原运行，请按该编号查询或对账"}
        except AppError as error:
            if error.status_code not in (403, 404):
                raise
        return {"status": ActionStatus.unknown.value, "code": "WORKSHOP_RECONCILE_REQUIRED",
                "reason": "同一操作的原结果待核对，请联系动作管理员对账"}
    return None


async def project_batch(session, user, batch):
    run_ids = [entry["runId"] for entry in batch.receipts.values() if entry and entry.get("runId")]
    current = {}
    if run_ids:
        stmt = await scoped_instances(session, select(ActionRun).where(ActionRun.code.in_(run_ids)),
                                      user, ActionRun.obj_kind, ActionRun.obj_id)
        svc = service(session, user, await get_list_catalog(session))
        for item in await svc.to_out(list(await session.scalars(stmt))):
            current[item.id] = {"runId": item.id, "status": item.status, "dispatchPhase": item.dispatch_phase,
                                "reason": item.fail_reason or item.unknown_reason, "reconcile": item.reconcile,
                                "localEffectsState": item.local_effects_state}
    items = []
    for object_id, entry in batch.receipts.items():
        if entry and entry.get("runId"):
            fresh = current.get(entry["runId"])
            if fresh is None:
                items.append({"objectId": None, "status": "回执不可见", "reason": "动作记录已删除或当前无权查看"})
                continue
            retained_reason = entry.get("reason") if fresh["status"] in ("待确认", "审批中", "结果未知") else None
            entry = {**entry, **fresh, "reason": fresh["reason"] or retained_reason}
        items.append({"objectId": object_id, **(entry or {"status": "待提交"})})
    return {"batchRequestId": batch.request_id, "items": items, "complete": all(batch.receipts.values())}


@router.get("/pages/{pid}/action-batches/{batch_id}", dependencies=[Depends(require_func("action-center", "view"))])
async def get_batch(pid: str, batch_id: UUID, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.qa.pages_api import visible_workshop_page
    _, viewer = await visible_workshop_page(session, user, ctx, pid)
    return await scope_batch(session, viewer, pid, batch_id)


async def scope_batch(session, user, scope, request_id):
    check_func(user, "action-center", "view")
    row = await session.scalar(batch_query(user, batch_actor(session, user), request_id)
                               .where(QaWorkshopBatch.page_code == scope))
    if row is None:
        raise NotFound("此操作入口没有该批次")
    return await project_batch(session, user, row)


@router.post("/pages/{pid}/actions/{action_id}:execute", dependencies=[Depends(require_func("action-center", "manage"))])
async def execute_batch(pid: str, action_id: str, body: BatchIn, request: Request, background: BackgroundTasks,
                        session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                        idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    from app.modules.qa.pages_api import visible_workshop_page
    from app.modules.qa.workshop_reads import require_target

    check_writable(ctx.ver, ctx.preview_as)
    await visible_workshop_page(session, user, ctx, pid)

    async def load_scope(tx, viewer):
        await get_adapter(tx).xact_lock(tx, f"qa.page.edit.{pid}")
        page, viewer = await visible_workshop_page(tx, viewer, ctx, pid)
        return viewer, page.workshop

    async def authorize_target(tx, viewer, oid, config):
        if (config["objectType"] != body.object_type or "action_bar" not in config["widgets"]
                or action_id not in config["actionIds"]):
            raise AppError("操作页的对象或已挂载动作已变化", code="WORKSHOP_ACTION_CHANGED", status_code=409)
        await require_target(tx, viewer, config, oid)

    async def read_receipts(tx, viewer):
        return await get_batch(pid, body.batch_request_id, tx, viewer, ctx)

    return await run_batch(session, user, pid, action_id, body, request, background, idempotency_key,
                           authorize_target=authorize_target, read_receipts=read_receipts, load_scope=load_scope)


async def run_batch(session, user, scope, action_id, body, request, background, idempotency_key, *,
                    authorize_target, read_receipts, load_scope=None, metric_origin=None, prepare_targets=None):
    actor = batch_actor(session, user)
    check_func(user, "action-center", "manage")
    if idempotency_key != body.batch_request_id:
        raise IdempotencyConflict("批次编号与 Idempotency-Key 不一致")
    if user.ontology_role not in ("owner", "editor"):
        raise Forbidden("当前本体仅可读取")
    request_id = str(body.batch_request_id)
    contract = [scope, action_id, body.object_type, body.expected_type_version,
                sorted(body.object_ids), body.params, sorted(body.target_params)]
    if metric_origin is not None:
        contract.append(metric_origin)
    signature = fingerprint(contract)
    await get_adapter(session).xact_lock(session, f"qa.workshop.batch.{user.ontology_id}.{actor}.{request_id}")
    query = batch_query(user, actor, request_id)
    batch = await session.scalar(query)
    if batch is None:
        batch = QaWorkshopBatch(actor=actor, request_id=request_id, request_digest=signature, page_code=scope,
                                receipts=dict.fromkeys(body.object_ids))
        session.add(batch)
    elif batch.request_digest != signature:
        raise IdempotencyConflict("此批次已用于另一组目标、参数或动作版本")
    pending = [oid for oid in body.object_ids if batch.receipts[oid] is None]
    if not pending:
        return await project_batch(session, user, batch)
    prepared = await prepare_targets(session, user, pending) if prepare_targets is not None else None
    await session.commit()

    dispatches = BackgroundTasks()
    try:
        for oid in pending:
            async with scoped_sessions(user.ontology_id, worker=False)() as tx:
                from app.modules.admin.login import fixture_identity_enabled, session_user
                if not fixture_identity_enabled() and (await session_user(tx, request)).code != user.id:
                    raise Forbidden("当前登录身份已变化")
                viewer = await resolve_user(tx, user.id, user.tenant_id)
                bind_request_context(tx, viewer, request)
                check_func(viewer, "action-center", "manage")
                if viewer.ontology_role not in ("owner", "editor"):
                    raise Forbidden("当前本体仅可读取")
                batch = await tx.scalar(query.with_for_update())
                if batch.receipts[oid] is not None:
                    continue
                config = prepared
                if load_scope is not None:
                    viewer, config = await load_scope(tx, viewer)
                dispatch = None
                try:
                    async with tx.begin_nested():
                        if len(oid) > 64 or oid == "__new__":
                            raise AppError("此对象主键不能用于已选实例的动作运行", code="WORKSHOP_TARGET_INVALID", status_code=422)
                        await authorize_target(tx, viewer, oid, config)
                        at = await tx.scalar(select(ActionType).where(ActionType.code == action_id,
                            ActionType.retired_release_id.is_(None), ActionType.status.in_((TypeStatus.published, TypeStatus.changing))))
                        if at is None:
                            raise NotFound("已发布动作不存在")
                        args = params_for(body, oid, {p.api: p.type for p in at.params})
                        # Manual actions need currently published launch metadata, without loading rule statistics.
                        svc = service(tx, viewer, await get_meta_catalog(tx))
                        stage = StageIn(typeId=action_id, objKind=body.object_type, objId=oid, objLabel=oid, params=args,
                                        source={"type": "手动"}, idempotencyKey=fingerprint([request_id, oid])[:40])
                        entry = await unresolved_receipt(svc, stage)
                        if entry is None:
                            run, created = await svc.stage(stage, expected_type_version=body.expected_type_version)
                            reason = None
                            if created:
                                if metric_origin is not None:
                                    run.review_snapshot = {**(run.review_snapshot or {}), "metricDrill": metric_origin}
                                run = await svc.apply_policy(run)
                                if run.status == ActionStatus.staged:
                                    if getattr(svc, "human_checks", None):
                                        reason = "请在动作中心核对人工条件并确认"
                                    elif svc.policy_mode == "confirm":
                                        run = await svc.confirm(run.code)
                                    else:
                                        reason = svc.policy_overflow
                                if run.result_code == "QUEUED":
                                    dispatch = run.code
                            entry = {"runId": run.code, "reason": reason}
                except AppError as error:
                    entry = rejection(error)
                except Unavailable as error:
                    entry = rejection(AppError(str(error), code="WORKSHOP_ACTION_VALIDATION", status_code=422))
                except ValidationError:
                    entry = {"status": "失败", "code": "WORKSHOP_ACTION_VALIDATION", "reason": "本行对象或动作参数未通过校验"}
                except (IntegrityError, DataError):
                    entry = {"status": "失败", "code": "WORKSHOP_CONSTRAINT", "reason": "本行操作与当前数据约束冲突"}
                batch.receipts = {**batch.receipts, oid: entry}
                await tx.commit()
                if dispatch:
                    dispatches.add_task(_dispatch_confirmed_action, dispatch, user.ontology_id)
        session.expire_all()
        viewer = await resolve_user(session, user.id, user.tenant_id)
        bind_request_context(session, viewer, request)
        check_func(viewer, 'action-center', 'view')
        result = await read_receipts(session, viewer)
    except BaseException:
        # A failed HTTP response never runs FastAPI response callbacks. Already committed rows still dispatch.
        await dispatches()
        raise
    background.add_task(dispatches)
    return result

"""Private Scenario drafts, reproducible comparisons and action batch admission."""
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Query
from fastapi.encoders import jsonable_encoder
from pydantic import ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator
from sqlalchemy import func, select

from app.common.audit import audit
from app.common.auth import CurrentUserDep, check_func, require_func, resolve_user
from app.common.context import ViewContextDep, check_writable, readonly_extra
from app.common.ontology import require_workers_enabled
from app.core import clock
from app.core.errors import AppError, Conflict, Forbidden, IdempotencyConflict, NotFound, VersionConflict
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.ontology_algebra.scenario_models import VirtualScenario, VirtualScenarioBatch
from app.modules.ontology_algebra.scenario_runs import (
    POLLABLE, advance, authorize_execution, dependencies, next_step, visible_batch_output,
)
from app.modules.qa import service as qa_service, task_service
from app.modules.qa.page_execution import fingerprint
from app.modules.qa.task_models import QaTask

router = APIRouter(dependencies=[Depends(require_func("qa-workbench", "view"))], tags=["qa-scenarios"])
Key = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[^\x00]+$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
ObjectId = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"^[^\x00]+$")]


class ScenarioInput(ApiModel):
    model_config = ConfigDict(extra="forbid")


class Step(ScenarioInput):
    id: Key = Field(default_factory=lambda: uuid4().hex)
    action_id: Key
    action_version: Key | None = None
    object_id: ObjectId | None = None
    params: dict[str, Any] = Field(default_factory=dict, max_length=100)
    enabled: bool = True
    depends_on: list[Key] | None = Field(None, max_length=40)
    outcome: Name | None = None

    @field_validator("params")
    @classmethod
    def valid_params(cls, value):
        from app.modules.automation.plan import bounded_json

        bounded_json(value)
        if task_service.contains_credentials(value):
            raise ValueError("沙盘参数不能包含凭据")
        return value


Steps = Annotated[list[Step], Field(max_length=40)]


class Create(ScenarioInput):
    name: Name
    steps: Steps = Field(default_factory=list)


class Version(ScenarioInput):
    expected_version: int = Field(ge=1, strict=True)


class Submit(Version):
    baseline_fingerprint: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class Patch(Version):
    name: Name | None = None
    steps: Steps | None = None


class Clone(ScenarioInput):
    name: Name
    expected_version: int | None = Field(None, ge=1, strict=True)


class Compare(ScenarioInput):
    left_id: Key
    right_id: Key | None = None


class ScenarioOrigin(ScenarioInput):
    task_id: Key | None = None
    turn_id: Key | None = None
    evidence_index: int | None = Field(None, gt=0, strict=True)

    @model_validator(mode="after")
    def selected_source(self):
        if bool(self.task_id) == bool(self.turn_id):
            raise ValueError("请选择一个目标或问答轮次")
        if self.evidence_index is not None and not self.turn_id:
            raise ValueError("推演证据需要指定问答轮次")
        return self


class ImportSource(ScenarioOrigin):
    name: Name | None = None
    scenario_id: Key | None = None
    expected_version: int | None = Field(None, ge=1, strict=True)

    @model_validator(mode="after")
    def selected_destination(self):
        if bool(self.scenario_id) != bool(self.expected_version):
            raise ValueError("追加到已有沙盘时须提供该沙盘编号及版本")
        return self


class PreviewDraft(ScenarioInput):
    steps: Steps
    source: ScenarioOrigin | None = None
    right_id: Key | None = None


async def viewer(session, user, ctx, *, write=False):
    if user.is_service_account or user.api_key_prefix or user.api_scopes is not None:
        raise Forbidden("沙盘需要当前用户的真实登录会话")
    if write:
        check_writable(ctx.ver, ctx.preview_as)
    actor = await resolve_user(session, user.id, user.tenant_id)
    _, _, effective = await qa_service.effective_viewer(session, actor, ctx)
    check_func(effective, "qa-workbench", "view")
    session.info["governance_user"] = effective
    return effective


def owned(session, user):
    return select(VirtualScenario).where(
        VirtualScenario.ontology_id == user.ontology_id, VirtualScenario.owner_code == user.id,
        VirtualScenario.tenant_id == (user.tenant_id or ""),
        VirtualScenario.data_purpose == (session.info.get("data_purpose") or ""),
    )


async def load(session, user, code, *, locked=False):
    query = owned(session, user).where(VirtualScenario.code == code)
    row = await session.scalar(query.with_for_update() if locked else query)
    if row is None:
        raise NotFound("沙盘不存在或不可访问")
    return row


def check_version(row, expected):
    if row.lock_version != expected:
        raise VersionConflict(details={"expected": expected, "actual": row.lock_version})


def normalize_steps(steps):
    seen = set()
    for step in steps:
        if step.id in seen:
            raise AppError("步骤编号重复", code="SCENARIO_STEP_DUPLICATE", status_code=422)
        refs = step.depends_on or []
        if len(refs) != len(set(refs)) or any(key not in seen for key in refs):
            raise AppError("依赖须指向该步骤之前的不同步骤", code="SCENARIO_DEPENDENCY_INVALID", status_code=422)
        seen.add(step.id)
    return [step.model_dump(mode="json", by_alias=True, exclude_none=True) for step in steps]


def scenario_output(row):
    return {"id": row.code, "name": row.name, "version": row.lock_version,
            "stepCount": len(row.steps), "updatedAt": row.updated_at.isoformat()}


async def detail(session, user, row, *, historical=False, preview=False):
    batch = await session.scalar(select(VirtualScenarioBatch).where(VirtualScenarioBatch.scenario_id == row.id)
                                 .order_by(VirtualScenarioBatch.id.desc()).limit(1))
    result = None
    if row.result is not None and not historical and row.result_access == await fingerprint(session, user):
        result = row.result
    can_edit = not (historical or preview) and user.ontology_role in ("owner", "editor")
    return {**scenario_output(row), "steps": row.steps, "result": result, "canEdit": can_edit,
            "canExecute": can_edit and user.func.get("action-center") == "manage",
            "lastBatch": await visible_batch_output(session, user, row, batch) if batch else None}


async def insert(session, user, name, steps):
    row = VirtualScenario(code="SC-" + uuid4().hex, owner_code=user.id, tenant_id=user.tenant_id or "",
                          data_purpose=session.info.get("data_purpose") or "", name=name, steps=steps,
                          created_by=user.id)
    session.add(row)
    await session.flush()
    return row


@router.get("/scenarios")
async def list_scenarios(session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                         page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100)):
    actor = await viewer(session, user, ctx)
    query = owned(session, actor)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    page = min(page, max(1, (total + size - 1) // size))
    rows = await session.scalars(query.order_by(VirtualScenario.updated_at.desc(), VirtualScenario.id.desc())
                                .offset((page - 1) * size).limit(size))
    return {"items": [scenario_output(row) for row in rows], "total": total, "page": page, "size": size}


@router.post("/scenarios", status_code=201)
async def create_scenario(body: Create, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    actor = await viewer(session, user, ctx, write=True)
    row = await insert(session, actor, body.name, normalize_steps(body.steps))
    await audit(session, actor, action="qa.scenario.create", target=row.code)
    return await detail(session, actor, row)


@router.get("/scenarios/{sid}")
async def get_scenario(sid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    actor = await viewer(session, user, ctx)
    return await detail(session, actor, await load(session, actor, sid), historical=bool(ctx.ver), preview=bool(ctx.preview_as))


@router.patch("/scenarios/{sid}")
async def edit_scenario(sid: str, body: Patch, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    actor = await viewer(session, user, ctx, write=True)
    row = await load(session, actor, sid, locked=True)
    check_version(row, body.expected_version)
    if body.name is not None:
        row.name = body.name
    if body.steps is not None:
        steps = normalize_steps(body.steps)
        if steps != row.steps:
            row.steps, row.result, row.result_access = steps, None, None
    await session.flush()
    await audit(session, actor, action="qa.scenario.edit", target=row.code)
    return await detail(session, actor, row)


@router.post("/scenarios/{sid}:clone", status_code=201)
async def clone_scenario(sid: str, body: Clone, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    actor = await viewer(session, user, ctx, write=True)
    source = await load(session, actor, sid)
    if body.expected_version is not None:
        check_version(source, body.expected_version)
    row = await insert(session, actor, body.name, source.steps)
    await audit(session, actor, action="qa.scenario.clone", target=row.code, detail={"source": sid})
    return await detail(session, actor, row)


@router.post("/scenarios/{sid}:recalculate")
async def recalculate_scenario(sid: str, body: Version, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.ontology_algebra.scenario_simulation import calculate

    actor = await viewer(session, user, ctx, write=True)
    row = await load(session, actor, sid, locked=True)
    check_version(row, body.expected_version)
    result = await calculate(session, actor, row.steps)
    row.result = jsonable_encoder(result, custom_encoder={Decimal: str})
    row.result_access = await fingerprint(session, actor)
    await session.flush()
    return await detail(session, actor, row)


def changed(row, result):
    return bool(row.result and row.result.get("baseline", {}).get("fingerprint") != result["baseline"]["fingerprint"])


@router.post("/scenarios:compare", openapi_extra=readonly_extra("preview"))
async def compare_scenarios(body: Compare, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.ontology_algebra.scenario_simulation import calculate, compare

    actor = await viewer(session, user, ctx)
    if ctx.ver:
        raise Conflict("沙盘对比使用当前真实基线，请切回当前版本", code="SCENARIO_CURRENT_BASELINE_REQUIRED")
    left = await load(session, actor, body.left_id)
    right = await load(session, actor, body.right_id) if body.right_id else None
    if right is None:
        a, b = await calculate(session, actor, left.steps), None
    else:
        a, b = await compare(session, actor, left.steps, right.steps)
    left_changed, right_changed = changed(left, a), bool(right is not None and changed(right, b))
    can_execute = not ctx.read_only and actor.ontology_role in ("owner", "editor") and actor.func.get("action-center") == "manage"
    return jsonable_encoder({"leftResult": a, "rightResult": b, "baselineChanged": left_changed or right_changed,
                            "leftBaselineChanged": left_changed, "rightBaselineChanged": right_changed,
                            "leftVersion": left.lock_version, "rightVersion": right.lock_version if right else None,
                            "leftCanExecute": can_execute, "rightCanExecute": bool(right and can_execute)},
                           custom_encoder={Decimal: str})


def execution_steps(scenario, result):
    calculated = {step["id"]: step for step in result["steps"]}
    output = []
    for step in scenario.steps:
        evidence = calculated.get(step["id"], {})
        outcome = (evidence.get("outcome") or {}).get("result", "success")
        simulated = evidence.get("status") == "simulated" and outcome == "success"
        state = "disabled" if not step["enabled"] else "queued" if simulated else "blocked"
        if state == "queued" and not evidence.get("actionVersion"):
            state = "blocked"
        outcome_message = {"failure": "合同情景预期失败", "unknown": "合同情景结果未知"}.get(outcome)
        output.append({**step, "objectType": evidence.get("objectType"),
                       "actionVersion": evidence.get("actionVersion"), "state": state,
                       "generatedIdentities": evidence.get("generatedIdentities", []),
                       **({"message": evidence.get("message") or outcome_message or "该步骤尚未通过可执行推演校验",
                           "code": evidence.get("code")} if state == "blocked" else {})})
    refs = dependencies(output)
    for step in output:
        step["dependsOn"] = refs.get(step["id"], [])
    return output


@router.post("/scenarios/{sid}:submit", status_code=202)
async def submit_scenario(sid: str, body: Submit, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                          request_key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    from app.modules.ontology_algebra.scenario_simulation import calculate

    actor = await viewer(session, user, ctx, write=True)
    authorize_execution(actor)
    row = await load(session, actor, sid, locked=True)
    query = select(VirtualScenarioBatch).where(VirtualScenarioBatch.scenario_id == row.id)
    existing = await session.scalar(query.where(VirtualScenarioBatch.request_key == str(request_key)))
    if existing is not None:
        if existing.scenario_version != body.expected_version:
            raise IdempotencyConflict("此请求编号已绑定其他沙盘版本")
        return await visible_batch_output(session, actor, row, existing)
    existing_version = await session.scalar(query.where(VirtualScenarioBatch.scenario_version == body.expected_version))
    if existing_version is not None:
        raise Conflict("该沙盘版本已有执行批次", code="SCENARIO_VERSION_SUBMITTED",
                       details={"batchId": existing_version.code})
    await require_workers_enabled(session)
    check_version(row, body.expected_version)
    if await session.scalar(query.where(VirtualScenarioBatch.state.in_((*POLLABLE, "unknown"))).limit(1)):
        raise Conflict("请先处理现有批次的原回执", code="SCENARIO_BATCH_ACTIVE")
    if body.baseline_fingerprint:
        result = await calculate(session, actor, row.steps)
        baseline = result["baseline"]
        baseline_changed = baseline["fingerprint"] != body.baseline_fingerprint
    else:
        if not row.result or row.result_access != await fingerprint(session, actor):
            raise Conflict("请先基于当前身份推演此方案", code="SCENARIO_RECALCULATE_REQUIRED")
        result = row.result
        baseline = (await calculate(session, actor, row.steps, baseline_only=True))["baseline"]
        baseline_changed = changed(row, {"baseline": baseline})
    if baseline_changed:
        raise Conflict("真实基线已变化，请重新推演后提交", code="SCENARIO_BASELINE_CHANGED")
    steps = execution_steps(row, result)
    if next_step(steps, {step["id"]: step for step in steps}) is None:
        raise Conflict("没有通过推演的启用步骤可提交", code="SCENARIO_NO_READY_STEP")
    batch = VirtualScenarioBatch(code="SB-" + uuid4().hex, scenario_id=row.id, scenario_version=row.lock_version,
                                 request_key=str(request_key), release_version=baseline["releaseVersion"],
                                 state="queued", next_poll_at=clock.now(), steps=steps, created_by=actor.id)
    session.add(batch)
    await session.flush()
    await audit(session, actor, action="qa.scenario.submit", target=row.code, detail={"batchId": batch.code})
    return await visible_batch_output(session, actor, row, batch)


async def load_batch(session, scenario, batch_id, *, locked=False):
    query = select(VirtualScenarioBatch).where(VirtualScenarioBatch.scenario_id == scenario.id,
                                              VirtualScenarioBatch.code == batch_id)
    row = await session.scalar(query.with_for_update() if locked else query)
    if row is None:
        raise NotFound("此沙盘没有该批次")
    return row


@router.get("/scenarios/{sid}/batches/{batch_id}")
async def get_batch(sid: str, batch_id: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    actor = await viewer(session, user, ctx)
    scenario = await load(session, actor, sid)
    return await visible_batch_output(session, actor, scenario, await load_batch(session, scenario, batch_id))


@router.post("/scenarios/{sid}/batches/{batch_id}:continue")
async def continue_batch(sid: str, batch_id: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    actor = await viewer(session, user, ctx, write=True)
    authorize_execution(actor)
    scenario = await load(session, actor, sid)
    batch = await load_batch(session, scenario, batch_id, locked=True)
    if batch.state in (*POLLABLE, "unknown"):
        await advance(session, scenario, batch, actor, reconcile=True)
    return await visible_batch_output(session, actor, scenario, batch)


async def goal_steps(session, actor, task_id):
    from app.modules.qa.goal_runtime import resolve_arguments
    from app.modules.qa.goal_tools import ActionCall
    from app.modules.semantics.function_preview import review_arguments

    task = await session.scalar(select(QaTask).where(QaTask.code == task_id, QaTask.owner_code == actor.id,
                                QaTask.tenant_id == actor.tenant_id,
                                QaTask.data_purpose == session.info.get("data_purpose")))
    if task is None:
        raise NotFound("目标不存在或不可访问")
    await task_service.current_contract(session, actor, task)
    config = task.context.get("goalRuntime") or {}
    plan = config.get("plan") or {}
    incoming, omitted = [], []
    for entry in plan.get("steps", []):
        if entry.get("tool") != "execute_action":
            omitted.append({"stepId": entry["id"], "reason": "沙盘步骤使用已发布本体动作"})
            continue
        try:
            try:
                arguments = await resolve_arguments(session, task, entry["arguments"])
            except AppError as error:
                if error.code != "GOAL_EVIDENCE_MISSING":
                    raise
                arguments = await review_arguments(session, task, entry, config.get("planValidation"))
            call = ActionCall.model_validate(arguments)
            incoming.append(Step(actionId=call.id, actionVersion=call.version, objectId=call.object_id, params=call.params))
        except (AppError, ValidationError):
            omitted.append({"stepId": entry["id"], "reason": "目标或参数仍依赖未完成步骤"})
    if not incoming:
        raise Conflict("目标尚无可确定对象与参数的动作步骤", code="SCENARIO_GOAL_NO_ACTIONS", details={"steps": omitted})
    return task.goal.strip()[:100], incoming, omitted


async def turn_steps(session, actor, turn_id, evidence_index=None):
    from app.modules.qa.models import QaTurn, TurnKind, TurnStatus
    from app.modules.qa.retained import authorize_history, authorize_turn

    turn = await session.scalar(select(QaTurn).where(QaTurn.code == turn_id, QaTurn.ontology_id == actor.ontology_id,
                                QaTurn.is_seed.is_(False), QaTurn.status == TurnStatus.done, QaTurn.kind == TurnKind.answer))
    if turn is None:
        raise NotFound("问答不存在或不可访问")
    await authorize_history(session, actor, turn)
    await authorize_turn(session, actor, turn)
    answer = (turn.snapshot or {}).get("answer") or {}
    if evidence_index is not None:
        from app.modules.governance.policy import enforce
        from app.modules.static.lineage import identity

        preview = next((p for p in answer.get("whatIfPreviews", []) if p["evidenceIndex"] == evidence_index), None)
        if preview is None or preview.get("passed") is False:
            raise NotFound("本轮没有可导入的已通过推演证据")
        step = Step.model_validate({**preview["step"], "id": uuid4().hex})
        await enforce(session, actor, [identity("action", step.action_id)], "read")
        return preview["name"], [step], []
    action = answer.get("action") or {}
    if not isinstance(action, dict):
        raise Conflict("该轮次没有可保存的结构化对象动作", code="SCENARIO_TURN_NO_ACTION")
    proposal = action.get("stage") or {}
    action_id = proposal.get("typeId") or action.get("type")
    params = action.get("params")
    if not action_id or not proposal.get("objKind") or not isinstance(params, dict):
        raise Conflict("该轮次没有可保存的结构化对象动作", code="SCENARIO_TURN_NO_ACTION")
    try:
        step = Step(actionId=action_id, actionVersion=action.get("typeVersion"), objectId=proposal.get("objId") or None, params=params)
    except ValidationError as error:
        raise Conflict("原动作参数不符合当前沙盘合同", code="SCENARIO_TURN_ACTION_INVALID") from error
    return (action.get("name") or turn.question).strip()[:100], [step], []


async def read_origin(session, actor, source):
    if source.task_id:
        return await goal_steps(session, actor, source.task_id)
    return await turn_steps(session, actor, source.turn_id, source.evidence_index)


@router.post("/scenarios:preview", openapi_extra=readonly_extra("preview"))
async def preview_draft(body: PreviewDraft, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.ontology_algebra.scenario_simulation import compare

    if ctx.ver:
        raise Conflict("推演使用当前业务基线，请切换到当前版本", code="SCENARIO_CURRENT_REQUIRED")
    actor = await viewer(session, user, ctx)
    steps, issues = list(body.steps), []
    if body.source:
        _, incoming, issues = await read_origin(session, actor, body.source)
        steps.extend(incoming)
    if len(steps) > 40:
        raise Conflict("一个沙盘最多预演 40 步", code="SCENARIO_STEP_LIMIT")
    right = await load(session, actor, body.right_id) if body.right_id else None
    normalized = normalize_steps(steps)
    left_result, right_result = await compare(session, actor, normalized, right.steps if right else None)
    return jsonable_encoder({"steps": normalized, "leftResult": left_result, "rightResult": right_result,
                             "rightName": right.name if right else None, "importIssues": issues}, custom_encoder={Decimal: str})


@router.post("/scenarios:from-goal", status_code=201)
@router.post("/scenarios:from-turn", status_code=201)
async def import_scenario(body: ImportSource, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    actor = await viewer(session, user, ctx, write=True)
    name, incoming, omitted = await read_origin(session, actor, body)
    if body.scenario_id:
        row = await load(session, actor, body.scenario_id, locked=True)
        check_version(row, body.expected_version)
        old = [Step.model_validate(step) for step in row.steps]
        if len(old) + len(incoming) > 40:
            raise Conflict("一个沙盘最多保存 40 步", code="SCENARIO_STEP_LIMIT")
        row.steps, row.result, row.result_access = normalize_steps([*old, *incoming]), None, None
        await session.flush()
    else:
        row = await insert(session, actor, body.name or name, normalize_steps(incoming))
    await audit(session, actor, action="qa.scenario.import", target=row.code,
                detail={"taskId": body.task_id, "turnId": body.turn_id})
    return {**await detail(session, actor, row), "importIssues": omitted}

"""Evaluation expectations, fixed release gate and durable run controls."""

import json
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends
from app.core.schema import ApiModel
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app.common.audit import audit
from app.common.auth import CurrentUserDep, require_func
from app.common.context import ViewContextDep
from app.common.ontology import require_ontology_id
from app.common.pagination import PageParamsDep
from app.core.errors import AppError, NotFound
from app.db.session import SessionDep
from app.modules.action.checker import param_valid, structured_params
from app.modules.action.condition_expr import Unavailable
from app.modules.qa import catalog, service
from app.modules.qa.eval.contracts import CreateExpectationIn, ExpectationIn, digest
from app.modules.qa.eval.quality import GateConfig
from app.modules.qa.models import EVAL_GROUPS, EvalKind, EvalLast, QaEvalQuestion, QaEvalRun, RunStatus
from app.modules.qa.repo import EvalQuestionRepo
from app.modules.qa.schemas import EvalQListOut, EvalQOut, GroupCountOut

router = APIRouter(
    prefix="/tuning/eval", tags=["qa-evaluation"], dependencies=[Depends(require_func("qa-tuning", "view"))]
)


@router.get("/expectations", response_model=EvalQListOut, response_model_exclude_none=True)
async def questions(
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    page: PageParamsDep,
    group: str | None = None,
    kw: str = "",
    last: Literal["通过", "失败", "不可判定", "未运行"] | None = None,
):
    repo = EvalQuestionRepo(session)
    stmt = repo.list_query(group, None, kw.strip() or None)
    status = QaEvalQuestion.meta["evaluation"]["status"].as_string()
    if last in ("通过", "失败"):
        stmt = stmt.where(QaEvalQuestion.last_result == EvalLast["pass" if last == "通过" else "fail"])
    elif last == "不可判定":
        stmt = stmt.where(status == "unknown", QaEvalQuestion.last_result.is_(None))
    elif last == "未运行":
        stmt = stmt.where(QaEvalQuestion.last_result.is_(None), or_(status.is_(None), status != "unknown"))
    rows, total = await repo.list_page(stmt, page)
    metrics, _ = await catalog.directory(session, ctx.ver, include_dims=False)
    counts = await repo.group_counts()
    return EvalQListOut.of(
        [service.eval_q_out(q, metrics) for q in rows],
        total,
        page,
        group_counts=[GroupCountOut(group=g, n=n) for g, n in counts.items()],
    )


@router.get("/expectations/meta")
async def metadata(session: SessionDep, user: CurrentUserDep):
    from app.modules.qa.capability_context import capabilities
    from app.modules.qa.intent import action_catalog

    metrics, dims = await catalog.directory(session)
    caps = await capabilities(session, user)
    visible = {m["id"]: m for m in caps.get("metrics") or []}
    return {
        "metrics": [
            {**m, "api": visible[m["code"]].get("api")} for m in metrics.values() if m["code"] in visible
        ],
        "dims": dims,
        "groups": list(EVAL_GROUPS),
        "actions": await action_catalog(session, user),
    }


async def question(session, code, *, locked=False):
    stmt = select(QaEvalQuestion).where(
        QaEvalQuestion.code == code,
        QaEvalQuestion.kind == "semplan",
        QaEvalQuestion.ontology_id == require_ontology_id(session),
    )
    if locked:
        stmt = stmt.with_for_update()
    row = await session.scalar(stmt)
    if row is None:
        raise NotFound("评测题不存在")
    return row


@router.get("/questions/{code}/expectation")
async def expectation(code: str, session: SessionDep, user: CurrentUserDep):
    row = await question(session, code)
    return {
        "id": row.code,
        "question": row.question,
        "expectedPlan": row.expect,
        "resultJson": json.dumps(row.expect["result"], ensure_ascii=False, indent=2)
                      if (row.expect or {}).get("result") is not None else None,
        "scenarioExpectedJson": [json.dumps(turn["expectedPlan"], ensure_ascii=False, indent=2)
                                 if isinstance(turn, dict) and "expectedPlan" in turn else None
                                 for turn in (row.expect or {}).get("scenario") or []],
        "group": row.group_name,
        "baseDigest": digest(row.expect),
        "evaluation": (row.meta or {}).get("evaluation"),
    }


@router.put(
    "/questions/{code}/expectation",
    response_model=EvalQOut,
    dependencies=[Depends(require_func("qa-tuning", "manage"))],
)
async def save_expectation(code: str, body: ExpectationIn, session: SessionDep, user: CurrentUserDep):
    row = await question(session, code, locked=True)
    if digest(row.expect) != body.base_digest:
        raise AppError(
            "期望已被其他编辑修改，请重新读取后核对", code="QA_EVAL_EXPECTATION_CONFLICT", status_code=409
        )
    await require_idle(session)
    data, metrics = await validate_plan(session, user, body.expected_plan)
    # Keep old presentation metadata; explicit v2 assertions supersede time/filter prose.
    retained = {key: value for key, value in (row.expect or {}).items() if key not in ("allowClarify", "refuse")}
    row.expect = {**retained, **data}
    row.last_result = None
    row.meta = {**(row.meta or {}), "evaluation": {"status": "unrun", "expectedDigest": digest(row.expect)}}
    await audit(session, user, action="qa.eval.expectation.save", target=code)
    await session.flush()
    return service.eval_q_out(row, metrics)


async def require_idle(session):
    from app.db.dialects import get_adapter

    await get_adapter(session).xact_lock(session, "qa.eval_run.code")
    active = await session.scalar(
        select(QaEvalRun.code)
        .where(
            (QaEvalRun.status == RunStatus.running)
            | ((QaEvalRun.status == RunStatus.queued) & QaEvalRun.queue_job_id.is_not(None))
        )
        .limit(1)
    )
    if active:
        raise AppError("评测运行期间不能修改期望，请等待本轮结束", code="QA_EVAL_BUSY", status_code=409)


async def validate_plan(session, user, plan):
    from app.modules.qa.intent import action_catalog

    data = plan.model_dump(mode="json", by_alias=True)
    for key in ("allowClarify", "refuse"):
        if data.get(key) is None:
            data.pop(key, None)
    for index, turn in enumerate(plan.scenario):
        if not isinstance(turn, str):
            checked, _ = await validate_plan(session, user, turn.expected_plan)
            data["scenario"][index]["expectedPlan"] = checked
    metrics, _ = await catalog.directory(session, include_dims=False)
    if plan.metric and catalog.metric_of(metrics, plan.metric) is None:
        raise AppError("指标不在当前本体目录", code="QA_EVAL_EXPECTATION_INVALID", status_code=422)
    if plan.metric:
        from app.modules.qa.capability_context import capabilities

        caps = await capabilities(session, user)
        selected = catalog.metric_of(metrics, plan.metric)
        current = next((m for m in caps.get("metrics") or [] if m["id"] == selected["code"]), None)
        if current is None:
            raise AppError("指标不在当前权限能力目录", code="QA_EVAL_EXPECTATION_INVALID", status_code=422)
        data["metricApi"] = current.get("api")
    if plan.action:
        action = next((a for a in await action_catalog(session, user) if a["id"] == plan.action), None)
        if action is None or action.get("targetKind") != plan.target.obj_kind:
            raise AppError(
                "动作或目标类型不在当前权限目录", code="QA_EVAL_EXPECTATION_INVALID", status_code=422
            )
        params = {p["api"]: p for p in action.get("params") or []}
        try:
            values = structured_params(plan.params)
            if (
                set(values) - params.keys()
                or any(
                    p["required"] and (key not in values or values[key] is None) for key, p in params.items()
                )
                or any(not param_valid(params[key]["type"], value) for key, value in values.items())
            ):
                raise ValueError()
        except (Unavailable, ValueError, TypeError):
            raise AppError(
                "动作参数须使用目录 API 键、完整必填项和真实类型",
                code="QA_EVAL_EXPECTATION_INVALID",
                status_code=422,
            ) from None
    return data, metrics


@router.get("/gate")
async def release_gate(session: SessionDep, user: CurrentUserDep):
    from app.modules.qa.eval.quality import check_release_quality, gate_row

    row = await gate_row(session)
    return {"config": {"enabled": bool(row and row.enabled), **(row.config if row else {})},
            "baseDigest": digest({"enabled": bool(row and row.enabled), "config": row.config if row else {}}),
            "quality": await check_release_quality(session)}


@router.put("/gate", dependencies=[Depends(require_func("qa-tuning", "manage"))])
async def save_gate(body: GateConfig, session: SessionDep, user: CurrentUserDep):
    from app.modules.qa.eval.quality import gate_row
    from app.modules.qa.models import QaEvalGate
    from app.db.dialects import get_adapter

    await get_adapter(session).xact_lock(session, "ontology.publish")
    await get_adapter(session).xact_lock(session, "qa.eval.gate")
    row = await gate_row(session, locked=True)
    current = digest({"enabled": bool(row and row.enabled), "config": row.config if row else {}})
    if body.base_digest != current:
        raise AppError("评测门槛已变更，请刷新", code="QA_EVAL_GATE_CONFLICT", status_code=409)
    if len(set(body.question_ids)) != len(body.question_ids) or (body.enabled and not body.question_ids):
        raise AppError("启用门槛须选择唯一固定题集", code="QA_EVAL_GATE_INVALID", status_code=422)
    count = len((await session.scalars(select(QaEvalQuestion.code).where(QaEvalQuestion.code.in_(body.question_ids)))).all())
    if count != len(body.question_ids):
        raise NotFound("门槛题目不存在")
    if row is None:
        row = QaEvalGate()
        session.add(row)
    row.enabled = body.enabled
    row.config = {"questionIds": sorted(body.question_ids), "minPassRate": body.min_pass_rate,
                  "maxAgeHours": body.max_age_hours, "userId": user.id, "tenantId": user.tenant_id,
                  "dataPurpose": session.info.get("data_purpose")}
    await audit(session, user, action="qa.eval.gate.save", target=str(require_ontology_id(session)))
    await session.flush()
    return await release_gate(session, user)


class GateRunIn(ApiModel):
    selected_only: bool = False


@router.post("/gate/run", status_code=202, dependencies=[Depends(require_func("qa-tuning", "manage"))])
async def run_gate(session: SessionDep, user: CurrentUserDep, body: GateRunIn = GateRunIn()):
    from app.core import clock
    from app.modules.qa.eval.quality import gate_row, prepare_run
    from app.modules.qa.eval.queue import defer

    await require_idle(session)
    gate = await gate_row(session)
    if not gate or not gate.config.get("questionIds") or gate.config.get("userId") != user.id:
        raise AppError("请以门槛配置身份选择固定题集后启动", code="QA_EVAL_GATE_INVALID", status_code=422)
    if gate.config.get("dataPurpose") != session.info.get("data_purpose"):
        raise AppError("请使用门槛配置时的授权用途启动", code="QA_EVAL_GATE_INVALID", status_code=422)
    run = QaEvalRun(code="ER-" + uuid4().hex[:20], run_at=clock.now(), trigger_label="发布前回放",
                    scope=f"固定题集 {len(gate.config['questionIds'])} 题", total=0, passed=0,
                    status=RunStatus.queued, operator=user.name,
                    execution_context={"ontologyId": require_ontology_id(session), "userId": user.id,
                                       "tenantId": user.tenant_id, "questionIds": gate.config["questionIds"],
                                       "selectedOnly": body.selected_only})
    await prepare_run(session, user, run)
    session.add(run)
    await session.flush()
    run.queue_job_id = await defer(session, run.code, selected_only=body.selected_only)
    await audit(session, user, action="qa.eval.gate.run", target=run.code)
    return {"id": run.code, "queueJobId": run.queue_job_id, "selectedOnly": body.selected_only}


async def owned_run(session, user, code, *, locked=True):
    stmt = select(QaEvalRun).where(QaEvalRun.code == code)
    run = await session.scalar(stmt.with_for_update() if locked else stmt)
    if run is None or (run.execution_context or {}).get("userId") != user.id:
        raise NotFound("评测运行不存在")
    return run


@router.post("/runs/{code}/cancel", dependencies=[Depends(require_func("qa-tuning", "manage"))])
async def cancel_run(code: str, session: SessionDep, user: CurrentUserDep):
    from app.modules.qa.eval.queue import cancel_pending

    run = await owned_run(session, user, code)
    if run.status in (RunStatus.running, RunStatus.queued):
        if run.queue_job_id is not None:
            await cancel_pending(session, code, run.queue_job_id)
        run.status = RunStatus.failed
        run.note = "用户取消；已提交轮次保留，可恢复"
        run.execution_context = {**(run.execution_context or {}), "cancelled": True}
        await audit(session, user, action="qa.eval.cancel", target=code)
    return {"id": code, "status": run.status.value}


@router.post("/runs/{code}/resume", status_code=202, dependencies=[Depends(require_func("qa-tuning", "manage"))])
async def resume_run(code: str, session: SessionDep, user: CurrentUserDep):
    from app.db.dialects import get_adapter
    from app.modules.qa.eval.quality import ENVIRONMENT_KEYS, environment_snapshot
    from app.modules.qa.eval.queue import defer, original_job_state

    await require_idle(session)
    if not await get_adapter(session).try_xact_lock(session, f"qa.eval_run.{require_ontology_id(session)}.{code}"):
        raise AppError("原执行器仍在退出，请稍后恢复", code="QA_EVAL_BUSY", status_code=409)
    run = await owned_run(session, user, code)
    if run.status != RunStatus.failed:
        raise AppError("仅中断或取消的运行可恢复", code="QA_EVAL_RESUME_INVALID", status_code=409)
    if run.queue_job_id is not None and await original_job_state(session, code, run.queue_job_id) in ("todo", "doing"):
        raise AppError("原队列任务仍未结束，请稍后核对再恢复", code="QA_EVAL_BUSY", status_code=409)
    current = await environment_snapshot(session, user)
    if (run.execution_context or {}).get("dataPurpose") != session.info.get("data_purpose"):
        raise AppError("请使用原运行的授权用途恢复", code="QA_EVAL_SNAPSHOT_CHANGED", status_code=409)
    if any((run.execution_context or {}).get(key) != current[key] for key in ENVIRONMENT_KEYS):
        raise AppError("定义、模型、权限或执行与评分引擎版本已变化，请创建新运行", code="QA_EVAL_SNAPSHOT_CHANGED", status_code=409)
    run.status = RunStatus.queued
    run.worker_id = None
    run.execution_context = {**(run.execution_context or {}), "cancelled": False}
    selected_only = bool((run.execution_context or {}).get("selectedOnly"))
    run.queue_job_id = await defer(session, code, selected_only=selected_only)
    await audit(session, user, action="qa.eval.resume", target=code)
    return {"id": code, "queueJobId": run.queue_job_id, "selectedOnly": selected_only}


@router.get("/runs/{code}/turns")
async def run_turns(code: str, session: SessionDep, user: CurrentUserDep):
    from app.modules.qa import retained
    from app.modules.qa.models import QaTurn

    run = await owned_run(session, user, code, locked=False)
    result = []
    for qid, progress in ((run.execution_context or {}).get("scenarioProgress") or {}).items():
        turns = []
        for outcome in progress.get("turns") or []:
            turn = await session.scalar(select(QaTurn).where(QaTurn.code == outcome["turnId"])) if outcome.get("turnId") else None
            turns.append({**outcome, "answer": await retained.project_turn(session, user, turn) if turn else None})
        result.append({"questionId": qid, "sessionId": progress["sessionId"], "turns": turns})
    return {"id": code, "cases": result,
            "control": {"selectedOnly": bool((run.execution_context or {}).get("selectedOnly")),
                        "queueJobId": run.queue_job_id,
                        "cliCommand": f"python -m app.modules.qa.eval.worker --ontology-id {run.ontology_id} --run-code {run.code} --queue-job-id {run.queue_job_id}"},
            "snapshot": {key: (run.execution_context or {}).get(key) for key in (
                "definitionDigest", "modelDigest", "permissionDigest", "evaluationEngineVersion",
                "questionSetDigest", "frozenAt", "finishedAt")}}


@router.post(
    "/questions",
    response_model=EvalQOut,
    status_code=201,
    dependencies=[Depends(require_func("qa-tuning", "manage"))],
)
async def create_question(body: CreateExpectationIn, session: SessionDep, user: CurrentUserDep):
    await require_idle(session)
    if body.group is not None and body.group not in EVAL_GROUPS:
        raise AppError("分组不在现有题库分类中，可留空", code="QA_EVAL_EXPECTATION_INVALID", status_code=422)
    existing = await session.scalar(
        select(QaEvalQuestion.code).where(
            QaEvalQuestion.question == body.question,
            QaEvalQuestion.ontology_id == require_ontology_id(session),
        )
    )
    if existing:
        raise AppError(
            "本体中已有同题用例，请配置原用例",
            code="QA_EVAL_QUESTION_EXISTS",
            status_code=409,
            details={"id": existing},
        )
    data, metrics = await validate_plan(session, user, body.expected_plan)
    row = QaEvalQuestion(
        code="EQ-" + uuid4().hex[:20],
        question=body.question,
        group_name=body.group,
        kind=EvalKind.semplan,
        expect=data,
        last_result=None,
        meta={"source": "manual", "evaluation": {"status": "unrun", "expectedDigest": digest(data)}},
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        raise AppError(
            "同题用例已由另一请求创建，请刷新题库", code="QA_EVAL_QUESTION_EXISTS", status_code=409
        ) from None
    await audit(session, user, action="qa.eval.question.create", target=row.code)
    return service.eval_q_out(row, metrics)

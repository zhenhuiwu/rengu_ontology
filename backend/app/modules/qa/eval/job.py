"""T11 运行评测的后台任务：逐题走真实问数会话链路，按期望语义计划判定，
结果写 qa_eval_run / qa_eval_fail。

- 复用 eval/run.py 的做法：每题在只读连接的事务里跑、整体回滚，不改任何数据和口径。
- 保留指标/维度和显式拒答/追问合同；时间、过滤和动作目标/完整类型化参数按 eval/contracts.py。
  缺少可信证据或旧自然语言期望为不可判定，绝不计通过。
- Procrastinate持久队列，独立QA worker执行；每次运行持有全局与单run会话锁。
  启动只把无人执行的运行中任务标失败，保留已提交结果；不重跑已经完成的题。
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Any
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.common.ontology import require_ontology_id, set_ontology_scope
from app.core import clock
from app.core.errors import AppError
from app.db.dialects import get_adapter
from app.jobs.scope import scoped_sessions, workspace_ids
from app.modules.qa import catalog, chain
from app.modules.qa.eval.contracts import describe, digest
from app.modules.qa.eval.scoring import Evaluation, score
from app.modules.qa.eval.quality import ENVIRONMENT_KEYS, EVALUATION_ENGINE_VERSION, prepare_run
from app.modules.qa.llm import LLMClient
from app.modules.qa.models import EvalLast, FailKind, QaEvalFail, QaEvalQuestion, QaEvalRun, RunStatus
from app.modules.qa.readonly import scope_readonly_conn

log = logging.getLogger(__name__)

ALL = ("all", "全部")


def questions_query(group: str | None):
    stmt = select(QaEvalQuestion).where(QaEvalQuestion.kind == "semplan").order_by(QaEvalQuestion.code)
    if group and group not in ALL:
        stmt = stmt.where(QaEvalQuestion.group_name == group)
    return stmt


def own_question(q: QaEvalQuestion, ontology_id: int) -> bool:
    """自动题（eval_gen）只在生成它的工作空间里跑（表已按本体 RLS 隔离，这里兜底）；人工题照旧。"""
    meta = q.meta or {}
    return not meta.get("auto") or meta.get("ontologyId") == ontology_id


def _stem(name: str) -> str:
    return re.sub(r"[（(].*?[）)]", "", name).strip()


_SQL_UNKNOWN = object()


def _expected_response_matches(expect, kind, snap, sql):
    """Only an explicit, reviewed rubric can accept a non-answer; omitted SQL is unknown."""
    ans = snap.get("answer") or {}
    if sql is not None or any(k in snap or k in ans for k in ("table", "action")):
        return False
    if "refuse" in expect:
        want = expect["refuse"]
        return (
            "allowClarify" not in expect
            and isinstance(want, dict)
            and set(want) == {"code", "reason"}
            and want["code"] == "NO_DATA"
            and isinstance(want["reason"], str)
            and bool(want["reason"].strip())
            and kind == "denied"
            and "answer" not in snap
            and snap.get("code") == "NO_DATA"
            and snap.get("bold") == want["reason"]
        )
    want = expect.get("allowClarify")
    actual = ans.get("clarify")
    if (
        not isinstance(want, dict)
        or set(want) != {"term", "options"}
        or not isinstance(want["term"], str)
        or not want["term"].strip()
        or not isinstance(want["options"], list)
        or not 2 <= len(want["options"]) <= 6
        or any(not isinstance(x, str) or not x.strip() for x in want["options"])
        or len(set(want["options"])) != len(want["options"])
        or kind != "answer"
        or ans.get("card") != "clarify"
        or not isinstance(ans.get("text"), str)
        or not ans["text"].strip()
        or not isinstance(actual, dict)
        or actual.get("term") != want["term"]
        or actual.get("chosen") is not None
    ):
        return False
    options = actual.get("options")
    if not isinstance(options, list) or len(options) != len(want["options"]):
        return False
    if any(
        not isinstance(x, dict)
        or not isinstance(x.get("label"), str)
        or not isinstance(x.get("value"), str)
        or not x["value"].strip()
        for x in options
    ):
        return False
    return (
        len({x["value"] for x in options}) == len(options)
        and len({x["label"] for x in options}) == len(options)
        and {x["label"] for x in options} == set(want["options"])
    )


def _judge_basic(
    q: QaEvalQuestion,
    kind: str,
    snap: dict[str, Any],
    metrics: catalog.Metrics,
    *,
    sql: Any = _SQL_UNKNOWN,
) -> tuple[FailKind, str] | None:
    """返回 None = 通过；否则 (失败类型, 实际结果文字)。"""
    if (q.expect or {}).get("action"):
        return _judge_action_basic(q, kind, snap, sql=sql)
    m = catalog.metric_of(metrics, (q.expect or {}).get("metric"))
    if m is None or not _stem(m["name"]):
        return FailKind.metric_not_recalled, "期望指标不可用：数据库目录中不存在该指标"
    ans = snap.get("answer") or {}
    if "refuse" in (q.expect or {}) or (ans.get("card") == "clarify" and "allowClarify" in (q.expect or {})):
        if _expected_response_matches(q.expect, kind, snap, sql):
            return None
        return FailKind.metric_not_recalled, "回答不满足已声明的拒答/追问合同"
    if kind == "denied":
        return FailKind.metric_not_recalled, f"拒答（{snap.get('tag', '')}）：{snap.get('bold', '')}"
    if ans.get("card") == "clarify":
        return FailKind.metric_not_recalled, f"反问：{ans.get('text', '')}"
    if kind == "empty":
        return FailKind.missing_filter, "查询结果为 0 行"
    if (q.expect or {}).get("schemaVersion") == 2 and kind == "answer" and ans.get("card") == "table":
        return None  # Structured scoring decides whether the execution evidence proves the metric.
    table = ans.get("table") or {}
    cols = [str(c.get("title") or c.get("key") or "") for c in table.get("columns") or []]
    hay = " ".join(cols)  # 只看列名：table.title 是问题原文，text 由列名拼出
    exp = q.expect or {}
    if _stem(m["name"]) not in hay:
        return FailKind.wrong_metric, f"按 {'、'.join(cols) or '--'} 回答，未出现「{m['name']}」"
    miss = [d for d in exp.get("dims") or [] if not any(d in c or c in d for c in cols if c)]
    if miss:
        return FailKind.dim_mismatch, f"缺少维度 {'、'.join(miss)}（实际列 {'、'.join(cols) or '--'}）"
    return None


def _judge_action_basic(
    q: QaEvalQuestion, kind: str, snap: dict[str, Any], *, sql: Any = _SQL_UNKNOWN
) -> tuple[FailKind, str] | None:
    """动作题（eval_gen）：回答是期望动作的建议卡就算通过（只建议，从不执行）。"""
    want = (q.expect or {})["action"]
    ans = snap.get("answer") or {}
    if "refuse" in (q.expect or {}) or (ans.get("card") == "clarify" and "allowClarify" in (q.expect or {})):
        if _expected_response_matches(q.expect, kind, snap, sql):
            return None
        return FailKind.metric_not_recalled, "回答不满足已声明的拒答/追问合同"
    if kind == "denied":
        return FailKind.metric_not_recalled, f"拒答（{snap.get('tag', '')}）：{snap.get('bold', '')}"
    action = ans.get("action") if ans.get("card") == "action" else None
    if not isinstance(action, dict):
        return FailKind.metric_not_recalled, f"未给出动作建议（{ans.get('card') or kind}）"
    if action.get("type") != want:
        return FailKind.wrong_metric, f"建议了动作 {action.get('type') or '--'}，期望 {want}"
    return None


def failure_kind(result: Evaluation) -> FailKind:
    return {"time": FailKind.time_parse, "action": FailKind.wrong_metric,
            "dimensions": FailKind.dim_mismatch, "metric": FailKind.metric_not_recalled}.get(
                result.dimension, FailKind.missing_filter)


def evaluate(q, kind, snap, metrics, *, sql=_SQL_UNKNOWN) -> Evaluation:
    expect = q.expect or {}
    if expect.get("scenario"):
        return score(expect, snap, sql)
    if expect.get("refuse") or expect.get("allowClarify"):
        if _expected_response_matches(expect, kind, snap, sql):
            return Evaluation("pass", "RESPONSE_CONTRACT_MATCH", "显式拒答/追问合同通过")
        return Evaluation("fail", "RESPONSE_MISMATCH", "回答不满足已声明的拒答/追问合同")
    if kind == "empty" and expect.get("result"):
        snap = {**snap, "table": {"items": [], "columns": []}}
    if kind == "empty" and not expect.get("result"):
        return Evaluation("unknown", "EMPTY_RESULT", "零行本身不能证明过滤缺失或时间正确")
    if kind == "unavailable":
        return Evaluation("unknown", "METRIC_UNAVAILABLE", "当前本体目录无法核对期望指标", "metric")
    baseline = None if expect.get("expectedSql") and expect.get("result") else _judge_basic(q, kind, snap, metrics, sql=sql)
    if baseline:
        return Evaluation("fail", "RESPONSE_MISMATCH", baseline[1],
                          {FailKind.dim_mismatch: "dimensions", FailKind.wrong_metric: "action"}.get(
                              baseline[0], "metric"))
    return score(expect, snap, sql)


def judge(q, kind, snap, metrics, *, sql=_SQL_UNKNOWN) -> tuple[FailKind, str] | None:
    """Compatibility for existing manual/auto evaluators; unknown has an explicit, stable prefix."""
    result = evaluate(q, kind, snap, metrics, sql=sql)
    return None if result.status == "pass" else (failure_kind(result), result.actual)


def judge_action(q, kind, snap, *, sql=_SQL_UNKNOWN) -> tuple[FailKind, str] | None:
    return judge(q, kind, snap, {}, sql=sql)


async def execute(
    session: AsyncSession,
    conn: AsyncConnection,
    llm: LLMClient,
    user: Any,
    run: QaEvalRun,
    group: str | None,
    *,
    checkpoint: Callable[[], Awaitable[None]] | None = None,
    limit: int | None = None,
) -> QaEvalRun:
    """跑完更新 run（passed / status=已完成）与每题 last_result。

    checkpoint 每题后调用（后台任务里 commit 让前端看到进度）。
    """
    from types import SimpleNamespace
    from app.modules.qa.eval.quality import environment_snapshot
    await session.refresh(run, with_for_update=True)
    if run.status == RunStatus.queued:
        run.status = RunStatus.running
        await session.flush()
    if run.status != RunStatus.running:
        return run
    context = run.execution_context or {}
    if not any(key in context for key in ("questions", "evaluationResults", "scenarioProgress")) and not getattr(run, "passed", 0):
        await prepare_run(session, user, run, group)
    context = dict(run.execution_context or {})
    if context.get("evaluationEngineVersion") != EVALUATION_ENGINE_VERSION:
        raise AppError("执行与评分引擎版本已变化，请创建新评测运行", code="QA_EVAL_SNAPSHOT_CHANGED", status_code=409)
    frozen = context["questions"][:limit]
    ids = [q["id"] for q in frozen]
    rows = {q.code: q for q in (await session.scalars(select(QaEvalQuestion).where(QaEvalQuestion.code.in_(ids)))).all()}
    metrics, _ = await catalog.directory(session)
    completed = context.get("evaluationResults") or {}
    run.total = len(frozen)
    run.passed = sum(r.get("status") == "pass" for r in completed.values())
    summary = {"passed": run.passed, "failed": sum(r.get("status") == "fail" for r in completed.values()),
               "unknown": sum(r.get("status") == "unknown" for r in completed.values()),
               "unrun": len(frozen) - len(completed), "unknownKinds": {}}
    run.execution_context = {**(run.execution_context or {}), "evaluationSummary": dict(summary)}
    await session.flush()
    if checkpoint:
        await checkpoint()
    for frozen_q in frozen:
        if frozen_q["id"] in completed:
            continue
        q = rows.get(frozen_q["id"])
        if q is None:
            raise AppError("固定题集已缺失", code="QA_EVAL_SNAPSHOT_CHANGED", status_code=409)
        expected = frozen_q["expectedPlan"] or {}
        elapsed_ms = None
        try:
            exp = expected
            if exp.get("schemaVersion") != 2 and not (
                "refuse" in exp or "allowClarify" in exp
            ):
                result = score(exp, {}, None)  # Unreviewed/incomplete scene: do not spend a model call.
            elif not exp.get("action") and not exp.get("refuse") and not exp.get("allowClarify") and catalog.metric_of(metrics, exp.get("metric")) is None:
                kind, snap, sql = "unavailable", {}, None
                result = evaluate(SimpleNamespace(expect=exp), kind, snap, metrics, sql=sql)
            else:
                result = await execute_scenario(session, conn, llm, user, run, frozen_q, metrics, checkpoint=checkpoint)
                turns = ((run.execution_context or {}).get("scenarioProgress", {}).get(q.code) or {}).get("turns", [])
                if turns and all(type(t.get("elapsedMs")) is int for t in turns):
                    elapsed_ms = sum(t["elapsedMs"] for t in turns)
            current = await environment_snapshot(session, user)
            if any(current[key] != context.get(key) for key in ENVIRONMENT_KEYS):
                raise AppError("固定评测快照发生变化", code="QA_EVAL_SNAPSHOT_CHANGED", status_code=409)
        except (AppError, DBAPIError) as e:  # SQL 被拒 / 超时 / 大模型失败：记失败，不中断整轮
            code = getattr(e, "code", None) or type(e).__name__
            if code == "QA_EVAL_SNAPSHOT_CHANGED":
                raise
            result = Evaluation("fail", "EXECUTION_FAILED", f"执行失败：{code}", "metric")
        await session.refresh(run, with_for_update=True)
        if run.status != RunStatus.running:
            return run
        await session.refresh(q)
        expectation_current = digest(q.expect) == digest(expected)
        if result.status == "pass":
            run.passed += 1
            if expectation_current:
                q.last_result = EvalLast["pass"]
        else:
            if expectation_current:
                q.last_result = EvalLast["fail"] if result.status == "fail" else None
            fk = failure_kind(result)
            session.add(QaEvalFail(run_id=run.id, question_id=q.id, kind=fk, actual=result.actual[:500]))
            if result.status == "unknown":
                summary["unknownKinds"][fk.value] = summary["unknownKinds"].get(fk.value, 0) + 1
        summary[{"pass": "passed", "fail": "failed", "unknown": "unknown"}[result.status]] += 1
        summary["unrun"] -= 1
        if expectation_current:
            q.meta = {**(q.meta or {}), "evaluation": {"status": result.status, "runId": run.code,
                      "checkedAt": clock.now().isoformat(), "expectedDigest": digest(expected),
                      "reasons": [{"code": result.code, "message": result.message, "dimension": result.dimension}],
                      "checks": result.checks}}
        run.execution_context = {**(run.execution_context or {}), "evaluationSummary": dict(summary),
            "evaluationResults": {**((run.execution_context or {}).get("evaluationResults") or {}),
                q.code: {"expectedDigest": digest(expected), "expectedPlan": expected,
                         "expectText": describe(expected, metrics), "status": result.status, "elapsedMs": elapsed_ms,
                         "reasons": [{"code": result.code, "message": result.message,
                                      "dimension": result.dimension}], "checks": result.checks}}}
        await session.flush()
        if checkpoint:
            await checkpoint()
    await session.refresh(run, with_for_update=True)
    if run.status != RunStatus.running:
        return run
    run.status = RunStatus.done
    run.note = None
    run.execution_context = {**(run.execution_context or {}), "finishedAt": clock.now().isoformat()}
    await session.flush()
    return run


async def execute_scenario(session, conn, llm, user, run, frozen, metrics, *, checkpoint=None):
    """Use the production session/turn path, with an isolated persistent conversation per case."""
    from types import SimpleNamespace
    from app.common.context import ViewContext
    from app.modules.qa.router import _ask_once
    from app.modules.qa.schemas import AskIn
    from app.modules.qa.models import QaSession
    from app.modules.qa.service import effective_user
    from app.modules.qa.eval.quality import environment_snapshot

    exp = frozen["expectedPlan"] or {}
    scenario = exp.get("scenario") or []
    if len(frozen["question"]) > 500:
        return Evaluation("unknown", "QUESTION_TOO_LONG", "题目超过真实问数入口的500字限制，请缩短题目")
    if any(isinstance(turn, str) for turn in scenario):
        return Evaluation("unknown", "SCENARIO_EXPECTATION_MISSING", "旧场景续问缺少逐轮结构化期望，请重新配置")
    ctx = ViewContext()
    pk, _ = await effective_user(session, user, ctx)
    context = run.execution_context or {}
    progress = dict((context.get("scenarioProgress") or {}).get(frozen["id"]) or {})
    sid = progress.get("sessionId")
    if not sid:
        await session.refresh(run, with_for_update=True)
        if run.status != RunStatus.running:
            await session.rollback()
            return Evaluation("unknown", "EVALUATION_CANCELLED", "评测已取消")
        context = run.execution_context or {}
        sid = "E" + uuid4().hex[:24]
        session.add(QaSession(code=sid, owner_id=pk, origin="evaluation", title="评测 · " + frozen["question"][:40],
                              last_at=clock.now(), scope=context.get("scope"), caliber=context.get("caliber")))
        await session.flush()
        progress = {"sessionId": sid, "turns": []}
        run.execution_context = {**context, "scenarioProgress": {**(context.get("scenarioProgress") or {}), frozen["id"]: progress}}
        if checkpoint:
            await checkpoint()
    turns = [{"question": frozen["question"], "expectedPlan": {**exp, "scenario": []}}, *scenario]
    if progress["turns"] and progress["turns"][-1].get("turnId") is None:
        last = progress["turns"][-1]
        return Evaluation("fail", last["code"], f"第 {last['index'] + 1} 轮 {last['message']}")
    for index, turn_def in enumerate(turns):
        if index < len(progress["turns"]):
            continue
        await session.refresh(run)
        if run.status != RunStatus.running:
            return Evaluation("unknown", "EVALUATION_CANCELLED", "评测已取消")
        current = await environment_snapshot(session, user)
        if any((run.execution_context or {}).get(key) != current[key] for key in ENVIRONMENT_KEYS):
            raise AppError("固定评测快照发生变化", code="QA_EVAL_SNAPSHOT_CHANGED", status_code=409)
        conversation = await session.scalar(select(QaSession).where(QaSession.code == sid).execution_options(populate_existing=True))
        if conversation is None or conversation.scope != context.get("scope") or conversation.caliber != context.get("caliber"):
            raise AppError("隔离评测会话已变化", code="QA_EVAL_CONTEXT_CHANGED", status_code=409)
        head = progress["turns"][-1]["turnId"] if progress["turns"] else None
        turn_code = None
        turn_started = perf_counter()
        turn_ms = None
        try:
            async with session.begin_nested():
                turn = await _ask_once(session, conn, llm, user, ctx, pk, sid,
                                       AskIn(question=turn_def["question"], expected_head=head))
                turn_ms = round((perf_counter() - turn_started) * 1000)
                result = evaluate(SimpleNamespace(expect=turn_def["expectedPlan"]), turn.kind.value,
                                  {**turn.snapshot, "_evaluationResultLimit": chain.ROW_LIMIT}, metrics, sql=turn.sql_text)
                turn_code = turn.code
        except (AppError, DBAPIError) as error:
            code = getattr(error, "code", None) or type(error).__name__
            message = error.message if isinstance(error, AppError) and code == "QA_CONTEXT_INVALID" else code
            result = Evaluation("fail", "EXECUTION_FAILED", f"执行失败：{code}：{message}" if message != code else f"执行失败：{code}")
        # Refresh before publication so a concurrent cancellation cannot be overwritten.
        await session.refresh(run, with_for_update=True)
        if run.status != RunStatus.running:
            await session.rollback()
            return Evaluation("unknown", "EVALUATION_CANCELLED", "评测已取消")
        progress = {**progress, "turns": [*progress["turns"], {"turnId": turn_code, "index": index, "elapsedMs": turn_ms,
                    "status": result.status, "code": result.code, "message": result.message,
                    "checks": result.checks, "expectedDigest": digest(turn_def["expectedPlan"])}]}
        context = run.execution_context or {}
        run.execution_context = {**context, "scenarioProgress": {**(context.get("scenarioProgress") or {}), frozen["id"]: progress}}
        await session.flush()
        if checkpoint:
            await checkpoint()
        if turn_code is None:
            break
    outcomes = progress["turns"]
    failed = next((r for r in outcomes if r["status"] == "fail"), None)
    unknown = next((r for r in outcomes if r["status"] == "unknown"), None)
    issue = failed or unknown
    if issue:
        return Evaluation(issue["status"], issue["code"], f"第 {issue['index'] + 1} 轮 {issue['message']}")
    return Evaluation("pass", "SCENARIO_MATCH", f"同一隔离会话 {len(turns)} 轮全部通过")


# ---------------------------------------------------------------- 持久队列执行与孤儿恢复
_WORKER_ID: str | None = None


def current_worker_id() -> str | None:
    return _WORKER_ID


@asynccontextmanager
async def worker_lifespan() -> AsyncIterator[None]:
    """专用QA worker寿命内登记进程归属；不占用API进程连接。"""
    from app.db.session import get_engine

    global _WORKER_ID
    worker_id = uuid4().hex  # lifespan 内生成，防止 pre-fork 部署继承同一个标识。
    async with get_engine().connect() as connection:
        session = AsyncSession(bind=connection)
        async with get_adapter(session).session_lock(connection, f"qa.eval_worker.{worker_id}"), session:
            _WORKER_ID = worker_id
            try:
                yield
            finally:
                _WORKER_ID = None


async def _background(
    run_code: str,
    group: str | None = None,
    llm: LLMClient | None = None,
    user: Any = None,
    *,
    ontology_id: int | None = None,
) -> None:
    from app.db.session import get_engine

    if ontology_id is None:
        raise AppError("评测任务缺少本体工作空间，不能推断执行范围", code="ONTOLOGY_CONTEXT_REQUIRED", status_code=422)

    # 同一连接跨逐题commit持有全局和单run锁；Procrastinate本身也使用全局lock。
    async with get_engine().connect() as connection:
        session = AsyncSession(bind=connection, expire_on_commit=False)
        session.info["workspace_worker"] = True
        await set_ontology_scope(session, ontology_id)
        status = await session.scalar(select(QaEvalRun.status).where(QaEvalRun.code == run_code))
        await session.rollback()
        if status not in (RunStatus.queued, RunStatus.running):
            await session.close()
            return
        adapter = get_adapter(session)
        async with (
            adapter.session_lock(connection, f"qa.eval.execution.{ontology_id}"),
            adapter.session_lock(connection, f"qa.eval_run.{ontology_id}.{run_code}"),
            session,
        ):
            await _execute_background(session, run_code, group, llm, user)


async def _mark_failed(session: AsyncSession, run_code: str, owner: str | None, reason: str) -> None:
    await session.rollback()
    run = await session.scalar(
        select(QaEvalRun).where(QaEvalRun.ontology_id == require_ontology_id(session), QaEvalRun.code == run_code)
        .with_for_update().execution_options(populate_existing=True)
    )
    if run is not None and run.status == RunStatus.running and run.worker_id == owner:
        run.status = RunStatus.failed
        run.note = (f"分支试跑中断：{reason}，可重新试跑" if (run.execution_context or {}).get("releaseCandidate")
                    else f"运行中断：{reason}；已保留完成轮次，可在快照一致时恢复")
        await session.commit()


async def _execute_background(
    s: AsyncSession, run_code: str, group: str | None, llm: LLMClient | None, user: Any
) -> None:
    from app.common.auth import check_func, resolve_user
    from app.db.session import get_qa_readonly_engine
    from app.modules.qa.llm import get_llm

    run = await s.scalar(select(QaEvalRun).where(
        QaEvalRun.ontology_id == require_ontology_id(s), QaEvalRun.code == run_code,
    ).with_for_update().execution_options(populate_existing=True))
    if run is None or run.status not in (RunStatus.queued, RunStatus.running):
        return  # 重复交付/迟到任务不能覆盖恢复后的终态。
    s.info["eval_reuse_definitions"] = True
    owner = current_worker_id()
    run.worker_id, run.status = owner, RunStatus.running
    await s.commit()
    try:
        context = run.execution_context or {}
        s.info["data_purpose"] = context.get("dataPurpose")
        if context.get("ontologyId", run.ontology_id) != require_ontology_id(s):
            raise AppError("评测工作空间上下文不匹配", code="ONTOLOGY_SCOPE_CONFLICT", status_code=409)
        if context:
            user = await resolve_user(s, context["userId"], context.get("tenantId"))
            check_func(user, "qa-tuning", "manage")
            group = context.get("group")
        if llm is None:
            from app.modules.admin.model_settings import load_model_runtime

            llm = get_llm(await load_model_runtime(s, "qa"))  # 仅在worker内解密，不持久化客户端或凭据。
        if context.get("releaseCandidate"):
            await execute_branch(s, llm, user, run, group)
        else:
            async with get_qa_readonly_engine().connect() as conn:
                tr = await conn.begin()
                await scope_readonly_conn(conn, require_ontology_id(s))
                await conn.execute(text("set local statement_timeout = 15000"))
                try:
                    await execute(s, conn, llm, user, run, group, checkpoint=s.commit)
                finally:
                    await tr.rollback()
        await s.commit()
    except asyncio.CancelledError:
        await _mark_failed(s, run_code, owner, "worker关闭或任务取消")
        raise
    except Exception as exc:
        log.exception("eval run %s failed", run_code)
        await _mark_failed(s, run_code, owner, str(getattr(exc, "code", None) or type(exc).__name__))
        raise  # Procrastinate job也记失败，不把执行失败当队列成功。


async def execute_branch(session, llm, user, run, group):
    """Each multi-turn case sees one candidate. Give queued publishers the lock between cases."""
    from app.common.auth import check_func, resolve_user
    from app.modules.delivery.models import DefinitionBranch
    from app.modules.delivery.service import checked_branch, get_row, staged_branch, version
    from app.modules.qa.eval.quality import environment_snapshot
    from app.modules.versioning.impact import scan_release_impact
    from app.modules.versioning.precheck import enforce_impact

    frozen = dict(run.execution_context or {})
    candidate = frozen["releaseCandidate"]
    questions = frozen["questions"]
    if not questions:
        raise AppError("分支试跑缺少固定题集", code="QA_EVAL_SNAPSHOT_CHANGED", status_code=409)
    results = dict(frozen.get("evaluationResults") or {})
    summary = dict(frozen.get("evaluationSummary") or {
        "passed": 0, "failed": 0, "unknown": 0, "unknownKinds": {}, "unrun": len(questions),
    })
    candidate_digest = frozen.get("candidateDefinitionDigest")
    summary["unknownKinds"] = dict(summary["unknownKinds"])
    for question in questions:
        if question["id"] in results:
            continue
        user = await resolve_user(session, frozen["userId"], frozen.get("tenantId"))
        check_func(user, "qa-tuning", "manage")
        session.info["governance_user"] = user
        row = await get_row(session, user, DefinitionBranch, candidate["branchId"], True)
        version(row, candidate["lockVersion"])
        preview, current = await checked_branch(session, user, row, candidate["choices"], candidate["reviewDigest"])
        await session.refresh(run, with_for_update=True)
        if run.status != RunStatus.running:
            return
        environment = await environment_snapshot(session, user)
        if current != candidate or any(frozen.get(key) != environment[key] for key in ENVIRONMENT_KEYS):
            raise AppError("分支、主线或评测环境已变化，请重新试跑", code="QA_EVAL_SNAPSHOT_CHANGED", status_code=409)
        async with staged_branch(session, user, preview, at=run.run_at):
            branch_env = await environment_snapshot(session, user)
            if candidate_digest and candidate_digest != branch_env["definitionDigest"]:
                raise AppError("候选定义已变化，请重新试跑", code="QA_EVAL_SNAPSHOT_CHANGED", status_code=409)
            candidate_digest = branch_env["definitionDigest"]
            enforce_impact(await scan_release_impact(session, environment["definitionSnapshot"], branch_env["definitionSnapshot"]))
            session.info["qa_definition_trial"] = True
            try:
                conn = await session.connection()
                await conn.execute(text("set local statement_timeout = 15000"))
                run.execution_context = {**frozen, **branch_env, "questions": [question],
                                         "evaluationResults": {}, "scenarioProgress": {}}
                await session.flush()
                result = await execute(session, conn, llm, user, run, group)
                if result.status != RunStatus.done:
                    return
                case = result.execution_context["evaluationResults"][question["id"]]
                unknowns = result.execution_context["evaluationSummary"]["unknownKinds"]
                failures = (await session.execute(select(QaEvalFail.question_id, QaEvalFail.kind, QaEvalFail.actual)
                            .join(QaEvalQuestion, QaEvalQuestion.id == QaEvalFail.question_id)
                            .where(QaEvalFail.run_id == run.id, QaEvalQuestion.code == question["id"]))).all()
            finally:
                session.info.pop("qa_definition_trial", None)
                session.info.pop("local_mirror_snapshot", None)
        await session.refresh(run, with_for_update=True)
        results[question["id"]] = case
        summary[{"pass": "passed", "fail": "failed", "unknown": "unknown"}[case["status"]]] += 1
        summary["unrun"] = len(questions) - len(results)
        for kind, count in unknowns.items():
            summary["unknownKinds"][kind] = summary["unknownKinds"].get(kind, 0) + count
        run.total, run.passed = len(questions), summary["passed"]
        run.execution_context = {**frozen, "evaluationSummary": dict(summary), "evaluationResults": dict(results),
                                 "candidateDefinitionDigest": candidate_digest}
        session.add_all(QaEvalFail(run_id=run.id, question_id=qid, kind=kind, actual=actual)
                        for qid, kind, actual in failures)
        if not summary["unrun"]:
            run.status, run.note = RunStatus.done, None
            run.execution_context = {**run.execution_context, "finishedAt": clock.now().isoformat()}
        await session.commit()


async def recover_interrupted_runs() -> int:
    """启动恢复：保留已提交的逐题进度，不碰仍由其他进程执行的任务。"""
    recovered = 0
    for ontology_id in await workspace_ids():
        from app.common.ontology import WorkspaceInactive
        try:
            recovered += await _recover_workspace(ontology_id)
        except WorkspaceInactive:
            continue
    return recovered


async def _recover_workspace(ontology_id: int) -> int:
    async with scoped_sessions(ontology_id)() as session:
        runs = (await session.scalars(select(QaEvalRun).where(QaEvalRun.status == RunStatus.running))).all()
        recovered = 0
        for run in runs:
            if run.worker_id and not await get_adapter(session).try_xact_lock(
                session, f"qa.eval_worker.{run.worker_id}"
            ):
                continue
            if not await get_adapter(session).try_xact_lock(session, f"qa.eval_run.{ontology_id}.{run.code}"):
                continue
            # 枚举后任务可能刚好完成；拿锁后再读，不能覆盖它的最终状态。
            await session.refresh(run)
            if run.status == RunStatus.running:
                run.status = RunStatus.failed
                if run.queue_job_id is not None:
                    from app.modules.qa.eval.queue import fail_interrupted

                    await fail_interrupted(session, run.queue_job_id)
                note = "运行中断：服务重启，已保留完成轮次，可在快照一致时恢复"
                run.note = f"{run.note}\n{note}" if run.note else note
                recovered += 1
        await session.commit()
        if recovered:
            log.warning("recovered %d interrupted eval runs", recovered)
        return recovered


def get_runner() -> Callable:
    """保留路由依赖名，执行已改为同事务Procrastinate入队。"""
    from app.modules.qa.eval.queue import defer

    return defer

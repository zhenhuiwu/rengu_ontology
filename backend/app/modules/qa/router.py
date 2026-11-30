"""问数（qa）只读接口第一批，挂在 /api/qa/v1（app/api.py）。字段形状对齐前端 mock。

版本快照（M3）：qa 不登记任何 SnapshotSectionBuilder——SECTION_OWNERS 里没有 qa 的 section，
qa 只订阅 X4 release.published（qa-api §8 X4、§9.2 qa_object_type_view、§12 #31）。
"""

import asyncio
import json
import logging
import re
from collections.abc import Callable
from contextlib import suppress
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import uuid4

from anyio import CancelScope
from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.common.audit import audit
from app.common.auth import CurrentUserDep, require_func
from app.common.context import ViewContextDep
from app.common.ontology import require_ontology_id, set_ontology_scope
from app.common.pagination import MAX_PAGE_SIZE, Page, PageParams
from app.core import clock
from app.core.errors import (
    AppError,
    DuplicateKey,
    EmptyInput,
    ExportForbidden,
    IdempotencyConflict,
    NotFound,
)
from app.core.state import InvalidTransition as StateInvalid
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.db.session import get_session as db_session
from app.modules.dynamic.catalog import DatabaseRefCatalog, get_catalog
from app.modules.dynamic.ports import PortsDep
from app.modules.dynamic.service import ActionService, AlertService
from app.modules.qa import catalog, chain, stream
from app.modules.qa.schemas import TurnRuleRunIn
from app.modules.qa import repo as r
from app.modules.qa import service as svc
from app.modules.qa import retained
from app.modules.qa.eval import job as eval_job
from app.modules.qa.llm import LLMClient, get_llm
from app.modules.qa.ontology_subgraph import invalidate_ontology_graph
from app.modules.qa.models import (
    CertStatus,
    EvalLast,
    FbStatus,
    FixKind,
    PageSourceKind,
    PageStatus,
    PermRequestStatus,
    QaCert,
    QaCertVariant,
    QaEvalRun,
    QaFeedback,
    QaFreqQuestion,
    QaPermissionRequest,
    QaQueryLog,
    QaSession,
    QaSynonymLink,
    QaTemplate,
    QaTurn,
    RunStatus,
    TurnKind,
)
from app.modules.qa.schemas import (
    AskIn,
    AskOut,
    CertCreateIn,
    CertOut,
    CertToggleIn,
    CertVariantsIn,
    EvalQListOut,
    EvalRunDetailOut,
    EvalRunIn,
    EvalRunOut,
    FavoriteOut,
    FbCertOut,
    FbSynonymIn,
    FbSynonymOut,
    FeedbackDetailOut,
    FreqOut,
    GroupCountOut,
    MetricRefOut,
    ObjectTypeOut,
    OptionOut,
    PageFullOut,
    PageListOut,
    PermRequestIn,
    PermRequestOut,
    PlanOptionsOut,
    RecalcIn,
    SessionCreateIn,
    SessionDetailOut,
    SessionOptionsOut,
    SessionOut,
    SessionPatchIn,
    SynonymOut,
    TemplateOut,
    TMetricOut,
    TuningSummaryOut,
    TurnActionStageIn,
    TurnResultOut,
    VoteIn,
    VoteOut,
)
from app.modules.versioning.service import VersioningService

_log = logging.getLogger(__name__)
router = APIRouter(tags=["qa"])


class QaSqlFailed(AppError):
    """[推断] W6：LLM 生成的 SQL 执行失败（库报错 / statement_timeout）。"""

    status_code = 422
    code = "QA_SQL_FAILED"
    message = "生成的查询执行失败，请换个问法再试"


# 功能权限（qa-api §1.3 权限表；页面 key 同前端 nav.ts:25/26/29/58）。require_func 现在是骨架桩，
# 挂上不生效，等 PDE 实现后自动生效。调优子路由统一挂在 tuning 上。
_WB = [Depends(require_func("qa-workbench", "view"))]
ActionCatalogDep = Annotated[DatabaseRefCatalog, Depends(get_catalog)]
_PG = [Depends(require_func("qa-pages", "view"))]
_OBJ = [Depends(require_func("object-search", "view"))]
tuning = APIRouter(prefix="/tuning", dependencies=[Depends(require_func("qa-tuning", "view"))])


def _kw(v: str | None) -> str | None:
    """关键词先 trim 再匹配（同前端 kw.trim()）；trim 后为空 = 不筛选。"""
    v = v.strip() if v else v
    return v or None


def page_dep(default: int) -> Callable[..., PageParams]:
    """骨架 `PageParamsDep`（pagination._page_params）的同款，只是默认条数按接口不同
    （qa-api §2–§7：12 / 10 / 15，同前端各页 PAGE_SIZE）。page 不设下限：0、负数由 `PageParams`
    收成 1（CONVENTIONS §3）；size 照骨架校验 1–MAX_PAGE_SIZE。越界页码由 list_page / Page.of 收拢。"""

    def _dep(
        page: Annotated[int, Query()] = 1,
        size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = default,
    ) -> PageParams:
        return PageParams(page=page, size=size)

    return _dep


P10 = Annotated[PageParams, Depends(page_dep(10))]
P12 = Annotated[PageParams, Depends(page_dep(12))]
P15 = Annotated[PageParams, Depends(page_dep(15))]

_RANGE_DAYS = {"today": 0, "7d": 6, "30d": 29}  # 同 QaSessionPanel：daysAgo <= N


# ---------------------------------------------------------------- 工作台


@router.get("/sessions", dependencies=_WB, response_model=Page[SessionOut], summary="W1 会话列表")
async def list_sessions(
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    p: P10,
    q: str | None = None,
    range_: Annotated[Literal["all", "today", "7d", "30d"], Query(alias="range")] = "all",
):
    pk, _ = await svc.effective_user(session, user, ctx)
    since = svc.day_start(_RANGE_DAYS[range_]) if range_ in _RANGE_DAYS else None
    repo = r.SessionRepo(session)
    rows, total = await repo.list_page(repo.list_query(pk, _kw(q), since), p)
    return Page.of([svc.session_out(s) for s in rows], total, p)


@router.get(
    "/sessions/{sid}", dependencies=_WB, response_model=SessionDetailOut, summary="W3 会话详情（全部轮次）"
)
async def get_session(sid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                      settled: bool = False):
    pk, _, viewer = await svc.effective_viewer(session, user, ctx)
    s = await svc.read_session(session, sid, settled=settled)
    # [推断] 非拥有者打开分享会话需按打开人重算（第一批未实现），先按不存在处理
    if s is None or s.owner_id != pk:
        raise NotFound("会话不存在", details={"id": sid})
    return await _detail_out(session, s, viewer)


async def _detail_out(session, s: QaSession, user) -> SessionDetailOut:
    """W3 详情；越权轮次带上是否已申请（W16 待审批）。"""
    ids = [t.id for t in s.turns if t.kind == TurnKind.denied]
    applied: set[int] = set()
    if ids:
        stmt = select(QaPermissionRequest.source_turn_id).where(
            QaPermissionRequest.source_turn_id.in_(ids),
            QaPermissionRequest.status == PermRequestStatus.pending,
        )
        applied = {x for x in (await session.scalars(stmt)).all() if x is not None}
    output = svc.session_detail_out(s, applied)
    output.turns = [await retained.project_turn(session, user, t, applied=t.id in applied) for t in s.turns]
    return output


async def _own_session(session, pk: int, sid: str) -> QaSession:
    s = await r.SessionRepo(session).detail(sid)
    if s is None or s.owner_id != pk:
        raise NotFound("会话不存在", details={"id": sid})
    return s


async def _caliber(session: AsyncSession, label: str | None, ver: str | None = None) -> str | None:
    return svc.check_caliber(label, await svc.variant_index(session, ver))


@router.post(
    "/sessions", dependencies=_WB, status_code=201, response_model=SessionDetailOut, summary="W2 新建会话"
)
async def create_session(
    body: SessionCreateIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    pk, _, viewer = await svc.effective_viewer(session, user, ctx)
    s = QaSession(
        code="S" + uuid4().hex,
        owner_id=pk,
        title="新对话",
        scope=body.scope,
        caliber=await _caliber(session, body.caliber, ctx.ver),
        last_at=clock.now(),
    )
    session.add(s)
    await session.flush()
    return await _detail_out(session, await _own_session(session, pk, s.code), viewer)


@router.patch(
    "/sessions/{sid}", dependencies=_WB, response_model=SessionDetailOut, summary="W4 重命名 / 改范围口径"
)
async def patch_session(
    sid: str, body: SessionPatchIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    pk, _, viewer = await svc.effective_viewer(session, user, ctx)
    await get_adapter(session).xact_lock(session, f"qa.session.turn.{sid}")
    s = await _own_session(session, pk, sid)
    if body.title is not None and body.title.strip():
        s.title = body.title.strip()  # 同 QaSessionPanel.saveRename：trim 后为空不改
    scope = body.scope if body.scope is not None else s.scope
    caliber = (
        await _caliber(session, body.caliber, ctx.ver) if "caliber" in body.model_fields_set else s.caliber
    )
    if scope != s.scope or caliber != s.caliber:
        s.scope, s.caliber = scope, caliber
        seq = (await session.scalar(select(func.max(QaTurn.seq)).where(QaTurn.session_id == s.id)) or 0) + 1
        now = clock.now()
        # 同 Workbench.vue tips：追加系统轮次，之前的答案保留各自依据
        session.add(
            QaTurn(
                code=f"{s.code}-T{seq:03d}",
                session_id=s.id,
                seq=seq,
                kind=TurnKind.system,
                snapshot={"text": f"从这里开始按 范围 = {scope}、口径 = {caliber or '不限'} 回答"},
                asked_at=now,
            )
        )
        s.last_at = now
    await session.flush()
    session.expire(s)
    return await _detail_out(session, await _own_session(session, pk, sid), viewer)


@router.delete("/sessions/{sid}", dependencies=_WB, status_code=204, summary="W5 删除会话")
async def delete_session(sid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    await get_adapter(session).xact_lock(session, f"qa.session.ask.{sid}")
    await get_adapter(session).xact_lock(session, f"qa.session.turn.{sid}")
    pk, _ = await svc.effective_user(session, user, ctx)
    conversation = await _own_session(session, pk, sid)
    from sqlalchemy import text
    from app.modules.qa.task_models import QaTask
    from app.modules.qa.repo import task_conversation_link

    if await session.scalar(text("SELECT to_regclass('public.qa_task') IS NOT NULL")):
        tasks = await session.scalars(select(QaTask).where(
            QaTask.owner_code == user.id,
            QaTask.context["conversationId"].as_string() == sid,
            task_conversation_link(conversation.id, QaTask.code),
        ).with_for_update())
        for task in tasks:
            task.context = {**(task.context or {}), "historyHidden": True}
    await session.delete(conversation)
    await session.flush()
    return Response(status_code=204)


@router.post(
    "/sessions/{sid}/turns",
    dependencies=_WB,
    status_code=202,
    response_model=AskOut,
    summary="W6 提问（同步跑最小 NL2SQL 链路；W7 流式见 turns:stream）",
)
async def ask(
    sid: str,
    body: AskIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    llm: Annotated[LLMClient, Depends(get_llm)],
    conn: Annotated[AsyncConnection, Depends(chain.get_qa_conn, scope="function")],
):
    pk, _ = await svc.effective_user(session, user, ctx)
    turn = await _ask_once(session, conn, llm, user, ctx, pk, sid, body)
    return AskOut(turn_id=turn.code, stream_url=_stream_url(turn.code), turn=svc.turn_out(turn))


def _stream_url(code: str) -> str:
    return f"/api/qa/v1/turns/{code}/stream"


_UNSET = object()


async def _ask_once(
    session,
    conn,
    llm,
    user,
    ctx,
    pk: int,
    sid: str,
    body: AskIn,
    on_status=None,
    *,
    reference_time=None,
    continuation_context=None,
    continuation_meta=None,
    initial_readiness=None,
    scope_override=_UNSET,
    caliber_override=_UNSET,
    settled_session=None,
    exploration_mode: Literal["plan", "auto"] = "plan",
    linked_task_request=None,
    single_action=False,
    independent_turn=False,
    clarified_request=None,
    filled_inputs=None,
    rule_status=None,
) -> QaTurn:
    """W6 / W7 共用：跑链路 → 落 qa_turn + qa_query_log + qa_turn_event（W7 续传 / 回放用）。"""
    s = settled_session if settled_session is not None else await svc.read_session(session, sid, settled=True)
    if s is None or s.owner_id != pk:
        raise NotFound("会话不存在", details={"id": sid})
    head_turn = s.turns[-1].code if s.turns else None
    if "expected_head" in body.model_fields_set and body.expected_head != head_turn:
        raise AppError("会话已有更新，请同步最新回答后再提问", code="QA_CONTEXT_CONFLICT", status_code=409)
    question = body.question.strip()
    from app.common.sql_guard import ensure_governed_tables
    from app.modules.qa import action_context, conversation_context, conversation_memory, federated_context, interface_intent, query_context
    from app.modules.qa.page_execution import public_columns, saved_plan
    from app.modules.versioning.repo import ReleaseRepo

    release = await ReleaseRepo(session).latest()
    effective_scope = s.scope if scope_override is _UNSET else scope_override
    effective_caliber = s.caliber if caliber_override is _UNSET else caliber_override
    context = query_context.session_context(user.ontology_id, pk, effective_scope, effective_caliber)
    await ensure_governed_tables(session)
    runtime = await query_context.runtime_fingerprint(session, user)
    memory_context = conversation_memory.prepare(s, release, user.ontology_id, pk, runtime=runtime)
    legacy_pending = query_context.pending_clarification(s, release, user.ontology_id, pk, runtime=runtime)
    effective_question = clarified_request or question
    previous_query = query_context.previous_query(s, release, user.ontology_id, pk, runtime=runtime)
    session.info["qa_previous_metric"] = query_context.previous_metric(
        s, release, user.ontology_id, pk, runtime=runtime)
    session.info.pop("qa_federated_catalog", None)
    previous_plan, pending = (None, None) if independent_turn or query_context.explicit_reset(question) else await federated_context.restore(session, user, s, release, pk)
    if pending is None and legacy_pending and legacy_pending.get("sourceKind") != "federated":
        pending = legacy_pending
    session.info.pop("qa_query_execution", None)
    session.info.pop("qa_native_sql_semantics", None)
    session.info["qa_previous_query_plan"] = previous_plan
    session.info.pop("qa_interface_query", None)
    session.info["qa_previous_interface_query"] = interface_intent.previous_query(
        s, release, user.ontology_id, pk, runtime=runtime)
    if previous_query:
        try:
            public_columns(previous_query["sql"], release, session)
        except AppError:
            previous_query = None
    previous_action = action_context.previous_action(s, release, user.ontology_id, pk, runtime=runtime)
    if independent_turn:
        previous_query = previous_action = pending = None
        session.info["qa_previous_metric"] = session.info["qa_previous_interface_query"] = None
    session.info.pop("qa_action_context", None)
    for key in ("qa_memory_update", "qa_memory_trace", "qa_memory_recall"):
        session.info.pop(key, None)
    # 决策评估记 AI 调用方：会话号 + 预计轮次号（[推断] 落库前按当前最大序号 +1 推算，并发提问时可能差一位）
    guess = (await session.scalar(select(func.max(QaTurn.seq)).where(QaTurn.session_id == s.id)) or 0) + 1
    caller = {"aiSessionId": s.code, "aiRoundId": f"{s.code}-T{guess:03d}", "agent": "qa"}
    try:
        lines = svc.caliber_lines(effective_caliber, await svc.variant_index(session, ctx.ver)) if effective_caliber else []
        from app.common.source_read import capture as capture_sources, snapshot as read_source_snapshot

        with capture_sources(session):
            kind, snapshot, rows, elapsed, sql = await chain.answer(
                session,
                conn,
                llm,
                user,
                effective_question,
                first_unscoped_turn=(head_turn is None or independent_turn) and not body.refs and not effective_scope and not effective_caliber,
                caliber_lines=lines,
                session_scope=effective_scope,
                on_status=on_status,
                caller=caller,
                previous_query=previous_query,
                previous_action=previous_action,
                conversation_history=[] if independent_turn else conversation_context.history(s, release, user.ontology_id, pk, runtime=runtime,
                    budget_chars=6000 if memory_context and (memory_context.get("notes") or memory_context.get("compaction")) else 12000),
                query_sources=[] if independent_turn else conversation_context.query_sources(s, release, user.ontology_id, pk, runtime=runtime),
                memory_context=memory_context,
                view_context=ctx,
                pending_clarification=pending,
                **({"filled_inputs": filled_inputs} if filled_inputs else {}),
                **({"rule_status": rule_status} if rule_status else {}),
                reference_time=reference_time,
                continuation_context=continuation_context,
                initial_readiness=initial_readiness,
                correction_context=svc.forward_correction_context(body),
                exploration_mode=exploration_mode,
                linked_task_request=linked_task_request,
                **({"single_action": True} if single_action else {}),
            )
            source_read = read_source_snapshot(session)
        if source_read is not None:
            snapshot["sourceRead"] = source_read
    except DBAPIError as e:  # 生成的 SQL 过了网关但执行出错（列不存在、超时等）：不落轮次，前端提示换个问法
        raise QaSqlFailed(details={"reason": type(e.orig).__name__ if e.orig else type(e).__name__}) from e
    await get_adapter(session).xact_lock(session, f"qa.session.turn.{sid}")
    latest = await ReleaseRepo(session).latest()
    if (release.id if release else None) != (latest.id if latest else None):
        raise AppError("本体发布版本已变化，请重新提问", code="VERSION_CONFLICT", status_code=409)
    if (isinstance(session.info.get("qa_metric_execution"), dict)
            and await query_context.runtime_fingerprint(session, user) != runtime):
        raise AppError("指标读取期间权限或来源合同已变化，请重新提问", code="QA_CONTEXT_CHANGED", status_code=409)
    interface_query = session.info.get("qa_interface_query")
    if isinstance(interface_query, dict):
        from app.modules.interfaces.service import get_interface
        if await query_context.runtime_fingerprint(session, user) != runtime:
            raise AppError("接口读取期间权限或来源合同已变化，请重新提问", code="QA_CONTEXT_CHANGED", status_code=409)
        interface = await get_interface(session, interface_query["interfaceId"])
        await session.refresh(interface)
        if interface.lock_version != interface_query["interfaceVersion"]:
            raise AppError("接口读取期间合同已变化，请重新提问", code="VERSION_CONFLICT", status_code=409)
    # 等锁期间会话可能被更新或删除，不能沿用调用 LLM 前的 lock_version。
    s = await session.scalar(
        select(QaSession)
        .where(QaSession.code == sid, QaSession.owner_id == pk)
        .execution_options(populate_existing=True)
    )
    if s is None:
        raise NotFound("会话不存在", details={"id": sid})
    if (
        scope_override is _UNSET
        and caliber_override is _UNSET
        and query_context.session_context(user.ontology_id, pk, s.scope, s.caliber) != context
    ):
        raise AppError("会话范围或口径已变化，请重新提问", code="VERSION_CONFLICT", status_code=409)
    newest = await session.scalar(select(QaTurn.code).where(QaTurn.session_id == s.id)
        .order_by(QaTurn.seq.desc()).limit(1))
    if newest != head_turn:
        raise AppError("会话在本次生成期间已有新回答，请基于最新回答重新提问", code="QA_CONTEXT_CONFLICT", status_code=409)
    action_trace = session.info.pop("qa_action_context", None)
    action_source = None
    if action_trace and action_trace.get("sourceTurnId"):
        source_id = action_trace["sourceTurnId"]
        await get_adapter(session).xact_lock(session, f"qa.turn.action.{source_id}")
        source = await session.scalar(select(QaTurn).where(
            QaTurn.code == source_id, QaTurn.session_id == s.id,
        ).execution_options(populate_existing=True))
        card = ((source.snapshot or {}).get("answer") or {}).get("action") if source else None
        if (not action_context.unexecuted(card)
                or action_context.card_hash(card) != action_trace.get("sourceCardHash")):
            raise AppError("原动作建议已变化或已暂存，请基于最新状态重新提问", code="QA_CONTEXT_CONFLICT", status_code=409)
        action_source = source
    seq = (await session.scalar(select(func.max(QaTurn.seq)).where(QaTurn.session_id == s.id)) or 0) + 1
    now = clock.now()
    context_trace = session.info.pop("qa_query_context", None)
    time_provenance = dict(session.info.pop("qa_time_provenance", None) or {})
    if not time_provenance.get("sourceTurnId"):
        time_provenance["sourceTurnId"] = f"{s.code}-T{seq:03d}"
    sem_plan = {"conversation": context, "runtime": runtime, "context": context_trace}
    native_semantics = session.info.pop("qa_native_sql_semantics", None)
    if kind in ("answer", "empty") and sql and isinstance(native_semantics, dict):
        sem_plan["nativeSqlSemantics"] = native_semantics
    metric_execution = session.info.pop("qa_metric_execution", None)
    session.info.pop("qa_previous_metric", None)
    if kind in ("answer", "empty") and isinstance(metric_execution, dict):
        sem_plan["metricExecution"] = metric_execution
    interface_query = session.info.pop("qa_interface_query", None)
    session.info.pop("qa_previous_interface_query", None)
    if isinstance(interface_query, dict):
        sem_plan["interfaceQuery"] = interface_query
    query_skills = session.info.pop("qa_query_skills", None)
    if isinstance(query_skills, list):
        sem_plan["querySkills"] = query_skills
    if isinstance(session.info.get("qa_federated_catalog"), dict):
        sem_plan["queryCatalogFingerprint"] = session.info["qa_federated_catalog"]["fingerprint"]
        if "objectScope" in session.info["qa_federated_catalog"]:
            sem_plan["queryCatalogScope"] = {key: session.info["qa_federated_catalog"][key]
                                            for key in ("objectScope", "metricScope")}
    query_execution = session.info.pop("qa_query_execution", None)
    session.info.pop("qa_previous_query_plan", None)
    if isinstance(query_execution, dict) and query_execution.get("kind") == "federated-query-v1":
        sem_plan["queryExecution"] = query_execution
    for info_key, plan_key in (("qa_memory_update", "memory"), ("qa_memory_trace", "memoryTrace"),
                               ("qa_memory_recall", "memoryRecall")):
        value = session.info.pop(info_key, None)
        if isinstance(value, dict):
            sem_plan[plan_key] = value
    reset_context = snapshot.pop("contextReset", None)
    if independent_turn and head_turn:
        reset_context = True
    if type(reset_context) is bool:
        sem_plan["contextReset"] = reset_context
    if action_trace:
        sem_plan["actionContext"] = action_trace
    answer = snapshot.get("answer") or {}
    if (action_source is not None and action_trace.get("decision") == "revised"
            and answer.get("card") == "action" and isinstance(answer.get("action"), dict)):
        original_answer = action_source.snapshot["answer"]
        action_source.snapshot = {**action_source.snapshot, "answer": {**original_answer,
            "action": {**original_answer["action"], "supersededBy": f"{s.code}-T{seq:03d}", "canStage": False}}}
        answer["action"]["revisesTurnId"] = action_source.code
    if answer.get("card") in ("table", "metric", "text", "definition"):
        answer.setdefault("basis", {}).update(scope=effective_scope, sessionCaliber=effective_caliber)
    if isinstance(continuation_meta, dict) and isinstance(answer, dict):
        answer["continuation"] = continuation_meta
        sem_plan["continuation"] = continuation_meta
    if (answer.get("card") == "clarify" and (answer.get("clarify") or {}).get("context") not in ("action", "none")
            and len(effective_question) <= 1000):
        source = (context_trace or {}).get("source") or {}
        sem_plan["pending"] = {"kind": "query-clarification-v1", "question": effective_question,
            "scope": (answer.get("clarify") or {}).get("context") or "query",
            "options": [option["label"] for option in (answer.get("clarify") or {}).get("options", [])],
            "sourceTurnId": source.get("turnId")}
        if (context_trace or {}).get("sourceKind") == "federated":
            sem_plan["pending"]["sourceKind"] = "federated"
        if (context_trace or {}).get("sourceKind") == "interface":
            sem_plan["pending"]["sourceKind"] = "interface"
    if sql:
        sem_plan.update({"execution": saved_plan(sql, release, s.scope),
            "constraints": query_context.saved_constraints(sql,
                time_columns=chain.qa_source(user.ontology_id, session).time_cols,
                time_provenance=time_provenance)})
    turn = QaTurn(
        code=f"{s.code}-T{seq:03d}",  # [推断] 轮次编号 = 会话号-T序号
        session_id=s.id,
        seq=seq,
        kind=TurnKind(kind),
        question=question,
        refs=body.refs,
        snapshot=snapshot,
        sql_text=sql,
        sem_plan=sem_plan,
        release_id=release.id if release else None,
        answered_ver=release.ver if release else None,
        asked_at=now,
        elapsed_ms=elapsed,
    )
    session.add(turn)
    if (not s.title or s.title == "新对话") and question:
        s.title = svc.derive_session_title(question)
    s.last_at = now
    await session.flush()
    session.add(
        QaQueryLog(
            turn_id=turn.id,
            user_id=pk,
            question=question,
            norm_question=question.lower(),
            asked_at=now,
            elapsed_ms=elapsed,
            row_count=rows,
            kind=kind,
        )
    )
    await session.flush()
    await stream.write_events(session, turn, stream.turn_events(turn, svc.turn_out(turn)))
    return turn


@router.post(
    "/sessions/{sid}/turns:stream",
    dependencies=_WB,
    summary="W7 提问（实时阶段与已持久化回答；仅接口不支持时回退同步提问）",
    response_class=StreamingResponse,
)
async def ask_stream(
    sid: str,
    body: AskIn,
    request: Request,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    llm: Annotated[LLMClient, Depends(get_llm)],
    session: Annotated[AsyncSession, Depends(db_session, scope="request")],
    opener: Annotated[Callable, Depends(chain.qa_conn_opener)],
):
    """会话依赖用 request 作用域；缓存回答事件并提交轮次后才发送终态，连接在流里自己开。

    事件：`status`（实时，无 id）→ 已提交的回答事件（带 id）→ `done`；
    出错先回滚再推 `error` + `done(failed)`；断连时取消并等待工作任务，避免使用已关闭的会话。
    """
    await set_ontology_scope(session, user.ontology_id)
    from app.modules.governance.query_guard import bind_request_context, request_session
    bind_request_context(session, user, request)
    pk, _ = await svc.effective_user(session, user, ctx)
    s = await r.SessionRepo(session).detail(sid)
    if s is None or s.owner_id != pk:
        raise NotFound("会话不存在", details={"id": sid})

    async def gen():
        queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()

        async def work() -> QaTurn:
            work_context = {"session": session, "active": True}
            token = request_session.set(work_context)
            try:
                async with opener(user.ontology_id) as conn:
                    return await _ask_once(
                        session,
                        conn,
                        llm,
                        user,
                        ctx,
                        pk,
                        sid,
                        body,
                        on_status=lambda a, b: queue.put_nowait((a, b)),
                    )
            finally:
                work_context["active"] = False
                request_session.reset(token)
                queue.put_nowait(None)

        task = asyncio.create_task(work())
        committed = False
        try:
            while (item := await queue.get()) is not None:
                yield stream.sse("status", {"stage": item[0], "text": item[1]})
            try:
                turn = await task
                events = await stream.stored_events(session, turn)
                await session.commit()
                committed = True
            except AppError as e:
                await session.rollback()
                yield stream.sse(
                    "error", {"code": e.code, "message": e.message, "retryable": e.status_code >= 500}
                )
                yield stream.sse("done", {"turnId": None, "kind": "failed", "elapsedMs": None})
                return
            except Exception:  # 流已经开始，不能再改 HTTP 状态码
                await session.rollback()
                _log.exception("qa stream failed: %s", sid)
                yield stream.sse(
                    "error", {"code": "INTERNAL_ERROR", "message": "回答失败，请重试", "retryable": True}
                )
                yield stream.sse("done", {"turnId": None, "kind": "failed", "elapsedMs": None})
                return
            for eid, name, payload in events:
                yield stream.sse(name, payload, eid)
        finally:
            # Starlette may cancel the whole response scope on disconnect; finish cleanup first.
            with CancelScope(shield=True):
                if not task.done():
                    task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
                if not committed and session.in_transaction():
                    await session.rollback()

    return StreamingResponse(gen(), media_type=stream.MEDIA_TYPE, headers=stream.HEADERS)


@router.get(
    "/turns/{tid}/stream",
    dependencies=_WB,
    summary="W7 回答事件回放 / 断线续传（Last-Event-ID）",
    response_class=StreamingResponse,
)
async def turn_stream(
    tid: str,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
):
    pk, _, viewer = await svc.effective_viewer(session, user, ctx)
    turn = await session.scalar(select(QaTurn).where(QaTurn.code == tid))
    owner = await session.get(QaSession, turn.session_id) if turn is not None else None
    if turn is None or owner is None or owner.owner_id != pk:
        raise NotFound("轮次不存在", details={"id": tid})
    await retained.authorize_history(session, viewer, turn)
    after = stream.last_event_id(last_event_id)
    projected = await retained.project_turn(session, viewer, turn)
    if projected != svc.turn_out(turn):
        from types import SimpleNamespace

        safe_turn = SimpleNamespace(code=turn.code, kind=TurnKind(projected["kind"]),
            snapshot=projected, answered_ver=turn.answered_ver, elapsed_ms=turn.elapsed_ms)
        events = [(i, name, payload) for i, (name, payload) in enumerate(stream.turn_events(safe_turn, projected), start=1)
                  if i > after]
    else:
        events = await stream.stored_events(session, turn, after)
    if not events and after == 0:  # 旧轮次没有事件：按快照现拆，不落库（GET 不写）
        events = [(i, n, p) for i, (n, p) in enumerate(stream.turn_events(turn, projected), start=1)]
    chunks = [stream.sse(name, payload, eid) for eid, name, payload in events]

    async def gen():
        for c in chunks:
            yield c

    return StreamingResponse(gen(), media_type=stream.MEDIA_TYPE, headers=stream.HEADERS)


@router.get(
    "/turns/{tid}/trace",
    dependencies=_WB,
    summary="获取单轮结构化推理轨迹（AgentTrace v1）",
)
async def turn_trace(
    tid: str,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
):
    from app.modules.qa.models import QaTurnEvent

    pk, _, viewer = await svc.effective_viewer(session, user, ctx)
    turn = await _own_turn(session, pk, tid)
    await retained.authorize_history(session, viewer, turn)
    projected = await retained.project_turn(session, viewer, turn)
    ans = projected.get("answer") if isinstance(projected.get("answer"), dict) else {}
    has_direct_trace = (
        isinstance(ans.get("agentTrace"), dict)
        and bool(ans["agentTrace"].get("steps") or ans["agentTrace"].get("summary"))
    )
    has_exec_steps = (
        isinstance(ans.get("queryExecution"), dict)
        and bool(ans["queryExecution"].get("steps"))
    ) or (
        isinstance((turn.sem_plan or {}).get("queryExecution"), dict)
        and bool(turn.sem_plan["queryExecution"].get("steps"))
    )
    events = None
    if not has_direct_trace and not has_exec_steps:
        events = list(
            await session.scalars(
                select(QaTurnEvent).where(QaTurnEvent.turn_id == turn.id).order_by(QaTurnEvent.seq)
            )
        )
    trace_payload = svc.turn_trace(turn, projected, events)
    return {
        "turnId": turn.code,
        "agentTrace": trace_payload,
        **trace_payload,
    }


class ActionNotStageable(AppError):
    status_code, code, message = 409, "ACTION_POLICY_SUGGEST_ONLY", "该动作只给建议，不能从问数发起"


def _stage_params(value: Any) -> str | None:
    """动作卡参数 / 前端补的参数 → 动作中心要的 JSON 对象字符串（空 → None）。

    接受 dict、JSON 对象串，或卡片上的摘要串「k=v，k2=v2」（值能按 JSON 解析的按 JSON，如数字）。
    """
    if value is None or value == "" or value == {}:
        return None
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    text_value = str(value).strip()
    try:
        parsed = json.loads(text_value)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        return json.dumps(parsed, ensure_ascii=False) if parsed else None
    out: dict[str, Any] = {}
    for part in re.split(r"[，,；;\n]+", text_value):
        k, sep, v = part.partition("=")
        if not sep or not k.strip():
            raise AppError(
                "参数格式应为 JSON 对象或「参数=值」",
                code="VALIDATION_FAILED",
                status_code=422,
                details={"fields": [{"field": "params", "message": "参数格式应为 JSON 对象或「参数=值」"}]},
            )
        v = v.strip()
        try:
            out[k.strip()] = json.loads(v)
        except ValueError:
            out[k.strip()] = v
    return json.dumps(out, ensure_ascii=False) if out else None


def _action_svc(
    session: SessionDep, user: CurrentUserDep, catalog: ActionCatalogDep, ports: PortsDep
) -> ActionService:
    return ActionService(session, user, catalog, ports)


async def _stage_alert(actions: ActionService, code: str):
    """复用暂存记录也必须重新核验当前告警的操作权限与状态。"""
    from app.common.auth import check_func
    from app.modules.dynamic.errors import NotAssignee
    from app.modules.dynamic.models import AlertStatus

    check_func(actions.user, "alerts", "manage")
    if actions.user.ontology_role not in ("owner", "editor"):
        raise AppError("没有告警操作权限", code="FORBIDDEN", status_code=403)
    alerts = AlertService(actions.session, actions.user, actions.catalog, actions.ports)
    # 此处只校验/读旧run，不先持告警锁，避免反转confirm的run→告警锁序。
    alert = await alerts.get(code)
    if alert.status != AlertStatus.processing:
        raise AppError("只有处理中的告警可以发起动作", code="STATE_INVALID", status_code=409)
    if not alerts._mine(alert):
        raise NotAssignee()
    return alert


@router.post(
    "/turns/{tid}/action:stage",
    dependencies=[*_WB, Depends(require_func("action-center", "manage"))],
    status_code=201,
    summary="W7a 建议动作 → 动作中心待确认（不自动执行）",
)
async def stage_turn_action(
    tid: str,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    actions: Annotated[ActionService, Depends(_action_svc)],
    response: Response,
    body: TurnActionStageIn | None = None,
):
    """把这一轮的动作卡暂存成动作中心的待确认记录（来源 问数，确认人 = 当前用户）。

    - 只认服务端保存的动作卡（类型 / 默认对象 / 参数），前端只能补目标对象和参数；
    - 按动作已发布执行策略：suggest / 不允许 AI 发起 → 409 / 403（动作中心 gate 同款）；
    - **不调 apply_policy**：即使策略是 auto 也停在“待确认”，由用户 `/action-runs/{code}:confirm`；
    - 同会话同动作、目标、参数和告警上下文已有待确认记录 → 200 返回那条，不重复暂存。
    """
    from app.modules.dynamic.models import ActionRun, ActionStatus
    from app.modules.dynamic.schemas import SourceIn, StageIn
    from app.modules.qa import intent as act

    if ctx.preview_as:  # 预览别人时不能替人发起动作
        raise AppError("预览模式下不能发起动作", code="FORBIDDEN", status_code=403)
    pk, _ = await svc.effective_user(session, user, ctx)
    from app.modules.qa import workbench_actions
    initial = await _own_turn(session, pk, tid)
    s = await session.get(QaSession, initial.session_id)
    if s is None:
        raise NotFound("原会话已不存在")
    wb_origin, conversation_read_only = await workbench_actions.session_state(session, s.code)
    await get_adapter(session).xact_lock(session, f"qa.turn.action.{tid}")
    session.expire(initial)
    t = await _own_turn(session, pk, tid)
    await retained.authorize_turn(session, user, t)
    a = _answer(t)
    card = a.get("action") if a.get("card") == "action" else None
    if t.kind != TurnKind.answer or not isinstance(card, dict) or not isinstance(card.get("stage"), dict):
        raise TurnNotApplicable(details={"id": tid, "reason": "这一轮没有建议动作"})
    if "supersededBy" in card:
        raise AppError("该动作建议已由新建议替代，请确认最新建议", code="QA_ACTION_SUPERSEDED", status_code=409,
            details={"turnId": card["supersededBy"]})
    if (card.get("intentTrace") or {}).get("decisionStatus") == "clarification_required":
        raise TurnNotApplicable(details={"id": tid, "reason": "动作目标或参数存在冲突，请澄清后重新生成建议"})
    st = card["stage"]
    policy = await act.action_policy(session, st["typeId"])
    if policy["mode"] == "suggest":
        raise ActionNotStageable(details={"id": tid, "mode": "suggest"})
    s = await session.get(QaSession, t.session_id)
    alert_id = (card.get("decision") or {}).get("alertId")
    alert = await _stage_alert(actions, alert_id) if alert_id else None
    alert_pk = alert.id if alert is not None else None
    if run_id := card.get("runId"):
        prior = await session.scalar(select(ActionRun).where(
            ActionRun.code == run_id, ActionRun.qa_session == s.code,
            ActionRun.action_type_code == st["typeId"], ActionRun.alert_id == alert_pk,
        ))
        if prior is None or (alert is not None and (prior.obj_kind != alert.obj_kind or prior.obj_id != alert.obj_id)):
            raise AppError("原动作记录不可用，请重新发起请求", code="ACTION_NOT_FOUND", status_code=409)
        response.status_code = 200
        return await actions.detail(prior)

    if conversation_read_only:
        raise AppError(workbench_actions.REASON, code="QA_WORKBENCH_READ_ONLY", status_code=403)

    if card.get("stageVersion") != 1:
        raise AppError(
            "历史动作卡未关联执行记录，请重新提问以安全发起",
            code="LEGACY_ACTION_CARD",
            status_code=409,
        )

    def remember(run, *, created=False):
        if wb_origin and run.qa_session == s.code:
            prior_origin = (run.review_snapshot or {}).get(workbench_actions.MARKER)
            if prior_origin is not None and prior_origin != wb_origin:
                raise AppError(
                    "原会话来源已变化，不能重绑定动作",
                    code="QA_WORKBENCH_SOURCE_UNAVAILABLE", status_code=409,
                )
            if created or prior_origin is not None:
                run.review_snapshot = {**(run.review_snapshot or {}), workbench_actions.MARKER: wb_origin}
        t.snapshot = {**t.snapshot, "answer": {**a, "action": {**card, "runId": run.code}}}

    b = body or TurnActionStageIn()
    obj_id = (b.obj_id or st.get("objId") or "").strip()
    if not obj_id:
        raise AppError(
            "请指定目标对象",
            code="VALIDATION_FAILED",
            status_code=422,
            details={"fields": [{"field": "objId", "message": "请指定目标对象"}]},
        )
    obj_label = b.obj_label or (st.get("objLabel") if obj_id == st.get("objId") else None) or obj_id
    # 动作中心按 JSON 对象校验参数（参数摘要「k=v」不能当实际值），这里统一转成 JSON 字符串
    params = _stage_params(b.params) if b.params is not None else _stage_params(card.get("params"))
    if alert is not None and (alert.obj_kind != st.get("objKind") or alert.obj_id != obj_id):
        raise AppError("目标对象与告警上下文不一致", code="VALIDATION_FAILED", status_code=422)
    old = await session.scalar(
        select(ActionRun)
        .where(
            ActionRun.qa_session == s.code,
            ActionRun.action_type_code == st["typeId"],
            ActionRun.obj_kind == st.get("objKind"),
            ActionRun.obj_id == obj_id,
            ActionRun.params_text == params,
            ActionRun.alert_id == alert_pk,
            ActionRun.status == ActionStatus.staged,
        )
        .order_by(ActionRun.id.desc())
        .limit(1)
    )
    if old is not None:
        response.status_code = 200
        remember(old)
        return await actions.detail(old)
    try:
        run, _created = await actions.stage(
            StageIn(
                type_id=st["typeId"],
                source=SourceIn(
                    type="问数",
                    session=s.code,
                    session_title=s.title[:60],
                    confirmer=user.id,
                    # 决策评估卡（由告警评估）：带上告警，动作中心按告警上下文校验 / 关联告警（同告警去重）
                    alert_id=alert_id,
                ),
                obj_kind=st.get("objKind"),
                obj_id=obj_id,
                obj_label=obj_label[:200],
                params=params,
            )
        )
    except IdempotencyConflict as conflict:
        # 同一告警已有动作记录（如规则自动暂存的那条）：同一动作 → 返回那条让人去确认；否则说明清楚
        run = await session.scalar(
            select(ActionRun).where(ActionRun.code == (conflict.details or {}).get("id"))
        )
        _created = False
    # stage 也可能直接返回幂等复用记录；两条返回路径都核对卡片内容再绑定。
    if not (
        run is not None
        and run.action_type_code == st["typeId"]
        and run.obj_kind == st.get("objKind")
        and run.obj_id == obj_id
        and run.params_text == params
        and run.alert_id == alert_pk
    ):
        raise AppError(
            f"建议动作与原记录 {run.code if run else ''} 不一致，请到动作中心处理",
            code="IDEMPOTENCY_CONFLICT",
            status_code=409,
            details={"alertId": alert_id, "id": run.code if run else None},
        ) from None
    if not _created:
        response.status_code = 200
        remember(run)
        return await actions.detail(run)
    await audit(
        session,
        user,
        action="qa.action.stage",
        target=run.code,
        detail={"turn": tid, "type": st["typeId"], "objId": obj_id, "policy": policy["mode"]},
    )
    remember(run, created=True)
    return await actions.detail(run)


@router.get("/favorites", dependencies=_WB, response_model=Page[FavoriteOut], summary="W13 常用问题")
async def list_favorites(
    session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep, p: P10, q: str | None = None
):
    pk, _ = await svc.effective_user(session, user, ctx)
    repo = r.FavoriteRepo(session)
    rows, total = await repo.list_page(repo.list_query(pk, _kw(q)), p)
    return Page.of([svc.favorite_out(f) for f in rows], total, p)


@router.delete("/favorites/{fid}", dependencies=_WB, status_code=204, summary="W15 移出常用问题")
async def delete_favorite(fid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    pk, _ = await svc.effective_user(session, user, ctx)
    f = await r.FavoriteRepo(session).get_by_code(fid)
    if f is None or f.owner_id != pk:
        raise NotFound("常用问题不存在", details={"id": fid})
    await session.delete(f)
    await session.flush()
    return Response(status_code=204)


async def _own_turn(session, pk: int, tid: str) -> QaTurn:
    """轮次必须在有效用户自己的会话里；否则 404（不暴露存在性）[推断]。"""
    t = await session.scalar(
        select(QaTurn)
        .join(QaSession, QaTurn.session_id == QaSession.id)
        .where(QaTurn.code == tid, QaSession.owner_id == pk)
    )
    if t is None:
        raise NotFound("轮次不存在", details={"id": tid})
    return t


class TurnNotApplicable(AppError):
    status_code, code, message = 422, "VALIDATION_FAILED", "这一轮不支持该操作"


class TurnNoResult(AppError):
    status_code, code, message = 422, "TURN_NO_RESULT", "这一轮没有已保存的结果表"


def _answer(t: QaTurn) -> dict:
    a = (t.snapshot or {}).get("answer")
    return a if isinstance(a, dict) else {}


async def _rule_card(session, user, ctx, tid):
    if ctx.preview_as or ctx.ver:
        raise AppError("只读模式下不能运行规则", code="FORBIDDEN", status_code=403)
    for page in ("rules", "alerts"):
        from app.common.auth import check_func
        check_func(user, page, "manage")
    pk, _ = await svc.effective_user(session, user, ctx)
    turn = await _own_turn(session, pk, tid)
    await retained.authorize_turn(session, user, turn)
    answer = _answer(turn)
    card = answer.get("rule") if answer.get("card") == "rule" else None
    if not isinstance(card, dict) or card.get("cardVersion") != 1:
        raise TurnNotApplicable(details={"id": tid, "reason": "历史卡不可运行，请重新提问"})
    return turn, answer, card


@router.get("/turns/{tid}/rule-events", dependencies=_WB)
async def rule_events(tid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep, before: int | None = None, q: str = ""):
    from app.modules.dynamic.rules_models import Rule
    from app.modules.event.delivery import authorize_object
    from app.modules.event.models import Event, EventOutcome, EventType
    turn, answer, card = await _rule_card(session, user, ctx, tid)
    rule = await session.scalar(select(Rule).where(Rule.code == card["id"]))
    if not rule or rule.version != card["version"]:
        raise AppError("规则版本已变化，请重新提问", code="VERSION_CONFLICT", status_code=409)
    trigger = rule.trigger or {}
    from app.common.auth import check_func
    check_func(user, "event-types", "manage")
    event_type = await session.scalar(select(EventType).where(EventType.code == trigger.get("eventId")))
    if not event_type:
        return {"items": []}
    from app.modules.versioning.repo import ReleaseRepo
    release = await ReleaseRepo(session).latest()
    if release is None:
        return {"items": []}
    if len(q) > 100 or (before is not None and before < 1):
        raise AppError("事件筛选条件无效", code="VALIDATION_FAILED", status_code=422)
    query = select(Event).where(
        Event.release_id == release.id, Event.event_type_id == event_type.id, Event.is_seed.is_(False), Event.is_test.is_(False),
        Event.ingested_at.is_not(None), Event.release_id.is_not(None), Event.outcome != EventOutcome.deduped,
    )
    if before is not None:
        query = query.where(Event.id < before)
    if q.strip():
        from sqlalchemy import or_
        term = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(or_(Event.code.ilike(f"%{term}%", escape="\\"), Event.object_id.ilike(f"%{term}%", escape="\\"), Event.obj_label.ilike(f"%{term}%", escape="\\")))
    from app.modules.governance.dynamic_guard import event_fields, event_payload, read_scope
    await event_fields(session, user, event_type.code, event_type.payload)
    query = await read_scope(session, user, query, Event)
    events = list(await session.scalars(query.order_by(Event.id.desc()).limit(101)))
    items = []
    for event in events[:100]:
        if not isinstance(event.payload, dict) or not isinstance(event.definition_snapshot, dict):
            continue
        try:
            await authorize_object(session, user, event)
            await event_payload(session, user, event)
        except AppError:
            continue
        items.append({"id": event.code, "label": event.obj_label or event.object_id,
            "at": svc.fmt_min(event.occurred_at)})
    return {"items": items, "nextBefore": events[99].id if len(events) > 100 else None}


@router.post("/turns/{tid}/rule:run", dependencies=_WB)
async def run_turn_rule(tid: str, body: TurnRuleRunIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.dynamic.event_rule_runtime import dispatch
    from app.modules.dynamic.rules_models import Rule
    from app.modules.qa import workbench_actions
    pk, _ = await svc.effective_user(session, user, ctx)
    initial = await _own_turn(session, pk, tid)
    conversation = await session.get(QaSession, initial.session_id)
    if conversation is None:
        raise NotFound("原会话已不存在")
    _, conversation_read_only = await workbench_actions.session_state(session, conversation.code)
    await get_adapter(session).xact_lock(session, f"qa.turn.rule.{tid}")
    session.expire(initial)
    turn, answer, card = await _rule_card(session, user, ctx, tid)
    if conversation_read_only and not card.get("result"):
        raise AppError(workbench_actions.REASON, code="QA_WORKBENCH_READ_ONLY", status_code=403)
    rule = await session.scalar(select(Rule).where(Rule.code == card["id"]))
    if not rule or rule.version != card["version"]:
        raise AppError("规则版本已变化，请重新提问", code="VERSION_CONFLICT", status_code=409)
    if card.get("result"):
        from app.modules.governance.dynamic_guard import REASON, context
        policy_context = await context(session, user)
        if policy_context is not None and (
            policy_context["allowed"]["rule"].get(card["id"]) != str(card["version"])
            or policy_context["watermark"] is None or turn.created_at <= policy_context["watermark"]
        ):
            raise AppError(REASON, code="GOVERNANCE_DYNAMIC_DENIED", status_code=403)
        if card.get("eventId") != body.event_id:
            raise AppError("此轮规则已运行，请重新提问以选择其他事件", code="IDEMPOTENCY_CONFLICT", status_code=409)
        return card["result"]
    if conversation_read_only:
        raise AppError(workbench_actions.REASON, code="QA_WORKBENCH_READ_ONLY", status_code=403)
    if (rule.trigger or {}).get("kind") == "事件":
        from app.common.auth import check_func
        check_func(user, "event-types", "manage")
        if not body.event_id:
            raise AppError("请选择真实事件", code="VALIDATION_FAILED", status_code=422)
        result = await dispatch(session, user, rule_code=card["id"], event_id=body.event_id)
    elif (rule.trigger or {}).get("kind") == "定时":
        from types import SimpleNamespace
        from app.core import clock
        from app.modules.dynamic.rule_runtime import run_rule
        from app.modules.dynamic.scheduler import create_alerts, fingerprint
        from app.modules.dynamic.rules_models import RuleScheduleRun, RuleStatus
        from app.modules.versioning.repo import ReleaseRepo

        if body.event_id or (rule.trigger or {}).get("enabled") is not True or rule.status == RuleStatus.disabled:
            raise AppError("定时规则未启用或参数无效", code="VALIDATION_FAILED", status_code=422)
        if rule.trigger.get("runAsUserId") != user.id:
            raise AppError("只能由规则配置的运行身份手动运行", code="NO_PERMISSION", status_code=403)
        await get_adapter(session).xact_lock(session, "ontology.publish")
        rule = await session.scalar(select(Rule).where(Rule.id == rule.id).with_for_update())
        release = await ReleaseRepo(session).latest()
        definition = ((release.snapshot or {}).get("rules") or {}).get(rule.code) if release else None
        if not definition or rule.status == RuleStatus.disabled or (rule.trigger or {}).get("enabled") is not True or rule.trigger.get("runAsUserId") != user.id or rule.version != card["version"] or definition.get("version") != rule.version or definition.get("trigger") != rule.trigger:
            raise AppError("规则已变化，请重新提问", code="VERSION_CONFLICT", status_code=409)
        at = clock.now()
        run = RuleScheduleRun(rule_id=rule.id, rule_version=rule.version, release_id=release.id, scheduled_at=at, started_at=at, state="running", definition=definition, permission_fingerprint=fingerprint(user), created_by=user.id)
        session.add(run)
        await session.flush()
        body_run = SimpleNamespace(mode="snapshot", range="30d", anchor=None, page=1, size=10000)
        evaluated = await run_rule(session, user, definition, definition, body_run, internal=True)
        counts = await create_alerts(session, user, rule, run, evaluated.pop("_matches"))
        run.state = "partial" if evaluated["unknown"] else "done"
        run.finished_at = clock.now()
        result = {"status": run.state, "runId": run.id, **counts, **{key: evaluated[key] for key in ("ranAt", "candidates", "evaluated", "unknown", "would")}}
        run.result = result
    else:
        raise AppError("规则触发方式不支持运行", code="VALIDATION_FAILED", status_code=422)
    turn.snapshot = {**turn.snapshot, "answer": {**answer, "rule": {**card, "eventId": body.event_id, "result": result}}}
    await session.flush()
    return result


@router.post("/turns/{tid}:recalc", dependencies=_WB, summary="W9 切换口径")
async def recalc_turn(
    tid: str, body: RecalcIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    # [推断] 第一期只有示例主回答卡（card=main）有澄清条：同一份语义计划只换指标，
    # 数值按前端 QaAnswer 同一公式（含税 = 不含税 × (1+税率)）由前端换算；
    # 后台记成这一轮的变体并返回该轮 Answer
    pk, _, viewer = await svc.effective_viewer(session, user, ctx)
    t = await _own_turn(session, pk, tid)
    await retained.authorize_turn(session, viewer, t)
    if t.kind != TurnKind.answer or _answer(t).get("card") != "main":
        raise TurnNotApplicable(details={"id": tid, "reason": "只有带澄清条的回答能切换口径"})
    t.caliber_variant = body.caliber
    await session.flush()
    return svc.turn_out(t)["answer"]


def _parse_synonym_feedback(reason_text: str, question: str) -> tuple[str, str | None]:
    """Extract synonym word (and optional target name) from user feedback text for QaFeedback.fix_text / fix_target."""
    cleaned = (reason_text or "").strip()
    if not cleaned:
        return question[:64], None
    parts = [p.strip() for p in re.split(r"\s*(?:->|=>|→|=|＝|指|对应)\s*", cleaned, maxsplit=1) if p.strip()]
    if len(parts) == 2:
        return parts[0][:64], parts[1][:64]
    return cleaned[:64], None


@router.put("/turns/{tid}/vote", dependencies=_WB, response_model=VoteOut, summary="W12 赞踩")
async def vote_turn(tid: str, body: VoteIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    pk, u = await svc.effective_user(session, user, ctx)
    await get_adapter(session).xact_lock(session, f"qa.turn.vote.{tid}")
    t = await _own_turn(session, pk, tid)
    if t.kind != TurnKind.answer:
        raise TurnNotApplicable(details={"id": tid, "reason": "只有回答能赞踩"})
    await retained.authorize_turn(session, user, t)
    old, new = t.vote or "", body.vote
    if old == "down" and new != "down":
        # [推断] 取消踩：撤掉这一轮还没被处理（待处理）的那条反馈；已处理的保留
        for f in (
            await session.scalars(
                select(QaFeedback).where(QaFeedback.turn_id == t.id, QaFeedback.status == FbStatus.open)
            )
        ).all():
            await session.delete(f)
    reason_text = (body.reason or "").strip()[:300]
    fix_map = {"synonym": FixKind.synonym, "cert": FixKind.cert}
    chosen_fix = fix_map.get(body.fix_kind or "", FixKind.cert)
    question = t.question or ""
    syn_word, syn_target = (
        _parse_synonym_feedback(reason_text, question)
        if chosen_fix == FixKind.synonym
        else (question[:64], None)
    )
    if new == "down" and old == "down" and (reason_text or body.fix_kind):
        existing_fb = await session.scalar(
            select(QaFeedback).where(QaFeedback.turn_id == t.id, QaFeedback.status == FbStatus.open).order_by(QaFeedback.id.desc())
        )
        if existing_fb is not None:
            if reason_text:
                existing_fb.reason = reason_text
            if body.fix_kind:
                existing_fb.fix_kind = chosen_fix
            if existing_fb.fix_kind == FixKind.synonym:
                fb_word, fb_target = _parse_synonym_feedback(existing_fb.reason, question)
                existing_fb.fix_text = fb_word
                existing_fb.fix_target = fb_target
            else:
                existing_fb.fix_text = question[:64]
                existing_fb.fix_target = None
    if new == "down" and old != "down":
        await get_adapter(session).xact_lock(session, "qa.feedback.code")
        codes = (await session.scalars(select(QaFeedback.code))).all()
        nums = [int(c[3:]) for c in codes if c.startswith("FB-") and c[3:].isdigit()]
        a = _answer(t)
        session.add(
            QaFeedback(
                code=f"FB-{(max(nums) if nums else 0) + 1}",  # [推断] 接着种子 FB-248 往后编
                turn_id=t.id,
                fed_back_at=clock.now(),
                user_id=pk,
                user_name=u.name,
                question=question,
                # [推断] 回答摘要：链路回答取 text，示例卡取指标名
                answer=a.get("text")
                or a.get("metric")
                or f"{a.get('period', '')} {a.get('region', '')}".strip(),
                reason=reason_text,
                fix_kind=chosen_fix,
                fix_text=syn_word,
                fix_target=syn_target,
                status=FbStatus.open,
            )
        )
    t.vote = new
    await session.flush()
    return VoteOut(id=t.code, vote=t.vote)


@router.get("/turns/{tid}/query-execution", dependencies=_WB, summary="查看本人的多来源查询条件与执行过程")
async def query_execution(tid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.qa.federated_context import catalog_for_history, explain_plan
    from app.modules.versioning.repo import ReleaseRepo

    pk, _, viewer = await svc.effective_viewer(session, user, ctx)
    turn = await _own_turn(session, pk, tid)
    await retained.authorize_turn(session, viewer, turn)
    proof = (turn.sem_plan or {}).get("queryExecution")
    if not isinstance(proof, dict) or proof.get("kind") != "federated-query-v1":
        raise TurnNotApplicable("这一轮没有多来源查询过程")
    catalog = await catalog_for_history(session, viewer, proof.get("catalogScope"))
    release = await ReleaseRepo(session).latest()
    if (release is None or turn.release_id != release.id
            or proof.get("catalogFingerprint") != catalog["fingerprint"]):
        raise AppError("来源、定义或权限已变化，请重新查询后查看当前执行过程", code="QA_CONTEXT_CHANGED", status_code=409)
    return {"turnId": tid, **explain_plan(proof, catalog), "skills": (turn.sem_plan or {}).get("querySkills", [])}


@router.get("/turns/{tid}/result", dependencies=_WB, response_model=TurnResultOut, summary="W10 结果表翻页")
async def turn_result(tid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep, p: P10):
    pk, _, viewer = await svc.effective_viewer(session, user, ctx)
    t = await _own_turn(session, pk, tid)
    await retained.authorize_history(session, viewer, t)
    res = svc.turn_result(t)
    if res is None:
        raise TurnNoResult(details={"id": tid})
    cols, rows, summary = res
    c = p.clamp(len(rows))
    return TurnResultOut.of(rows[c.offset : c.offset + c.size], len(rows), p, columns=cols, summary=summary)


_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/turns/{tid}/export", dependencies=_WB, summary="W11 导出结果")
async def export_turn(
    tid: str,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    format: Literal["xlsx", "csv"] = "xlsx",
):
    if ctx.preview_as:
        raise ExportForbidden(details={"reason": "预览中不能导出"})  # [推断] 第 12 节 #2
    pk, _, viewer = await svc.effective_viewer(session, user, ctx)
    t = await _own_turn(session, pk, tid)
    await retained.authorize_turn(session, viewer, t, operation="export")
    res = svc.turn_result(t)
    if res is None:
        raise TurnNoResult(details={"id": tid})
    cols, rows, _ = res
    base = (_answer(t).get("exportFile") or f"{t.code}.xlsx").rsplit(".", 1)[0]
    if format == "csv":
        data, mime = svc.export_csv(cols, rows), "text/csv; charset=utf-8"
    else:
        data, mime = svc.export_xlsx(cols, rows), _XLSX
    name = f"{base}.{format}"
    detail = {"format": format, "rows": len(rows)}
    await audit(session, user, action="qa.turn.export", target=t.code, detail=detail)
    return Response(
        content=data,
        media_type=mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )


@router.post(
    "/permission-requests",
    dependencies=_WB,
    status_code=201,
    response_model=PermRequestOut,
    summary="W16 申请数据权限",
)
async def create_permission_request(
    body: PermRequestIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    # 历史/预览由全局只读守卫拒绝；来源只接受申请人自己会话内的轮次。
    pk, _ = await svc.effective_user(session, user, ctx)
    turn_pk = None
    if body.source_turn_id:
        t = await session.scalar(
            select(QaTurn)
            .join(QaSession, QaTurn.session_id == QaSession.id)
            .where(QaTurn.code == body.source_turn_id, QaSession.owner_id == pk)
        )
        if t is None:
            raise NotFound("轮次不存在", details={"id": body.source_turn_id})
        turn_pk = t.id
    await get_adapter(session).xact_lock(session, "qa.permission_request.code")
    codes = (await session.scalars(select(QaPermissionRequest.code))).all()
    nums = [int(c[2:]) for c in codes if c.startswith("AP") and c[2:].isdigit()]
    req = QaPermissionRequest(
        code=f"AP{(max(nums) if nums else 0) + 1:04d}",  # [推断] 申请号 AP0001…
        requester_id=pk,
        scope=body.scope,
        object_label=body.object,
        reason=body.reason.strip(),
        duration_days=body.duration,
        source_turn_id=turn_pk,
        approver=None,  # 尚未配置审批路由，持久化待审批申请并等待实际分配。
        status=PermRequestStatus.pending,
    )
    session.add(req)
    await session.flush()
    return PermRequestOut(id=req.code, status=req.status.value, approver=req.approver)


@router.get(
    "/session-options", dependencies=_WB, response_model=SessionOptionsOut, summary="W17 范围 / 口径下拉"
)
async def session_options(session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    metrics, _ = await catalog.directory(session, ctx.ver)
    repo = r.OptionRepo(session)
    opts = lambda rows: [OptionOut(value=o.option_value, label=o.label) for o in rows]  # noqa: E731
    return SessionOptionsOut(
        scopes=opts(await repo.by_kind("scope")),
        calibers=opts(await repo.by_kind("caliber")),
        metric={
            variant: MetricRefOut(id=m["code"], name=m["name"], version=m["version"])
            for variant, key in (("ex", "repeat"), ("in", "repeat_tax"))
            if (m := catalog.metric_of(metrics, key)) is not None
        },
    )


# ---------------------------------------------------------------- 页面与模板


@router.get(
    "/pages",
    dependencies=_PG,
    response_model=PageListOut,
    response_model_exclude_none=True,
    summary="P1 我的页面",
)
async def list_pages(
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    p: P10,
    kw: str | None = None,
    src: PageSourceKind | None = None,
    share: Literal["已共享", "仅自己"] | None = None,
    status: PageStatus | None = None,
    view: Literal["brief", "full"] = "full",
):
    pk, u, viewer = await svc.effective_viewer(session, user, ctx)
    repo = r.PageRepo(session)
    visible = repo.visible_clause(pk, u.dept, include_shared=True)
    full = view == "full"
    shared = None if share is None else share == "已共享"
    rows, total = await repo.list_page(
        repo.list_query(visible, kw=_kw(kw), src=src, shared=shared, status=status, full=full), p
    )
    wb_total = await r.count_of(session, repo.list_query(visible, src=PageSourceKind.workbench))
    if full:  # 卡片判权同 P3（共享页在预览时会出现在列表里）
        items = [await svc.page_view_out(session, x, viewer, ctx, metadata_only=True) for x in rows]
    else:
        items = [svc.page_brief_out(x) for x in rows]
    return PageListOut.of(items, total, p, from_workbench_count=wb_total)


@router.get(
    "/pages/{pid}",
    dependencies=_PG,
    response_model=PageFullOut,
    response_model_exclude_none=True,
    summary="P3 页面详情",
)
async def get_page(pid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    pk, u, viewer = await svc.effective_viewer(session, user, ctx)
    repo = r.PageRepo(session)
    x = await repo.detail(pid)
    if x is None or not await repo.is_visible(x.id, repo.visible_clause(pk, u.dept, include_shared=True)):
        raise NotFound("页面不存在", details={"id": pid})
    # A shared read computes an ephemeral current-viewer projection;
    # owner caches are never reused across users.
    return await svc.page_view_out(session, x, viewer, ctx, temporary=True)


@router.get("/templates", dependencies=_PG, response_model=Page[TemplateOut], summary="P11 模板库")
async def list_templates(
    session: SessionDep, user: CurrentUserDep, p: P10, kw: str | None = None, scene: str | None = None
):
    repo = r.TemplateRepo(session)
    rows, total = await repo.list_page(repo.list_query(_kw(kw), scene), p)
    from app.modules.qa.page_execution import template_capability

    items = []
    for template in rows:
        can_create, reason = await template_capability(session, template, include_workshop=True)
        if user.ontology_role not in ("owner", "editor"):
            can_create, reason = False, "当前本体工作空间为只读权限"
        items.append({**svc.template_out(template), "can_create": can_create, "unavailable_reason": reason,
                      "can_manage": svc.can_manage_template(user, template)})
    return Page.of(items, total, p)


@router.get("/templates/{tid}", dependencies=_PG, response_model=TemplateOut, summary="P12 模板详情")
async def get_template(tid: str, session: SessionDep, user: CurrentUserDep):
    repo = r.TemplateRepo(session)
    t = (await session.scalars(repo.list_query(None, None).where(QaTemplate.code == tid))).first()
    if t is None:
        raise NotFound(repo.not_found_message, details={"id": tid})
    from app.modules.qa.page_execution import template_capability

    can_create, reason = await template_capability(session, t, include_workshop=True)
    if user.ontology_role not in ("owner", "editor"):
        can_create, reason = False, "当前本体工作空间为只读权限"
    return {**svc.template_out(t), "can_create": can_create, "unavailable_reason": reason,
            "can_manage": svc.can_manage_template(user, t)}


# ---------------------------------------------------------------- 对象类型


@router.get(
    "/objects/types",
    dependencies=_OBJ,
    response_model=list[ObjectTypeOut],
    response_model_exclude_none=True,
    summary="O1 对象类型",
)
async def object_types(session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    rows = await r.ObjectTypeRepo(session).current()
    return [
        ObjectTypeOut(
            kind=x.kind,
            label=x.label,
            unit=x.unit,
            kw_placeholder=x.kw_placeholder,
            facets=x.facet_defs,
            columns=x.column_defs,
        )
        for x in rows
        if x.column_defs
    ]


# ---------------------------------------------------------------- 调优


@tuning.get("/summary", response_model=TuningSummaryOut, summary="T1 调优页签计数")
async def tuning_summary(session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    versions = VersioningService()
    if ctx.ver:
        release = await versions.get_release(session, ctx.ver)
        if release is None:
            raise NotFound("本体版本不存在", details={"ver": ctx.ver})
        version = release.ver
    else:
        version = await versions.current_version(session)
    # Latest tuning record, not a source watermark: the UI label is “数据截至”.
    from app.modules.qa.models import QaCert, QaEvalRun, QaFeedback, QaFreqQuestion

    latest_values = [
        await session.scalar(select(func.max(QaCert.certified_at))),
        await session.scalar(select(func.max(QaEvalRun.run_at))),
        await session.scalar(select(func.max(QaFeedback.fed_back_at))),
        await session.scalar(select(func.max(QaFreqQuestion.computed_at))),
    ]
    latest = max((value for value in latest_values if value is not None), default=None)
    return TuningSummaryOut(
        version=version or "",
        data_as_of=svc.fmt_min(latest) or "",
        recert_count=await r.CertRepo(session).count_status(CertStatus.recert),
        open_feedback=await r.FeedbackRepo(session).count_open(),
        uncert_freq=await r.FreqRepo(session).count_uncert(),
        eval_total=await r.EvalQuestionRepo(session).total(),
    )


@tuning.get("/plan-options", response_model=PlanOptionsOut, response_model_exclude_none=True, summary="T2")
async def plan_options(session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    metrics, dims = await catalog.directory(session, ctx.ver)
    return PlanOptionsOut(
        metrics=[TMetricOut(**m) for m in metrics.values()],
        dims=dims,
        times=catalog.TIMES,
    )


@tuning.get("/certs", response_model=Page[CertOut], response_model_exclude_none=True, summary="T3 认证问答")
async def list_certs(
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    p: P15,
    kw: str | None = None,
    status: CertStatus | None = None,
    metric: str | None = None,
):
    metrics, _ = await catalog.directory(session, ctx.ver, include_dims=False)
    repo = r.CertRepo(session)
    rows, total = await repo.list_page(
        repo.list_query(
            _kw(kw), status, catalog.metric_key(metric, require_ontology_id(session)) if metric else None
        ),
        p,
    )
    return Page.of([svc.cert_out(c, metrics) for c in rows], total, p)


@tuning.get("/certs/{cid}", response_model=CertOut, response_model_exclude_none=True, summary="T4")
async def get_cert(cid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    metrics, _ = await catalog.directory(session, ctx.ver, include_dims=False)
    return svc.cert_out(await r.CertRepo(session).get_by_code_or_404(cid), metrics)


def _metric_of(key: str | None, metrics: catalog.Metrics) -> dict:
    m = catalog.metric_of(metrics, key)
    if m is None:
        raise CertBadPlan(details={"metric": key})
    return m


class CertBadPlan(AppError):
    status_code, code, message = 422, "VALIDATION_FAILED", "语义计划里的指标不存在"


async def _new_cert(
    session, question: str, plan: dict, source: str, metrics: catalog.Metrics, **kw
) -> QaCert:
    await get_adapter(session).xact_lock(session, "qa.cert.code")
    if await session.scalar(select(QaCert.id).where(func.lower(QaCert.question) == question.lower())):
        raise DuplicateKey(f"已有认证问答「{question}」", details={"question": question})
    m = _metric_of(plan["metric"], metrics)
    plan = {**plan, "metric": m["key"]}
    codes = (await session.scalars(select(QaCert.code))).all()
    nums = [int(c[3:]) for c in codes if c.startswith("CQ-") and c[3:].isdigit()]
    c = QaCert(
        code=f"CQ-{(max(nums) if nums else 0) + 1:03d}",  # 同前端 addCert：CQ-最大号+1
        question=question,
        sem_plan=plan,
        metric_code=m["code"],
        metric_version=catalog.version_int(m["version"]),
        source=source,
        variants=[],
        **kw,
    )
    session.add(c)
    await session.flush()
    # 同前端 addCert：同一问题的高频问题挂上这条认证问答
    for f in (await session.scalars(select(QaFreqQuestion).where(QaFreqQuestion.question == question))).all():
        f.cert_id = c.id
    await session.flush()
    await session.refresh(c, ["variants"])
    return c


_CERT = {"response_model": CertOut, "response_model_exclude_none": True}


@tuning.post("/certs", status_code=201, **_CERT, summary="T5 新建认证问答")
async def create_cert(body: CertCreateIn, session: SessionDep, user: CurrentUserDep):
    metrics, _ = await catalog.directory(session)
    q = body.question.strip()
    if not q:
        raise EmptyInput("问题不能为空")
    plan = body.plan.model_dump(exclude_none=True)
    m = _metric_of(plan["metric"], metrics)
    cr = m.get("cr")
    c = await _new_cert(
        session,
        q,
        plan,
        "手动新建",
        metrics,
        status=CertStatus.pending,  # 新建只登记，复核后点「认证」才生效
        cr_code=cr,
        note=f"{m['name']}受 {cr} 影响（未发布），认证后发布还需按新口径重新认证"
        if cr
        else "新建问答，复核语义计划后点“认证”",
    )
    await audit(session, user, action="qa.cert.create", target=c.code)
    return svc.cert_out(c, metrics)


def _certify(c: QaCert, name: str, metrics: catalog.Metrics) -> None:
    m = _metric_of(c.sem_plan.get("metric"), metrics)
    pending = m.get("cr")
    c.metric_code, c.metric_version = m["code"], catalog.version_int(m["version"])
    c.cr_code = pending
    c.certifier, c.certified_at = name, clock.now()
    if pending:
        c.status = CertStatus.recert
        c.note = f"已按 {m.get('version', '')} 认证；{pending} 发布后需再次认证"
    else:
        c.status, c.cr_code, c.note = CertStatus.certified, None, None


@tuning.post("/certs/{cid}:certify", **_CERT, summary="T6 认证")
async def certify_cert(cid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    metrics, _ = await catalog.directory(session)
    _, u = await svc.effective_user(session, user, ctx)
    c = await r.CertRepo(session).get_by_code_or_404(cid)
    if c.status not in (CertStatus.pending, CertStatus.recert):
        raise StateInvalid(details={"id": cid, "status": c.status.value})
    _certify(c, u.name, metrics)
    await session.flush()
    invalidate_ontology_graph(require_ontology_id(session))
    await audit(session, user, action="qa.cert.certify", target=c.code)
    return svc.cert_out(c, metrics)


@tuning.patch("/certs/{cid}", **_CERT, summary="T7 停用 / 启用")
async def toggle_cert(cid: str, body: CertToggleIn, session: SessionDep, user: CurrentUserDep):
    c = await r.CertRepo(session).get_by_code_or_404(cid)
    # 照前端 CertTab.toggle：停用 → 已停用；启用一律 → 已认证（第 12 节待定）
    c.status = CertStatus.certified if body.enabled else CertStatus.disabled
    await session.flush()
    invalidate_ontology_graph(require_ontology_id(session))
    await audit(session, user, action="qa.cert.toggle", target=c.code, detail={"enabled": body.enabled})
    return svc.cert_out(c, (await catalog.directory(session))[0])


@tuning.put("/certs/{cid}/variants", **_CERT, summary="T8 同问法")
async def put_variants(cid: str, body: CertVariantsIn, session: SessionDep, user: CurrentUserDep):
    c = await r.CertRepo(session).get_by_code_or_404(cid)
    want = [v.strip() for v in body.variants if v.strip()]
    if len({v.lower() for v in want}) != len(want):
        raise DuplicateKey("已有相同问法", details={"variants": want})
    taken = (
        await session.scalars(
            select(QaCertVariant.question).where(
                QaCertVariant.cert_id != c.id,
                func.lower(QaCertVariant.question).in_([v.lower() for v in want]),
            )
        )
    ).all()
    if taken:
        raise DuplicateKey("同问法已挂在别的认证问答上", details={"variants": list(taken)})
    keep = set(want)
    for v in list(c.variants):
        if v.question not in keep:
            c.variants.remove(v)
    await session.flush()
    have = {v.question for v in c.variants}
    for v in want:
        if v not in have:
            c.variants.append(QaCertVariant(question=v))
    await session.flush()
    invalidate_ontology_graph(require_ontology_id(session))
    await session.refresh(c, ["variants"])
    await audit(session, user, action="qa.cert.variants", target=c.code)
    return svc.cert_out(c, (await catalog.directory(session))[0])


@tuning.get(
    "/eval/runs",
    response_model=Page[EvalRunOut],
    response_model_exclude_none=True,
    summary="T9 评测运行",
)
async def list_runs(session: SessionDep, user: CurrentUserDep, p: P15, trigger: str | None = None):
    repo = r.EvalRunRepo(session)
    rows, total = await repo.list_page(repo.list_query(trigger), p)
    counts = await repo.fail_counts([x.id for x in rows])
    return Page.of([svc.run_out(x, counts.get(x.id, 0)) for x in rows], total, p)


@tuning.get(
    "/eval/runs/{rid}",
    response_model=EvalRunDetailOut,
    response_model_exclude_none=True,
    summary="T10",
)
async def get_run(rid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep, p: P12):
    x = await r.EvalRunRepo(session).get_by_code_or_404(rid)
    return await svc.run_detail(session, x, p, ctx.ver)


@tuning.get(
    "/eval/questions",
    response_model=EvalQListOut,
    response_model_exclude_none=True,
    summary="T12 评测题",
)
async def list_eval_questions(
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    p: P15,
    group: str | None = None,
    last: EvalLast | None = None,  # type: ignore[valid-type]
    kw: str | None = None,
):
    metrics, _ = await catalog.directory(session, ctx.ver, include_dims=False)
    repo = r.EvalQuestionRepo(session)
    rows, total = await repo.list_page(repo.list_query(group, last, _kw(kw)), p)
    counts = await repo.group_counts()
    groups = [GroupCountOut(group=g, n=n) for g, n in counts.items()]
    return EvalQListOut.of([svc.eval_q_out(q, metrics) for q in rows], total, p, group_counts=groups)


@tuning.get(
    "/feedbacks",
    response_model=Page[FeedbackDetailOut],  # [推断] 行内按钮要 certBlock / coveredBy，列表直接给详情字段
    response_model_exclude_none=True,
    summary="T13 用户反馈",
)
async def list_feedbacks(
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    p: P15,
    kw: str | None = None,
    status: FbStatus | None = None,
    fix_kind: Annotated[FixKind | None, Query(alias="fixKind")] = None,
):
    metrics, _ = await catalog.directory(session, ctx.ver, include_dims=False)
    repo = r.FeedbackRepo(session)
    rows, total = await repo.list_page(repo.list_query(_kw(kw), status, fix_kind), p)
    codes = await repo.user_codes([f.user_id for f in rows if f.user_id])
    _, _, viewer = await svc.effective_viewer(session, user, ctx)
    return Page.of(await svc.feedback_details(session, list(rows), codes, metrics, user=viewer), total, p)


@tuning.get(
    "/feedbacks/{fid}",
    response_model=FeedbackDetailOut,
    response_model_exclude_none=True,
    summary="T14",
)
async def get_feedback(fid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    metrics, _ = await catalog.directory(session, ctx.ver, include_dims=False)
    repo = r.FeedbackRepo(session)
    f = await repo.get_by_code_or_404(fid)
    codes = await repo.user_codes([f.user_id] if f.user_id else [])
    _, _, viewer = await svc.effective_viewer(session, user, ctx)
    return await svc.feedback_detail(session, f, codes.get(f.user_id), metrics, user=viewer)


@tuning.get("/freq", response_model=Page[FreqOut], response_model_exclude_none=True, summary="T18 高频问题")
async def list_freq(
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    p: P15,
    period: Literal["7", "30"] = "30",
    cert: Literal["未认证", "已认证"] | None = None,
    kw: str | None = None,
):
    metrics, _ = await catalog.directory(session, ctx.ver, include_dims=False)
    repo = r.FreqRepo(session)
    certified = None if cert is None else cert == "已认证"
    stmt, _ = repo.list_query(int(period), certified, _kw(kw))
    total = await r.count_of(session, stmt)
    c = p.clamp(total)  # 先数 total 再按收拢后的页码取（越界 → 最后一页，CONVENTIONS §3）
    rows = (await session.execute(stmt.offset(c.offset).limit(c.size))).all()
    return Page.of([svc.freq_out(x, rank, metrics) for x, rank in rows], total, p)


@tuning.post("/freq/{fid}:certify", **_CERT, summary="T19 高频问题设为认证问答")
async def certify_freq(fid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    metrics, _ = await catalog.directory(session)
    _, u = await svc.effective_user(session, user, ctx)
    f = await r.FreqRepo(session).get_by_code_or_404(fid)
    if f.cert_id is not None:
        raise StateInvalid(details={"id": fid, "cert": f.cert.code if f.cert else None})
    m = _metric_of(f.sem_plan.get("metric"), metrics)
    cr = m.get("cr")
    c = await _new_cert(
        session,
        f.question,
        f.sem_plan,
        "高频问题推荐",
        metrics,
        hits=f.hits30,
        cr_code=cr,
        status=CertStatus.pending,
    )
    _certify(c, u.name, metrics)  # 同 T6：有未发布 CR → 待重新认证
    await session.flush()
    invalidate_ontology_graph(require_ontology_id(session))
    await audit(session, user, action="qa.freq.certify", target=c.code, detail={"freq": fid})
    return svc.cert_out(c, metrics)


@tuning.get("/synonyms", response_model=list[SynonymOut], response_model_exclude_none=True, summary="T20")
async def list_synonyms(session: SessionDep, user: CurrentUserDep):
    return [
        SynonymOut(word=s.word, target=s.target, cr=s.cr_code) for s in await r.SynonymRepo(session).all()
    ]


# ---------------------------------------------------------------- T11 运行评测 / T15–T17 反馈处理（写）

_TM = [Depends(require_func("qa-tuning", "manage"))]


class EvalGroupInvalid(AppError):
    status_code, code, message = 422, "VALIDATION_FAILED", "评测分组不存在"


async def next_run_code(session: AsyncSession) -> str:
    """ER-最大号+1（同前端 startRun）。并发安全：先拿事务级咨询锁串行取号，锁持有到本事务结束，
    后到的请求要等前一个提交（或回滚）后才读最大号；`code` 唯一约束兜底。"""
    await get_adapter(session).xact_lock(session, "qa.eval_run.code")
    codes = (await session.scalars(select(QaEvalRun.code))).all()
    nums = [int(c[3:]) for c in codes if c.startswith("ER-") and c[3:].isdigit()]
    return f"ER-{(max(nums) if nums else 0) + 1:04d}"


@tuning.post(
    "/eval/runs",
    status_code=202,
    dependencies=_TM,
    response_model=EvalRunOut,
    response_model_exclude_none=True,
    summary="T11 运行评测（后台逐题比对，不改口径）",
)
async def start_run(
    body: EvalRunIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    llm: Annotated[LLMClient, Depends(get_llm)],
    runner: Annotated[Callable, Depends(eval_job.get_runner)],
):
    pk, u = await svc.effective_user(session, user, ctx)
    source = await _own_session(session, pk, body.session_id)
    group = None if body.group in eval_job.ALL else body.group
    if group is not None and group not in await r.EvalQuestionRepo(session).group_counts():
        raise EvalGroupInvalid(details={"group": body.group})
    n = int(
        await session.scalar(select(func.count()).select_from(eval_job.questions_query(group).subquery()))
        or 0
    )
    from app.modules.versioning.service import PUBLISH_LOCK

    await get_adapter(session).xact_lock(session, PUBLISH_LOCK)
    code = await next_run_code(session)
    active = await session.scalar(
        select(QaEvalRun.code)
        .where(
            (QaEvalRun.status == RunStatus.running)
            | ((QaEvalRun.status == RunStatus.queued) & QaEvalRun.queue_job_id.is_not(None))
        )
        .limit(1)
    )
    if active:
        raise AppError(
            "已有评测正在运行或等待执行", code="QA_EVAL_BUSY", status_code=409, details={"id": active}
        )
    run = QaEvalRun(
        code=code,
        run_at=clock.now(),
        trigger_label="手动运行",
        version_label=await VersioningService().current_version(session),
        scope=f"全部 {n} 题" if group is None else f"{group}相关 {n} 题",
        total=n,
        passed=0,
        status=RunStatus.queued,
        operator=u.name,
        execution_context={
            "ontologyId": require_ontology_id(session),
            "userId": user.id,
            "tenantId": user.tenant_id,
            "sessionId": source.code,
            "group": group,
            "scope": source.scope,
            "caliber": source.caliber,
        },
    )
    await eval_job.prepare_run(session, user, run, group)
    session.add(run)
    await session.flush()
    run.queue_job_id = await runner(session, run.code, group, llm, user)
    await session.flush()
    await audit(
        session,
        user,
        action="qa.eval.run",
        target=run.code,
        detail={"group": body.group, "sessionId": source.code},
    )
    return svc.run_out(run, 0)


async def _fb(session, fid: str) -> QaFeedback:
    return await r.FeedbackRepo(session).get_by_code_or_404(fid)


async def _fb_out(session, f: QaFeedback, user) -> FeedbackDetailOut:
    codes = await r.FeedbackRepo(session).user_codes([f.user_id] if f.user_id else [])
    return await svc.feedback_detail(session, f, codes.get(f.user_id), user=user)


def _need_open(f: QaFeedback, *allowed: FbStatus) -> None:
    if f.status not in (allowed or (FbStatus.open,)):
        raise StateInvalid(details={"id": f.code, "status": f.status.value})


async def _syn_to_cr(session: AsyncSession, user, f: QaFeedback, body: FbSynonymIn):
    """T15 词还没在变更单里：走静态 X3——新建草稿（或加入 body.join 指定的草稿），目标 {kind:'knowledge'}，
    同义词作为 synonyms 段的一行 add（保留该段已有行）。目标知识按 fix.target 去掉版本号后的名称找；
    找不到 → isNew，id 由 qa 给 [推断]。
    别的单子已占用该知识 → 静态 409 TARGET_IN_OTHER_CR（details.crId）原样返回。"""
    import re

    from app.modules.static.cr_write import CrWriteService
    from app.modules.static.models import ChangeRequest, CrItem, Knowledge
    from app.modules.static.schemas import CRCreateIn, ItemIn, ItemsPutIn, TargetIn

    name = re.sub(r"\s*v\d+$", "", (f.fix_target or f.fix_text).strip()) or f.fix_text
    k = await session.scalar(select(Knowledge).where(Knowledge.name == name).limit(1))
    t = (
        TargetIn(kind="knowledge", id=k.code, name=k.name)
        if k is not None
        else TargetIn(kind="knowledge", id=f"K-{f.code}"[:64], is_new=True, name=name)
    )
    w = CrWriteService(session)
    if body.join:
        code = await w.add_target(body.join, user, t)
    else:
        title = (body.title or f"补同义词：{f.fix_text}")[:40]
        code = await w.create(
            user, CRCreateIn(title=title, reason=f"问数反馈 {f.code}：{f.reason}", target=t)
        )
    cr_id = await session.scalar(select(ChangeRequest.id).where(ChangeRequest.code == code))
    old = (
        await session.scalars(
            select(CrItem)
            .where(
                CrItem.cr_id == cr_id,
                CrItem.target_kind == "knowledge",
                CrItem.target_id == t.id,
                CrItem.section == "synonyms",
            )
            .order_by(CrItem.seq, CrItem.id)
        )
    ).all()
    rows = [ItemIn(key=i.item_key, op=i.op, before=i.before, after=i.after) for i in old]
    if f.fix_text not in {i.key for i in rows}:
        rows.append(ItemIn(key=f.fix_text, op="add", after=f.fix_text))
    await w.put_items(code, user, ItemsPutIn(target=t, section="synonyms", rows=rows))
    syn = QaSynonymLink(word=f.fix_text, target=name, cr_code=code)
    session.add(syn)
    await session.flush()
    return syn


@tuning.post(
    "/feedbacks/{fid}:to-synonym",
    dependencies=_TM,
    response_model=FbSynonymOut,
    response_model_exclude_none=True,
    summary="T15 转为同义词（已在变更单里 → 关联；否则新建 / 加入草稿变更单）",
)
async def feedback_to_synonym(
    fid: str, body: FbSynonymIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    _, u = await svc.effective_user(session, user, ctx)
    f = await _fb(session, fid)
    _need_open(f)
    syn = await r.SynonymRepo(session).by_word(f.fix_text)
    if syn is None or not syn.cr_code:
        syn = await _syn_to_cr(session, user, f, body)
    st = (
        FbStatus.await_release
        if await svc.cr_status(session, syn.cr_code) == "已通过"
        else FbStatus.to_synonym
    )
    same = (
        await session.scalars(
            select(QaFeedback).where(
                QaFeedback.status == FbStatus.open,
                QaFeedback.fix_kind == FixKind.synonym,
                QaFeedback.fix_text == f.fix_text,
            )
        )
    ).all()
    targets = {x.id: x for x in [f, *same]}.values()  # 同一个词的待处理反馈一起改
    for x in targets:
        x.status, x.resolved_by, x.cr_code, x.handler = st, syn.cr_code, syn.cr_code, u.name
    await session.flush()
    invalidate_ontology_graph(require_ontology_id(session))
    affected = sorted(x.code for x in targets)
    await audit(
        session,
        user,
        action="qa.feedback.to_synonym",
        target=f.code,
        detail={"cr": syn.cr_code, "affected": affected},
    )
    return FbSynonymOut(cr_id=syn.cr_code, affected=affected, feedback=await _fb_out(session, f, user))


class CertNoPlan(AppError):
    status_code, code, message = 422, "CERT_NO_PLAN", "还没有可用的语义计划"


@tuning.post(
    "/feedbacks/{fid}:to-cert",
    dependencies=_TM,
    response_model=FbCertOut,
    response_model_exclude_none=True,
    summary="T16 转为认证问答（已有 → 加同问法；否则按语义计划新建并认证）",
)
async def feedback_to_cert(fid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    metrics, _ = await catalog.directory(session)
    _, u = await svc.effective_user(session, user, ctx)
    f = await _fb(session, fid)
    _need_open(f)
    existing, plan = await svc.feedback_plan(session, f)
    if existing is not None:
        c, mode = existing, "variant"
    elif plan:
        m = _metric_of(plan.get("metric"), metrics)
        cr = m.get("cr")
        c = await _new_cert(
            session, f.fix_text, plan, "反馈纠错", metrics, cr_code=cr, status=CertStatus.pending
        )
        _certify(
            c, u.name, metrics
        )  # [推断] 同前端 toCert / T19：确认卡「认证」即认证；有未发布 CR → 待重新认证
        mode = "new"
    else:
        raise CertNoPlan(details={"id": fid, "question": f.fix_text})
    added: QaCertVariant | None = None
    have = {v.question.lower() for v in c.variants}
    if f.question != c.question and f.question.lower() not in have and len(f.question) <= 40:
        taken = await session.scalar(
            select(QaCertVariant.id).where(func.lower(QaCertVariant.question) == f.question.lower())
        )
        if taken is None:  # 同问法全局唯一：已挂在别处就不加
            added = QaCertVariant(question=f.question)
            c.variants.append(added)
    f.status, f.cert_id, f.resolved_by, f.handler = FbStatus.to_cert, c.id, c.code, u.name
    await session.flush()
    invalidate_ontology_graph(require_ontology_id(session))
    f.cert_variant_id = added.id if added is not None else None  # 记下来，T17 重开时撤销
    await audit(
        session, user, action="qa.feedback.to_cert", target=f.code, detail={"cert": c.code, "mode": mode}
    )
    return FbCertOut(cert_id=c.code, mode=mode, feedback=await _fb_out(session, f, user))


@tuning.post(
    "/feedbacks/{fid}:ignore",
    dependencies=_TM,
    response_model=FeedbackDetailOut,
    response_model_exclude_none=True,
    summary="T17 忽略",
)
async def feedback_ignore(fid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    _, u = await svc.effective_user(session, user, ctx)
    f = await _fb(session, fid)
    _need_open(f)
    f.status, f.handler = FbStatus.ignored, u.name
    await session.flush()
    await audit(session, user, action="qa.feedback.ignore", target=f.code)
    return await _fb_out(session, f, user)


@tuning.post(
    "/feedbacks/{fid}:reopen",
    dependencies=_TM,
    response_model=FeedbackDetailOut,
    response_model_exclude_none=True,
    summary="T17 重新打开",
)
async def feedback_reopen(fid: str, session: SessionDep, user: CurrentUserDep):
    """`已忽略` / `已转认证问答` → `待处理`。

    [推断] 前端只在 `已忽略` 行给「重新打开」；后端也接受 `已转认证问答`，用来撤销误转：
    删掉 T16 加上的同问法（`cert_variant_id`，被 T8 删过就跳过）。T16 新建的认证问答**保留**，
    同前端 mock `reopen` 只改反馈、不动认证问答（mock 没写这种情况）。
    """
    f = await _fb(session, fid)
    _need_open(f, FbStatus.ignored, FbStatus.to_cert)
    if f.cert_variant_id is not None:
        v = await session.get(QaCertVariant, f.cert_variant_id)
        f.cert_variant_id = None
        if v is not None:
            await session.delete(v)
    f.status, f.handler, f.resolved_by, f.cr_code, f.cert_id = FbStatus.open, None, None, None, None
    await session.flush()
    invalidate_ontology_graph(require_ontology_id(session))
    await audit(session, user, action="qa.feedback.reopen", target=f.code)
    return await _fb_out(session, f, user)


router.include_router(tuning)

# R2 我的页面写接口 P2、P4–P10（qa-pages 流，独立文件，见 pages_api.py）
from app.modules.qa.pages_api import pages as _pages_router  # noqa: E402

router.include_router(_pages_router)

# R3/R4 对象搜索 / 详情 O2–O7、O9（qa-pages 流，独立文件，见 objects_api.py）
from app.modules.qa.objects_api import objects as _objects_router  # noqa: E402

router.include_router(_objects_router)

# 通用对象搜索 / 详情（元数据驱动，独立文件，见 explore_api.py 与 generic-object-explorer.md）
from app.modules.qa.explore_api import explore as _explore_router  # noqa: E402

router.include_router(_explore_router)

from app.modules.qa.interface_query import router as _interface_query_router  # noqa: E402

router.include_router(_interface_query_router)

from app.modules.qa.metric_query import router as _metric_query_router  # noqa: E402

router.include_router(_metric_query_router)

# M1 问数 MCP（只读工具，API 密钥按工具 scope 鉴权，见 mcp_tools.py）
from app.modules.qa.mcp_tools import mcp as _mcp_router  # noqa: E402

router.include_router(_mcp_router)

from app.modules.qa.quality_goal_api import router as _quality_goal_router  # noqa: E402

router.include_router(_quality_goal_router)

from app.modules.office.api import router as _office_router  # noqa: E402

router.include_router(_office_router)
from app.modules.qa.goal_router import router as _goal_router  # noqa: E402
router.include_router(_goal_router)

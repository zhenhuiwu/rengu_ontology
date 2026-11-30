"""Background delivery of queued messages, reusing canonical idempotent assistant APIs."""
import asyncio
import logging
import re
import time
from uuid import UUID

from sqlalchemy import literal, select, update
from sqlalchemy.dialects.postgresql import JSONB

from app.common.auth import resolve_user
from app.common.context import ViewContext
from app.core.clock import now
from app.core.errors import NotFound
from app.db.session import get_sessionmaker
from app.jobs.scope import scoped_sessions, workspace_ids
from app.modules.qa import message_queue as queue
from app.modules.qa.queue_models import AssistantMessage

log = logging.getLogger(__name__)
FINISHED = {"completed", "cancelled"}
_CREDENTIAL_PREFIX = re.compile(r"rg_(?:live|test)_|(?<![a-z0-9_])sk-|\bBearer\s+", re.I)


BACKGROUND_WAIT_PHASES = {
    "waiting_data",
    "monitoring",
    "waiting_feedback",
    "waiting_function",
    "waiting_workflow",
    "waiting_time_window",
    "waiting_effect_observation",
    "waiting_resource",
}


def _goal_accepts_messages(state, phase):
    return state in FINISHED or state == "paused" or (
        state == "waiting_action" and (phase in BACKGROUND_WAIT_PHASES or not phase)
    )


async def wait_reason(session, user, row):
    if row.channel == "build":
        from app.modules.auto_ontology.conversations import owned
        from app.modules.auto_ontology.build_jobs import active
        from app.modules.auto_ontology.models import BuildMessage
        from sqlalchemy.orm import aliased
        conversation = await owned(session, user, row.conversation_id)
        answer = aliased(BuildMessage)
        answered = select(answer.id).where(answer.conversation_id == BuildMessage.conversation_id,
            answer.request_key == BuildMessage.request_key, answer.role == "assistant").exists()
        pending = await session.scalar(select(BuildMessage.id).where(BuildMessage.conversation_id == conversation.id,
            BuildMessage.role == "user", BuildMessage.source != "browser_import", ~answered,
            BuildMessage.request_key != str(row.execution.get("requestId", "")).replace("-", "")).limit(1))
        if pending:
            return "正在等待上一条构建消息结束"
        if conversation.plan_id and await active(session, conversation.plan_id):
            return "当前构建正在保存，队列将在保存结束后继续"
        return None
    from app.modules.qa.task_models import QaTask, QaTaskStep
    if row.execution.get("clientMessageId") and not row.result:
        return None  # Reconcile the original dispatch before waiting on a goal it may already have started.
    task_id = row.result.get("taskId")
    if task_id:
        task = await session.scalar(select(QaTask).where(QaTask.code == task_id, QaTask.owner_code == user.id))
        if task is None:
            return "原任务记录不可读取，请核对原会话"
        step = await session.scalar(select(QaTaskStep).where(QaTaskStep.task_id == task.id,
            QaTaskStep.goal_revision == task.goal_revision).order_by(QaTaskStep.id.desc()).limit(1))
        if step and row.result.get("lastStepId") != f"{step.id}:{step.state}":
            labels = {"goal_plan": "准备下一步方案", "goal_verify": "核验目标结果", "goal_observe": "观察最新业务状态",
                "goal_wait": "等待原运行结果", "query_objects": "查询对象数据", "query_relation": "查证对象关系",
                "query_metric": "计算业务指标", "invoke_function": "调用计算函数", "submit_function": "提交异步计算",
                "execute_action": "处理业务动作", "start_automation": "处理自动化流程", "evaluate_condition": "核验业务条件",
                "inspect_readiness": "定位本体工程缺口", "explore_ontology": "探索相关本体能力", "read_definition": "读取能力定义"}
            operation = (step.params or {}).get("tool", step.operation)
            label = labels.get(operation, "处理当前步骤")
            prefix = {"pending": "已安排", "running": "正在", "completed": "已取得结果", "failed": "需要处理"}.get(step.state, "当前步骤")
            queue.progress(
                session,
                row,
                "task_step",
                f"{prefix} · {label}",
                detail={
                    "id": f"task-step-{step.id}",
                    "kind": "thinking" if operation == "goal_plan" else "verification" if operation in ("goal_verify", "goal_observe") else "tool_call",
                    "title": label,
                    "status": "running" if step.state in ("pending", "running") else ("error" if step.state == "failed" else "ok"),
                    "summary": f"{prefix} · {label}",
                    "operation": operation,
                },
            )
            if step.state == "completed" and step.operation == "goal_plan":
                from app.modules.qa.task_service import contains_credentials
                decision = (step.result or {}).get("decision") or {}
                summary = (decision.get("plan") or {}).get("summary") if decision.get("kind") == "plan" else None
                if isinstance(summary, str) and not contains_credentials(summary):
                    queue.progress(
                        session,
                        row,
                        "plan_summary",
                        summary,
                        detail={
                            "id": f"task-plan-{step.id}",
                            "kind": "plan_draft",
                            "title": "生成执行方案",
                            "status": "ok",
                            "summary": summary[:300],
                        },
                    )
            row.result = {**row.result, "lastStepId": f"{step.id}:{step.state}"}
        state = task.state
        if state in ("waiting_input", "waiting_confirmation") or _goal_accepts_messages(
            state, ((task.context or {}).get("goalRuntime") or {}).get("phase")
        ):
            return None
        if state in ("failed", "budget_exhausted", "blocked"):
            return f"__TERMINAL_FAILED__:{task.error_message or '任务处理未通过'}"
    else:
        # FIFO below serializes chat turns. A background goal has its own
        # lifecycle; classify this new message before deciding if it concerns it.
        return None
    return {"waiting_input": "等待你补充信息或批准方案", "waiting_confirmation": "等待审批",
            "queued": "当前目标等待后台处理", "running": "当前目标正在处理",
            "waiting_action": "等待执行或外部结果", "paused": "当前任务已暂停",
            "unknown": "原操作结果未知，等待核对", "failed": "当前任务失败，请处理或取消原任务后继续",
            "blocked": "当前任务需要处理，队列已等待", "budget_exhausted": "当前任务预算已用尽，等待处理"}.get(state, "当前目标仍在推进，完成后继续队列")


def _has_started_execution(execution) -> bool:
    return isinstance(execution, dict) and any(not str(k).startswith("_") for k in execution)


def _correction_context(row) -> dict | None:
    raw = (row.execution or {}).get("_correctionContext") if isinstance(row.execution, dict) else None
    if isinstance(raw, dict) and raw:
        return dict(raw)
    peeked = queue.peek_correction_context(row.code)
    return dict(peeked) if isinstance(peeked, dict) and peeked else None


async def prepare(session, user, row):
    selected = (row.execution or {}).get("_selectedTaskId")
    if _has_started_execution(row.execution) and "_retryId" not in row.execution and not row.execution.get("_refreshContext"):
        if selected:
            from app.modules.qa.workbench_service import queue_context
            await queue_context(session, user, row.conversation_id, task_id=selected)
        return {key: value for key, value in row.execution.items() if not key.startswith("_")}
    if row.channel == "qa":
        from app.modules.qa.workbench_service import queue_context
        current = await queue_context(session, user, row.conversation_id, task_id=selected)
        task = current.get("activeTask")
        body = {"sessionId": row.conversation_id, "message": row.message, "goalMode": row.mode,
                "clientMessageId": row.code, "expectedHead": current["head"]}
        if task:
            body.update(taskId=task["id"], expectedTaskVersion=task["version"])
    else:
        from app.modules.auto_ontology.conversations import owned, page
        current = await page(session, user, await owned(session, user, row.conversation_id))
        body = {"prompt": row.message, "requestId": (row.execution or {}).get("_retryId") or str(UUID(row.code.removeprefix("MSG-"))), "version": current["version"]}
        if current.get("plan"):
            body.update(planId=current["plan"]["id"], lockVersion=current["plan"]["lockVersion"])
    preserved = {
        key: row.execution[key]
        for key in ("_priorRequests", "_correctionContext", "_selectedTaskId", "_thinkingEnabled")
        if key in (row.execution or {})
    }
    row.execution = {**body, **preserved}
    await session.commit()
    return body


async def write_progress(oid, message_id, events, conversation_id=None):
    from app.modules.qa.wakeup import notify_conversation

    previous = None
    while True:
        event = await events.get()
        try:
            if event is None:
                return
            if len(event) == 3:
                kind, label, detail = event
            else:
                kind, label = event
                detail = None
            if kind == "answer_preview":
                label = label()
                event = (kind, label, None)
            if event == previous:
                continue
            from app.modules.qa.queue_models import AssistantProgress
            from app.modules.qa.task_service import contains_credentials
            if kind != "answer_preview" and contains_credentials(label):
                continue
            safe_detail = detail if isinstance(detail, dict) and not contains_credentials(detail) else None
            async with scoped_sessions(oid, worker=False)() as session:
                if kind == "answer_preview":
                    patch = literal({"_answerPreview": label}, type_=JSONB)
                    await session.execute(update(AssistantMessage).where(
                        AssistantMessage.ontology_id == oid, AssistantMessage.id == message_id,
                        AssistantMessage.state == "running",
                    ).values(execution=AssistantMessage.execution.op("||")(patch)))
                else:
                    session.add(AssistantProgress(
                        message_id=message_id,
                        kind=kind[:40],
                        label=str(label)[:300],
                        detail=safe_detail,
                        at=now(),
                    ))
                await session.commit()
            if conversation_id:
                if kind == "answer_preview":
                    from app.modules.qa.wakeup import emit_stream_event
                    emit_stream_event(oid, conversation_id, "refresh", {})
                else:
                    notify_conversation(oid, conversation_id)
            previous = event
        except Exception as error:
            log.warning("Assistant progress persistence interrupted (%s)", type(error).__name__)
        finally:
            events.task_done()


def text_preview_callback(scope, events, *, oid: int | None = None, conv_id: str | None = None, message_code: str = ""):
    from app.modules.qa.wakeup import emit_stream_event

    db_published_at = 0.0
    sse_published_at = 0.0
    cleared = True
    latest = None
    queued = False
    last_sent = ""

    def take_latest():
        nonlocal queued
        queued = False
        return latest

    async def publish(full):
        nonlocal db_published_at, sse_published_at, cleared, latest, queued, last_sent
        stamp = time.monotonic()
        full = full[:65536]
        if _CREDENTIAL_PREFIX.search(full):
            full = ""
        if not full and cleared:
            return
        # QA-2: Push 60-80ms incremental text deltas directly to live SSE without DB write roundtrips.
        if oid is not None and conv_id:
            if not full or not sse_published_at or stamp - sse_published_at >= 0.06:
                delta = full[len(last_sent):] if full.startswith(last_sent) else full
                emit_stream_event(
                    oid,
                    conv_id,
                    "answer_delta",
                    {"messageId": message_code, "text": full, "delta": delta, "reset": not full.startswith(last_sent)},
                )
                last_sent = full
                sse_published_at = stamp if full else 0.0
        # Throttle fallback DB preview persistence to 1.5s when preview scope is available.
        if not scope:
            cleared = not full
            return
        latest = {"scope": scope, "text": full, "expiresAt": now().timestamp() + 120} if full else None
        if full and db_published_at and stamp - db_published_at < 1.5:
            return
        if not queued:
            queued = True
            events.put_nowait(("answer_preview", take_latest))
        db_published_at = stamp if full else 0.0
        cleared = not full

    return publish


def reasoning_stream_callback(oid: int, conv_id: str, message_code: str):
    from app.modules.qa.trace_formatter import redact_trace_text
    from app.modules.qa.wakeup import emit_stream_event

    last_push = 0.0
    buf: list[str] = []

    async def publish(chunk: str, *, step_id: str | None = None, flush: bool = False):
        nonlocal last_push
        if chunk:
            buf.append(chunk)
        stamp = time.monotonic()
        if not buf:
            return
        if not flush and last_push and stamp - last_push < 0.07:
            return
        delta = redact_trace_text("".join(buf), max_len=4000)
        buf.clear()
        last_push = stamp
        if delta:
            emit_stream_event(
                oid,
                conv_id,
                "reasoning_delta",
                {"messageId": message_code, "stepId": step_id, "delta": delta},
            )

    return publish


def trace_step_callback(oid: int, conv_id: str, message_code: str, events=None):
    from app.modules.qa.wakeup import emit_stream_event

    seen_signatures: set[tuple[str, str, str]] = set()

    def emit_step(step: dict):
        emit_stream_event(
            oid,
            conv_id,
            "trace_step",
            {"messageId": message_code, "step": step},
        )
        if events is not None and isinstance(step, dict):
            step_id = str(step.get("id") or "")
            status = str(step.get("status") or "")
            label = str(step.get("summary") or step.get("title") or "正在推理")[:300]
            sig = (step_id, status, label)
            if sig not in seen_signatures:
                seen_signatures.add(sig)
                try:
                    events.put_nowait(("trace_step", label, dict(step)))
                except Exception:
                    pass

    return emit_step


def clear_preview(row):
    if isinstance(row.execution, dict) and "_answerPreview" in row.execution:
        row.execution = {key: value for key, value in row.execution.items() if key != "_answerPreview"}


def clear_correction(row):
    if isinstance(row.execution, dict) and "_correctionContext" in row.execution:
        row.execution = {key: value for key, value in row.execution.items() if key != "_correctionContext"}


async def deliver(session, user, row, emit):
    payload = await prepare(session, user, row)
    correction_ctx = _correction_context(row)
    session.info["assistant_progress"] = emit
    if row.channel == "qa":
        from app.modules.qa.workbench_router import DispatchIn
        from app.modules.qa.workbench_service import dispatch
        if "_thinkingEnabled" in row.execution:
            payload = {**payload, "thinkingEnabled": row.execution["_thinkingEnabled"]}
        if correction_ctx:
            payload = {**payload, "correctionContext": correction_ctx}
        emit("understanding", "正在理解问题并选择本体能力")
        reply = await dispatch(session, user, ViewContext(), DispatchIn.model_validate(payload))
        return {"sessionId": reply["sessionId"], "turnId": reply["turn"]["id"],
                "taskId": reply["task"]["id"] if reply.get("task") else None}
    from app.modules.auto_ontology.conversations import MessageIn, send
    if correction_ctx:
        payload = {**payload, "correctionContext": correction_ctx}
    emit("understanding", "正在理解构建要求")
    reply = await send(row.conversation_id, MessageIn.model_validate(payload), session, user)
    if reply.get("replyError"):
        return {"conversationId": row.conversation_id, "replyError": reply["replyError"]}
    return {"conversationId": row.conversation_id, "planId": reply["plan"]["id"] if reply.get("plan") else None}


async def process(oid, code):
    from app.modules.qa.delivery_lease import LeaseLost, delivery_session

    async with delivery_session(oid, code) as session:
        if session is None:
            return
        try:
            row = await session.scalar(select(AssistantMessage).where(AssistantMessage.code == code).with_for_update().execution_options(populate_existing=True))
            if row is None:
                return
            preceding = select(AssistantMessage.id).where(
                AssistantMessage.created_by == row.created_by, AssistantMessage.channel == row.channel,
                AssistantMessage.conversation_id == row.conversation_id, AssistantMessage.id < row.id,
                AssistantMessage.state.in_(queue.ACTIVE))
            if row.channel == "qa":
                preceding = preceding.where(AssistantMessage.state != "failed",
                    AssistantMessage.result["turnId"].as_string().is_(None),
                    AssistantMessage.tenant_id.is_not_distinct_from(row.tenant_id),
                    AssistantMessage.data_purpose.is_not_distinct_from(row.data_purpose))
            earlier = await session.scalar(preceding.limit(1))
            from app.modules.qa import wakeup
            if row.state not in ("queued", "running", "waiting"):
                if row.state == "cancelled":
                    wakeup.clear_cancel(code)
                return
            session.info["data_purpose"] = row.data_purpose
            user = await resolve_user(session, row.created_by, row.tenant_id)
            session.info["governance_user"] = user
            try:
                await queue.conversation(session, user, row.channel, row.conversation_id)
            except NotFound:
                row.state, row.error, row.finished_at = "cancelled", "原会话已删除，队列已停止", now()
                queue.progress(session, row, "cancelled", row.error)
                await session.commit()
                return
            if earlier:
                if row.error != "正在等待前一条消息结束":
                    row.state, row.error = "waiting", "正在等待前一条消息结束"
                    queue.progress(session, row, "waiting", row.error)
                    await session.commit()
                return
            notify_conversation = wakeup.notify_conversation

            conv_id = row.conversation_id
            reason = await wait_reason(session, user, row)
            if reason and reason.startswith("__TERMINAL_FAILED__:"):
                err_text = reason.removeprefix("__TERMINAL_FAILED__:")
                row.state, row.error, row.finished_at = "failed", err_text[:300], now()
                queue.progress(session, row, "failed", row.error)
                await session.commit()
                notify_conversation(oid, conv_id)
                return
            if reason:
                if row.error != reason:
                    row.state, row.error = "waiting", reason
                    queue.progress(session, row, "waiting", reason)
                await session.commit()
                notify_conversation(oid, conv_id)
                return

            def _is_cancel_requested(target) -> bool:
                return bool(
                    target is None
                    or target.state == "cancelled"
                    or (isinstance(target.execution, dict) and target.execution.get("_cancelRequested"))
                )

            async def _persist_cancelled(target_session) -> None:
                cur = await target_session.scalar(
                    select(AssistantMessage)
                    .where(AssistantMessage.code == code)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if cur is not None:
                    already_cancelled = cur.state == "cancelled"
                    clear_preview(cur)
                    cur.state = "cancelled"
                    cur.finished_at = cur.finished_at or now()
                    prev_exec = dict(cur.execution) if isinstance(cur.execution, dict) else {}
                    prev_exec.pop("_answerPreview", None)
                    prev_exec["_cancelRequested"] = True
                    cur.execution = prev_exec
                    if not already_cancelled:
                        queue.progress(target_session, cur, "cancelled", "已取消执行")
                    await target_session.commit()

            async def _finalize_cancelled() -> None:
                try:
                    await session.rollback()
                    await _persist_cancelled(session)
                except Exception:
                    try:
                        async with scoped_sessions(oid, worker=False)() as fresh_sess:
                            await _persist_cancelled(fresh_sess)
                    except Exception:
                        log.warning("Failed to persist cancelled state for %s", code)
                queue.pop_correction_context(code)
                wakeup.emit_stream_event(oid, conv_id, "cancelled", {"messageId": code})
                notify_conversation(oid, conv_id)

            if wakeup.is_cancelled(code) or _is_cancel_requested(row):
                await _finalize_cancelled()
                wakeup.clear_cancel(code)
                return
            if row.result:
                row.state, row.error, row.finished_at = "completed", None, now()
                queue.progress(session, row, "completed", "消息已处理，继续下一条消息")
                await session.commit()
                notify_conversation(oid, conv_id)
                return
            row.state, row.error, row.started_at = "running", None, row.started_at or now()
            clear_preview(row)
            queue.progress(session, row, "started", "开始处理这条消息")
            await session.commit()
            notify_conversation(oid, conv_id)
            events = asyncio.Queue()
            writer = asyncio.create_task(write_progress(oid, row.id, events, conv_id))
            try:
                if row.channel in ("qa", "build"):
                    scope = await queue.preview_scope(session, user)
                    session.info["assistant_text_delta"] = text_preview_callback(
                        scope, events, oid=oid, conv_id=conv_id, message_code=code
                    )
                    session.info["assistant_reasoning_delta"] = reasoning_stream_callback(oid, conv_id, code)
                    session.info["assistant_trace_step"] = trace_step_callback(oid, conv_id, code, events=events)

                # Re-check cooperative cancel and persisted DB state right before calling deliver(...).
                pre_row = (
                    await session.execute(
                        select(AssistantMessage.state, AssistantMessage.execution).where(AssistantMessage.id == row.id)
                    )
                ).one_or_none()
                pre_db_cancelled = bool(
                    pre_row is None
                    or pre_row[0] == "cancelled"
                    or (isinstance(pre_row[1], dict) and pre_row[1].get("_cancelRequested"))
                )
                if wakeup.is_cancelled(code) or row.state == "cancelled" or pre_db_cancelled:
                    await _finalize_cancelled()
                    return

                cancel_ev = wakeup.get_cancel_event(code)
                deliver_task = asyncio.create_task(
                    deliver(
                        session,
                        user,
                        row,
                        lambda kind, label, detail=None: events.put_nowait((kind, label, detail)),
                    )
                )
                cancel_wait = asyncio.create_task(cancel_ev.wait())
                try:
                    done, _ = await asyncio.wait(
                        {deliver_task, cancel_wait},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if cancel_wait in done:
                        if not deliver_task.done():
                            deliver_task.cancel()
                            try:
                                await deliver_task
                            except asyncio.CancelledError:
                                pass
                            except Exception:
                                log.warning("Cancelled assistant delivery unwind interrupted (%s)", code)
                        elif not deliver_task.cancelled():
                            deliver_task.exception()
                        await _finalize_cancelled()
                        return
                    cancel_wait.cancel()
                    try:
                        await cancel_wait
                    except asyncio.CancelledError:
                        pass
                    if wakeup.is_cancelled(code):
                        if not deliver_task.cancelled():
                            deliver_task.exception()
                        await _finalize_cancelled()
                        return
                    result = deliver_task.result()
                finally:
                    for task in (deliver_task, cancel_wait):
                        if not task.done():
                            task.cancel()
                            try:
                                await task
                            except BaseException:
                                pass

                # Lock and reload persisted state BEFORE updating row.state so a cancelled message
                # is NEVER resurrected to completed/waiting (while preserving uncommitted reply if active).
                row = await session.scalar(
                    select(AssistantMessage)
                    .where(AssistantMessage.code == code)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if wakeup.is_cancelled(code) or _is_cancel_requested(row):
                    await _finalize_cancelled()
                    return

                clear_preview(row)
                row.result, row.error = result, None
                row.state = "failed" if result.get("replyError") else "waiting" if result.get("taskId") else "completed"
                if result.get("replyError"):
                    row.error = result["replyError"]["message"]
                else:
                    clear_correction(row)
                row.finished_at = now() if row.state == "completed" else None
                await session.commit()
                if row.state != "failed":
                    queue.pop_correction_context(code)
                wakeup.emit_stream_event(oid, conv_id, "refresh", {})
            except BaseException:
                # Release any queue-row lock before the preview writer finishes its separate transaction.
                try:
                    await session.rollback()
                except Exception:
                    pass
                raise
            finally:
                session.info.pop("assistant_text_delta", None)
                session.info.pop("assistant_reasoning_delta", None)
                session.info.pop("assistant_trace_step", None)
                events.put_nowait(None)
                await writer
                wakeup.clear_cancel(code)
            queue.progress(session, row, row.state, row.error or ("已回答" if row.state == "completed" else "已启动目标，等待目标完成"))
            await session.commit()
            notify_conversation(oid, conv_id)
        except (asyncio.CancelledError, LeaseLost):
            raise
        except Exception as error:
            await session.rollback()
            from app.modules.auto_ontology.build_jobs import safe_error
            from app.modules.qa.wakeup import notify_conversation
            row = await session.scalar(select(AssistantMessage).where(AssistantMessage.code == code).execution_options(populate_existing=True))
            if (
                row
                and row.state not in ("completed", "cancelled")
                and not (isinstance(row.execution, dict) and row.execution.get("_cancelRequested"))
            ):
                clear_preview(row)
                row.state, row.error = "failed", safe_error(error)["message"]
                queue.progress(session, row, "failed", row.error)
                await session.commit()
                notify_conversation(oid, row.conversation_id)
            log.warning("Assistant message interrupted (%s)", type(error).__name__)


async def loop():
    from app.modules.qa.wakeup import wait_queue

    positions = {}
    while True:
        try:
            async with get_sessionmaker()() as session:
                installed = await queue.ready(session)
            if installed:
                for oid in await workspace_ids(include_paused=True):
                    try:
                        async with scoped_sessions(oid, worker=False)() as session:
                            cursor = positions.get(oid, 0)
                            rows = list(await session.execute(select(AssistantMessage.id, AssistantMessage.code).where(
                                AssistantMessage.state.in_(("queued", "running", "waiting")), AssistantMessage.id > cursor)
                                .order_by(AssistantMessage.id).limit(20)))
                            if not rows and cursor > 0:
                                rows = list(await session.execute(select(AssistantMessage.id, AssistantMessage.code).where(
                                    AssistantMessage.state.in_(("queued", "running", "waiting")))
                                    .order_by(AssistantMessage.id).limit(20)))
                            positions[oid] = rows[-1][0] if rows else 0
                            codes = [code for _, code in rows]
                        from app.core.config import get_settings
                        concurrency = max(2, min(get_settings().assistant_queue_concurrency, 16))
                        for start in range(0, len(codes), concurrency):
                            results = await asyncio.gather(*(process(oid, code) for code in codes[start:start + concurrency]), return_exceptions=True)
                            for result in results:
                                if isinstance(result, BaseException):
                                    detail = str(result).splitlines()[0][:240]
                                    if _CREDENTIAL_PREFIX.search(detail):
                                        detail = "<redacted>"
                                    log.warning("Assistant queue delivery interrupted (%s): %s", type(result).__name__, detail)
                    except asyncio.CancelledError:
                        raise
                    except Exception as error:
                        log.warning("Assistant queue workspace %s polling skipped (%s)", oid, type(error).__name__)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("Assistant queue polling interrupted (%s)", type(error).__name__)
        await wait_queue(2.0)

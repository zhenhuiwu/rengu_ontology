"""Background delivery of queued messages, reusing canonical idempotent assistant APIs."""
import asyncio
import logging
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.auth import resolve_user
from app.common.context import ViewContext
from app.core.clock import now
from app.core.errors import NotFound
from app.db.session import get_engine, get_sessionmaker
from app.jobs.scope import scoped_sessions, workspace_ids
from app.modules.qa import message_queue as queue
from app.modules.qa.queue_models import AssistantMessage

log = logging.getLogger(__name__)
FINISHED = {"completed", "cancelled"}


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
    from app.modules.qa import workbench_service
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
            queue.progress(session, row, "task_step", f"{prefix} · {label}")
            if step.state == "completed" and step.operation == "goal_plan":
                from app.modules.qa.task_service import contains_credentials
                decision = (step.result or {}).get("decision") or {}
                summary = (decision.get("plan") or {}).get("summary") if decision.get("kind") == "plan" else None
                if isinstance(summary, str) and not contains_credentials(summary):
                    queue.progress(session, row, "plan_summary", summary)
            row.result = {**row.result, "lastStepId": f"{step.id}:{step.state}"}
        state = task.state
    else:
        current = await workbench_service.detail(session, user, ViewContext(), row.conversation_id)
        task = current.get("activeTask")
        state = task.get("state") if task else None
    if state is None or state in FINISHED:
        return None
    return {"waiting_input": "等待你补充信息或批准方案", "waiting_confirmation": "等待审批",
            "queued": "当前目标等待后台处理", "running": "当前目标正在处理",
            "waiting_action": "等待执行或外部结果", "paused": "当前任务已暂停",
            "unknown": "原操作结果未知，等待核对", "failed": "当前任务失败，请处理或取消原任务后继续",
            "blocked": "当前任务需要处理，队列已等待", "budget_exhausted": "当前任务预算已用尽，等待处理"}.get(state, "当前目标仍在推进，完成后继续队列")


async def prepare(session, user, row):
    if row.execution and "_retryId" not in row.execution and not row.execution.get("_refreshContext"):
        return {key: value for key, value in row.execution.items() if not key.startswith("_")}
    if row.channel == "qa":
        from app.modules.qa.workbench_service import detail
        current = await detail(session, user, ViewContext(), row.conversation_id)
        task = current.get("activeTask")
        body = {"sessionId": row.conversation_id, "message": row.message, "goalMode": row.mode,
                "clientMessageId": row.code, "expectedHead": current["head"]}
        if task:
            body.update(taskId=task["id"], expectedTaskVersion=task["version"])
    else:
        from app.modules.auto_ontology.conversations import owned, page
        current = await page(session, user, await owned(session, user, row.conversation_id))
        body = {"prompt": row.message, "requestId": row.execution.get("_retryId") or str(UUID(row.code.removeprefix("MSG-"))), "version": current["version"]}
        if current.get("plan"):
            body.update(planId=current["plan"]["id"], lockVersion=current["plan"]["lockVersion"])
    row.execution = {**body, **({"_priorRequests": row.execution["_priorRequests"]} if row.execution.get("_priorRequests") else {})}
    await session.commit()
    return body


async def write_progress(oid, message_id, events):
    previous = None
    while True:
        event = await events.get()
        try:
            if event is None:
                return
            if event == previous:
                continue
            from app.modules.qa.queue_models import AssistantProgress
            from app.modules.qa.task_service import contains_credentials
            kind, label = event
            if contains_credentials(label):
                continue
            async with scoped_sessions(oid)() as session:
                session.add(AssistantProgress(message_id=message_id, kind=kind[:40], label=label[:300], at=now()))
                await session.commit()
            previous = event
        except Exception as error:
            log.warning("Assistant progress persistence interrupted (%s)", type(error).__name__)
        finally:
            events.task_done()


async def deliver(session, user, row, emit):
    payload = await prepare(session, user, row)
    session.info["assistant_progress"] = emit
    if row.channel == "qa":
        from app.modules.qa.workbench_router import DispatchIn
        from app.modules.qa.workbench_service import dispatch
        emit("understanding", "正在理解问题并选择本体能力")
        reply = await dispatch(session, user, ViewContext(), DispatchIn.model_validate(payload))
        return {"sessionId": reply["sessionId"], "turnId": reply["turn"]["id"],
                "taskId": reply["task"]["id"] if reply.get("task") else None}
    from app.modules.auto_ontology.conversations import MessageIn, send
    emit("understanding", "正在理解构建要求")
    reply = await send(row.conversation_id, MessageIn.model_validate(payload), session, user)
    if reply.get("replyError"):
        return {"conversationId": row.conversation_id, "replyError": reply["replyError"]}
    return {"conversationId": row.conversation_id, "planId": reply["plan"]["id"] if reply.get("plan") else None}


async def process(oid, code):
    # A physical connection retains this lock across the native assistants' commits.
    async with get_engine().connect() as connection:
        async with AsyncSession(bind=connection, expire_on_commit=False) as session:
            session.info["ontology_id"] = oid
            reference = await session.scalar(select(AssistantMessage).where(AssistantMessage.code == code))
            if reference is None:
                return
            lock = f"assistant.queue.{oid}.{reference.created_by}.{reference.channel}.{reference.conversation_id}"
            await session.rollback()
            acquired = None
            try:
                acquired = await connection.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:key,0))"), {"key": lock})
                await connection.rollback()
                if not acquired:
                    return
                row = await session.scalar(select(AssistantMessage).where(AssistantMessage.code == code).with_for_update().execution_options(populate_existing=True))
                earlier = await session.scalar(select(AssistantMessage.id).where(
                    AssistantMessage.created_by == row.created_by, AssistantMessage.channel == row.channel,
                    AssistantMessage.conversation_id == row.conversation_id, AssistantMessage.id < row.id,
                    AssistantMessage.state.in_(queue.ACTIVE)).limit(1))
                if row.state not in ("queued", "running", "waiting"):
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
                reason = await wait_reason(session, user, row)
                if reason:
                    if row.error != reason:
                        row.state, row.error = "waiting", reason
                        queue.progress(session, row, "waiting", reason)
                    await session.commit()
                    return
                if row.result:
                    row.state, row.error, row.finished_at = "completed", None, now()
                    queue.progress(session, row, "completed", "当前事项已完成，继续下一条消息")
                    await session.commit()
                    return
                row.state, row.error, row.started_at = "running", None, row.started_at or now()
                queue.progress(session, row, "started", "开始处理这条消息")
                await session.commit()
                events = asyncio.Queue()
                writer = asyncio.create_task(write_progress(oid, row.id, events))
                try:
                    result = await deliver(session, user, row, lambda kind, label: events.put_nowait((kind, label)))
                    row = await session.scalar(select(AssistantMessage).where(AssistantMessage.code == code).execution_options(populate_existing=True))
                    row.result, row.error = result, None
                    row.state = "failed" if result.get("replyError") else "waiting" if result.get("taskId") else "completed"
                    if result.get("replyError"):
                        row.error = result["replyError"]["message"]
                    row.finished_at = now() if row.state == "completed" else None
                    await session.commit()
                finally:
                    events.put_nowait(None)
                    await writer
                queue.progress(session, row, row.state, row.error or ("已回答" if row.state == "completed" else "已启动目标，等待目标完成"))
                await session.commit()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                await session.rollback()
                from app.modules.auto_ontology.build_jobs import safe_error
                row = await session.scalar(select(AssistantMessage).where(AssistantMessage.code == code).execution_options(populate_existing=True))
                if row and row.state not in ("completed", "cancelled"):
                    row.state, row.error = "failed", safe_error(error)["message"]
                    queue.progress(session, row, "failed", row.error)
                    await session.commit()
                log.warning("Assistant message interrupted (%s)", type(error).__name__)
            finally:
                await session.rollback()
                if acquired is not False:
                    await connection.execute(text("SELECT pg_advisory_unlock(hashtextextended(:key,0))"), {"key": lock})
                    await connection.commit()


async def loop():
    positions = {}
    while True:
        try:
            async with get_sessionmaker()() as session:
                installed = await queue.ready(session)
            if installed:
                for oid in await workspace_ids(include_paused=True):
                    async with scoped_sessions(oid)() as session:
                        rows = list(await session.execute(select(AssistantMessage.id, AssistantMessage.code).where(
                            AssistantMessage.state.in_(("queued", "running", "waiting")), AssistantMessage.id > positions.get(oid, 0))
                            .order_by(AssistantMessage.id).limit(20)))
                        positions[oid] = rows[-1][0] if rows else 0
                        codes = [code for _, code in rows]
                    for start in range(0, len(codes), 2):
                        results = await asyncio.gather(*(process(oid, code) for code in codes[start:start + 2]), return_exceptions=True)
                        for result in results:
                            if isinstance(result, BaseException):
                                log.warning("Assistant queue delivery interrupted (%s)", type(result).__name__)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("Assistant queue polling interrupted (%s)", type(error).__name__)
        await asyncio.sleep(2)

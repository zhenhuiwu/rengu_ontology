"""Independent bounded task worker; actions require persisted human confirmation and original runs."""

import argparse
import asyncio
import logging
from contextlib import suppress
from pathlib import Path

if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[3] / ".env", override=False)

from sqlalchemy import and_, or_, select

from app.common.auth import resolve_user
from app.common.ontology import WorkspaceInactive
from app.core.errors import AppError
from app.db import models as _models  # noqa: F401
from app.jobs.scope import scoped_sessions, workspace_ids
from app.jobs.observability import process_lifespan
from app.modules.qa.task_health import legacy_office_tasks, queue_tag
from app.modules.qa import task_service as service
from app.modules.qa.task_models import QaTask, QaTaskStep
from app.modules.qa.thinking import use_thinking_preference

log = logging.getLogger(__name__)
QUALITY_LEASE_INTERVAL = 30


async def quality_work_with_lease(work, ontology_id, operation):
    async def heartbeat():
        while True:
            await asyncio.sleep(QUALITY_LEASE_INTERVAL)
            if not await service.renew_quality_lease(work["id"], ontology_id, work["token"]):
                raise AppError("任务已停止或领取权已变化，停止原读取", code="QA_TASK_LEASE_LOST", status_code=409)

    reader = asyncio.create_task(operation)
    keeper = asyncio.create_task(heartbeat())
    try:
        done, _ = await asyncio.wait((reader, keeper), return_when=asyncio.FIRST_COMPLETED)
        if keeper in done:
            await keeper
        return await reader
    finally:
        reader.cancel()
        keeper.cancel()
        await asyncio.gather(reader, keeper, return_exceptions=True)


async def execute_action(work, ontology_id, reserve_read, reserve_tool):
    from app.modules.qa import task_actions

    async with service.sessions(ontology_id, worker=True) as session:
        row = await session.scalar(select(QaTask).where(QaTask.code == work["id"]))
        user = await service.actor(session, row)
        step = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == row.id, QaTaskStep.kind == work["step"])
        )
        proposal = (step.result or {}).get("proposal")
        if not proposal:
            raise AppError("原动作提案缺失，停止派发", code="QA_TASK_CONFIRMATION_CHANGED", status_code=409)
        if not (step.result or {}).get("runId"):
            staged = await task_actions.stage_action(
                session, user, row, step, proposal, reserve_read=reserve_read, reserve_tool=reserve_tool
            )
            await session.refresh(row, with_for_update=True)
            if not service.leased(row, work["token"]):
                raise AppError(
                    "暂存期间任务已停止，不提交新的动作运行", code="QA_TASK_LEASE_LOST", status_code=409
                )
            step.result = {**(step.result or {}), **staged, "proposal": proposal}
            await session.flush()
    # Run identity and the exact user authorization are committed before any confirm/dispatch.
    await reserve_tool()
    async with service.sessions(ontology_id, worker=True) as session:
        row = await session.scalar(select(QaTask).where(QaTask.code == work["id"]))
        user = await service.actor(session, row)
        step = await session.scalar(
            select(QaTaskStep).where(QaTaskStep.task_id == row.id, QaTaskStep.kind == work["step"])
        )
        proposal = (step.result or {})["proposal"]
        receipt = await task_actions.confirm_action(
            session, user, row, step, proposal, reserve_read=reserve_read, reserve_tool=reserve_tool
        )
        return {**(step.result or {}), **receipt, "proposal": proposal}


async def goal_work(session, user, work, reserve_read):
    from app.modules.qa import task_agent, task_tools

    row = await session.scalar(select(QaTask).where(QaTask.code == work["id"]))

    async def reserve_model():
        await service.reserve_operation(work["id"], user.ontology_id, work["token"], "model")

    async def reserve_tool():
        await service.reserve_operation(work["id"], user.ontology_id, work["token"], "tool")

    operation = work["operation"]
    if (row.context or {}).get("goalRuntime"):
        from app.modules.qa.goal_read_window import GoalWindowFull
        from app.modules.qa.goal_runtime import work as runtime_work

        started = False

        async def finish_checkpoint(reserve):
            nonlocal started
            while True:
                try:
                    await reserve()
                    started = True
                    return
                except GoalWindowFull as error:
                    if not started:
                        raise  # The worker will release the lease and defer the untouched checkpoint.
                    # A started read-only checkpoint may need more than a full window of reads.
                    await asyncio.sleep(max(0.01, (error.retry_at - service.now()).total_seconds()))

        async def runtime_read():
            await finish_checkpoint(reserve_read)

        async def runtime_model():
            await finish_checkpoint(reserve_model)

        return await runtime_work(session, user, row, work, runtime_read, runtime_model)
    records = await service.steps(session, row.id)
    step = next(item for item in records if item.kind == work["step"])
    if (row.context or {}).get("officeGoal"):
        from app.modules.office.agent import work as office_work

        return await office_work(session, user, row, work, reserve_read, reserve_model, reserve_tool)
    if (row.context or {}).get("qualityGoal") and operation not in ("inspect_relation", "quality_report", "plan"):
        raise AppError("数据质量任务不能派发业务操作", code="QA_TASK_TOOL_INVALID", status_code=409)
    if operation == "plan":
        return await task_agent.plan(
            session, row, records, reserve_model, mode=(work["params"] or {}).get("mode"), user=user
        )
    if operation == "quality_report":
        from app.modules.qa import quality_goals

        return await quality_goals.report(session, user, row, records, reserve_model)
    await reserve_tool()
    if operation in ("search_resources", "read_definition"):
        from app.modules.qa import resource_discovery

        params = work["params"]
        if operation == "search_resources":
            return resource_discovery.search(row.contract, params["query"],
                                             section=params.get("section"), offset=params.get("offset", 0))
        return resource_discovery.read(row.contract, params["section"], params["resourceId"],
                                       path=params.get("path", []), offset=params.get("offset", 0))
    if operation in ("inspect_relation", "read_objects"):
        if operation == "inspect_relation" and (row.context or {}).get("qualityGoal"):
            return await task_tools.inspect_relation(session, user, work["params"], reserve_read, aggregate=True)
        tool = task_tools.inspect_relation if operation == "inspect_relation" else task_tools.read_objects
        return (
            await tool(session, user, work["params"], reserve_read, row_limit=200)
            if operation == "read_objects"
            else await tool(session, user, work["params"], reserve_read)
        )
    from app.modules.qa import task_actions

    if operation == "propose_action":
        session.info["task_reserve_read"] = reserve_read
        session.info["task_reserve_tool"] = reserve_tool
        proposal = await task_actions.prepare_action(session, user, row, step, work["params"])
        return {"proposal": proposal}
    if operation == "execute_action":
        return await execute_action(work, user.ontology_id, reserve_read, reserve_tool)
    original = next(
        (item for item in records if item.kind == (row.context or {}).get("activeActionStep")), None
    )
    if original is None or not (original.result or {}).get("runId"):
        raise AppError("没有原动作回执可供查询或核验", code="QA_TASK_ACTION_MISSING", status_code=409)
    proposal = (original.result or {}).get("proposal")
    if operation == "query_action":
        return await task_actions.query_action(
            session, user, row, original, proposal, reserve_read=reserve_read, reserve_tool=reserve_tool
        )
    if operation == "verify_goal":
        return await task_actions.verify_goal(
            session, user, row, original, proposal, reserve_read, reserve_tool=reserve_tool
        )
    raise AppError("任务工具不受支持，未派发", code="QA_TASK_DECISION_INVALID", status_code=422)


async def drive(code, ontology_id, *, read_only=False):
    work = await service.claim(code, ontology_id, read_only=read_only)
    if work is None:
        return False
    conversation_id = work.get("conversationId")
    try:
        from sqlalchemy import select as _select
        from app.modules.qa.task_checks import inspect_relation
        from app.modules.qa.task_models import QaTask

        async with scoped_sessions(ontology_id)() as session:
            if not conversation_id:
                task_ctx = await session.scalar(_select(QaTask.context).where(QaTask.code == code))
                if isinstance(task_ctx, dict):
                    conversation_id = task_ctx.get("conversationId")
            user = await resolve_user(session, work["owner"], work["tenant"])
            service.human(user)
            session.info["data_purpose"] = work["purpose"]
            session.info["governance_user"] = user

            async def reserve():
                await service.reserve_read(code, ontology_id, work["token"])

            remaining = (work["expiresAt"] - service.now()).total_seconds()
            async with asyncio.timeout(max(0, remaining)):
                if work.get("taskType") == "goal-agent-v1":
                    with use_thinking_preference(work.get("thinkingEnabled")):
                        operation = goal_work(session, user, work, reserve)
                        if work.get("qualityGoal") or work.get("officeGoal") or work.get("goalRuntime"):
                            result = await quality_work_with_lease(work, ontology_id, operation)
                        else:
                            result = await operation
                else:
                    result = await inspect_relation(
                        session, user, work["contract"], work["step"], reserve, row_limit=200
                    )
    except asyncio.CancelledError:
        raise  # The persisted lease/checkpoint, not a new create request, owns recovery.
    except WorkspaceInactive:
        await service.finish(
            code,
            ontology_id,
            work,
            error=AppError("当前本体后台任务已暂停，未继续读取", code="WORKSPACE_PAUSED", status_code=409),
        )
    except TimeoutError:
        await service.finish(
            code,
            ontology_id,
            work,
            error=AppError(f"任务已超过{work.get('durationMinutes', 15)}分钟期限", code="QA_TASK_BUDGET_EXHAUSTED", status_code=409),
        )
    except AppError as error:
        await service.finish(code, ontology_id, work, error=error)
    except Exception as error:
        import traceback
        frames=traceback.extract_tb(error.__traceback__)
        log.error("Read task %s interrupted (%s, sqlstate=%s, frames=%s)",code,type(error).__name__,
            getattr(getattr(error,"orig",None),"sqlstate",None),
            " > ".join(f"{frame.filename.rsplit(chr(92),1)[-1]}:{frame.lineno}:{frame.name}" for frame in frames if "app" in frame.filename))
        await service.finish(
            code,
            ontology_id,
            work,
            error=AppError(
                "本次处理未完成，请查看任务进展后继续", code="QA_TASK_READ_FAILED", status_code=500
            ),
        )
    else:
        await service.finish(code, ontology_id, work, result=result)
    from app.modules.qa.wakeup import notify_queue, notify_task

    notify_task(ontology_id)
    notify_queue(ontology_id, conversation_id)
    return True


async def maintain_workspace(ontology_id):
    from app.modules.semantics.maintenance import sweep as maintain_facts
    async with scoped_sessions(ontology_id)() as session:
        result = await maintain_facts(session)
        await session.commit()
        return result


async def maintenance_loop(ontology_id=None):
    while True:
        try:
            ids = [ontology_id] if ontology_id is not None else await workspace_ids()
            for oid in ids:
                try:
                    await maintain_workspace(oid)
                except WorkspaceInactive:
                    continue
                except Exception as error:
                    log.error("Fact maintenance interrupted for ontology %s (%s)", oid, type(error).__name__)
        except Exception as error:
            log.error("Fact maintenance scan interrupted (%s)", type(error).__name__)
        await asyncio.sleep(2)


async def sweep(
    *,
    ontology_id=None,
    read_only=False,
    queue="all",
    concurrency=1,
    include_maintenance=True,
    include_events=None,
    after_by_ontology=None,
):
    if read_only and ontology_id is None:
        raise ValueError("只读 worker 必须显式指定本体")
    if type(concurrency) is not int or not 1 <= concurrency <= 20:
        raise ValueError("目标消费者并发数须为1至20")
    scoped = ontology_id is not None
    run_events = include_maintenance if include_events is None else bool(include_events)
    processed = 0
    ontology_ids = [ontology_id] if ontology_id is not None else await workspace_ids()
    if after_by_ontology is not None:
        for oid in set(after_by_ontology) - set(ontology_ids):
            after_by_ontology.pop(oid, None)
    for ontology_id in ontology_ids:
        try:
            if not read_only and run_events and queue in ("all", "office", "business"):
                from app.modules.qa.goal_events import discover as discover_goals
                async with scoped_sessions(ontology_id)() as session:
                    await discover_goals(session)
                    await session.commit()
            if not read_only and include_maintenance:
                try:
                    await maintain_workspace(ontology_id)
                except WorkspaceInactive:
                    raise
                except Exception as error:
                    log.error("Fact maintenance interrupted for ontology %s (%s)", ontology_id, type(error).__name__)
                from app.modules.qa.quality_triggers import discover
                if queue not in ("office", "business"):
                    try:
                        async with scoped_sessions(ontology_id)() as session:
                            await discover(session)
                            await session.commit()
                    except WorkspaceInactive:
                        raise
                    except Exception as error:
                        log.error("Quality trigger scan interrupted for ontology %s (%s)", ontology_id, type(error).__name__)
            last_id = after_by_ontology.get(ontology_id) if after_by_ontology is not None else None
            handled, wrapped = 0, False
            while handled < 20:
                async with scoped_sessions(ontology_id)() as session:
                    candidates = list(
                        await session.execute(
                            select(QaTask.id, QaTask.code)
                            .where(
                                QaTask.id > last_id if last_id is not None else True,
                                QaTask.context["qualityGoal"].as_string().is_not(None) if queue == "quality" else True,
                                legacy_office_tasks() if queue == "office" else True,
                                QaTask.context["goalRuntime"].as_string().is_not(None) if queue == "business" else True,
                                or_(
                                    QaTask.state == "queued",
                                    and_(QaTask.state == "running", QaTask.lease_until <= service.now()),
                                    and_(QaTask.state == "waiting_action",QaTask.context["goalRuntime"].as_string().is_not(None),
                                         QaTask.next_wake_at <= service.now()),
                                ),
                            )
                            .order_by(QaTask.id)
                            .limit(20)
                        )
                    )
                if not candidates and last_id is not None and not wrapped:
                    last_id, wrapped = None, True
                    continue
                offset = 0
                while offset < len(candidates):
                    batch = candidates[offset:offset + min(concurrency, 20 - handled)]
                    last_id = batch[-1][0]
                    results = await asyncio.gather(*(drive(code, ontology_id, read_only=read_only) for _, code in batch),
                                                   return_exceptions=True)
                    failures = []
                    for (_, code), result in zip(batch, results):
                        if isinstance(result, asyncio.CancelledError):
                            raise result
                        if isinstance(result, BaseException):
                            import traceback
                            frames = traceback.extract_tb(result.__traceback__)
                            frame_text = " > ".join(
                                f"{frame.filename.rsplit('/', 1)[-1].rsplit(chr(92), 1)[-1]}:{frame.lineno}:{frame.name}"
                                for frame in frames
                                if "app" in frame.filename
                            )
                            log.error(
                                "Task %s interrupted (%s, frames=%s); original lease remains recoverable",
                                code,
                                type(result).__name__,
                                frame_text,
                            )
                            failures.append(result)
                        else:
                            handled += int(result)
                    if failures and scoped:
                        raise failures[0]
                    offset += len(batch)
                    if after_by_ontology is not None:
                        after_by_ontology[ontology_id] = last_id
                    if handled == 20:
                        break
                # Skip refused action candidates without starving later read tasks.
                if not read_only or len(candidates) < 20:
                    break
            processed += handled
        except WorkspaceInactive:
            continue
        except Exception as error:
            log.error("Task scan for ontology %s interrupted (%s)", ontology_id, type(error).__name__)
            if scoped:
                raise
    return processed


async def main(once=False, *, ontology_id=None, read_only=False, queue="all"):
    from app.db.session import dispose_engine
    from app.core.config import get_settings

    settings = get_settings()
    concurrency = min(settings.goal_worker_concurrency, max(1, (settings.db_pool_size - 2) // 2))
    background_facts = not once and not read_only and settings.db_pool_size >= 4
    facts_worker = None
    after_by_ontology = {}
    try:
        async with process_lifespan("worker", queues=[queue_tag(ontology_id, queue, read_only)], concurrency=concurrency):
            if background_facts:
                facts_worker = asyncio.create_task(maintenance_loop(ontology_id))
            while True:
                handled = 0
                try:
                    handled = await sweep(ontology_id=ontology_id, read_only=read_only, queue=queue,
                                concurrency=concurrency, include_maintenance=not background_facts,
                                include_events=True,
                                after_by_ontology=after_by_ontology)
                except Exception as error:
                    if once:
                        raise
                    log.error(
                        "Task worker sweep interrupted (%s); persisted tasks remain recoverable",
                        type(error).__name__,
                    )
                if once:
                    return
                if handled > 0:
                    await asyncio.sleep(0)
                else:
                    from app.modules.qa.wakeup import wait_task

                    await wait_task(2.0)
    finally:
        if facts_worker is not None:
            facts_worker.cancel()
            with suppress(asyncio.CancelledError):
                await facts_worker
        await dispose_engine()


def options(argv=None):
    parser = argparse.ArgumentParser(
        description="继续已提交核查/AI目标；动作仅按持久人工确认和原运行推进，暂停本体不派发"
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--ontology", type=int, help="仅处理指定本体，不枚举其他本体")
    parser.add_argument("--read-only", action="store_true", help="仅领取无动作授权的只读任务和步骤")
    parser.add_argument("--queue", choices=("all", "quality", "office", "business"), default="all", help="按任务类别隔离消费")
    args = parser.parse_args(argv)
    if args.ontology is not None and args.ontology <= 0:
        parser.error("--ontology 必须为正整数")
    if args.read_only and args.ontology is None:
        parser.error("--read-only 必须同时显式指定 --ontology")
    return args


if __name__ == "__main__":
    from app.core.config import get_settings
    from app.core.logging import setup_logging

    setup_logging(get_settings().log_level)
    args = options()
    asyncio.run(main(args.once, ontology_id=args.ontology, read_only=args.read_only, queue=args.queue))

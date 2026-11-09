"""在请求的asyncpg事务中原子入队；复用Procrastinate 3.10自带的版本化SQL函数。"""

import json

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.ontology import require_ontology_id
from app.core.errors import AppError

QUEUE = "qa-eval"
TASK = "qa.eval.run"
LOCK = "qa.eval.global"


async def defer(session: AsyncSession, run_code: str, *_unused, selected_only: bool = False) -> int:
    """借用同一请求连接；run、审计和queue job一起提交或回滚，无派发间隙。"""
    ontology_id = require_ontology_id(session)
    try:
        job_id = int(
            await session.scalar(
                text("""
            SELECT unnest(procrastinate_defer_jobs_v1(ARRAY[
                ROW(:queue, :task, 0, :lock, :queue_lock, CAST(:args AS jsonb), NULL)
                ::procrastinate_job_to_defer_v1
            ]))
        """),
                {
                    "queue": QUEUE,
                    "task": TASK,
                    "lock": f"{LOCK}.{ontology_id}",
                    "queue_lock": f"qa.eval.{ontology_id}.{run_code}",
                    "args": json.dumps({"run_code": run_code, "ontology_id": ontology_id}),
                },
            )
        )
        if selected_only:
            await session.execute(text("UPDATE procrastinate_jobs SET queue_name=:queue WHERE id=:id AND status='todo'"),
                                  {"id": job_id, "queue": selected_queue(ontology_id, job_id)})
        return job_id
    except DBAPIError as exc:
        raise AppError(
            "评测队列不可用，请先部署Procrastinate队列schema",
            code="QA_EVAL_QUEUE_UNAVAILABLE",
            status_code=503,
        ) from exc


async def fail_interrupted(session: AsyncSession, job_id: int) -> None:
    """只有确认无人持有运行锁后才能调用，解除孤儿doing job的全局队列锁。"""
    await session.execute(text("SELECT procrastinate_finish_job_v1(:id, 'failed', false)"), {"id": job_id})


def selected_queue(ontology_id: int, job_id: int) -> str:
    return f"{QUEUE}.selected.{ontology_id}.{job_id}"


async def original_job_state(session: AsyncSession, run_code: str, job_id: int) -> str:
    oid = require_ontology_id(session)
    state = await session.scalar(text("""
        SELECT status::text FROM procrastinate_jobs WHERE id=:id AND task_name=:task
          AND args=CAST(:args AS jsonb) AND lock=:lock AND queueing_lock=:queue_lock FOR UPDATE
    """), {"id": job_id, "task": TASK, "args": json.dumps({"run_code": run_code, "ontology_id": oid}),
           "lock": f"{LOCK}.{oid}", "queue_lock": f"qa.eval.{oid}.{run_code}"})
    if state is None:
        raise AppError("原任务归属无法确认", code="QA_EVAL_SELECTION_INVALID", status_code=409)
    return state


async def cancel_pending(session: AsyncSession, run_code: str, job_id: int) -> None:
    if await original_job_state(session, run_code, job_id) == "todo":
        await session.execute(text("SELECT procrastinate_cancel_job_v1(:id, false, false)"), {"id": job_id})


async def isolate_selected(session: AsyncSession, run_code: str, job_id: int) -> str:
    """Move only the verified original todo row, preserving its identity and official receipt."""
    from app.db.dialects import get_adapter
    from app.modules.qa.models import QaEvalRun, RunStatus

    oid = require_ontology_id(session)
    queue = selected_queue(oid, job_id)
    if not await get_adapter(session).try_xact_lock(session, f"qa.eval_run.{oid}.{run_code}"):
        raise AppError("选定评测仍有执行器持锁", code="QA_EVAL_BUSY", status_code=409)
    run = await session.scalar(select(QaEvalRun).where(QaEvalRun.code == run_code).with_for_update())
    if run is None or run.ontology_id != oid or run.queue_job_id != job_id or run.status != RunStatus.queued:
        raise AppError("运行、本体及原队列任务不匹配或非待运行", code="QA_EVAL_SELECTION_INVALID", status_code=409)
    values = {"id": job_id, "task": TASK, "args": json.dumps({"run_code": run_code, "ontology_id": oid}),
              "lock": f"{LOCK}.{oid}", "queue_lock": f"qa.eval.{oid}.{run_code}", "queue": queue,
              "original_queue": QUEUE}
    moved = await session.scalar(text("""
        UPDATE procrastinate_jobs SET queue_name=:queue
        WHERE id=:id AND queue_name IN (:queue, :original_queue) AND status='todo'
          AND task_name=:task AND args=CAST(:args AS jsonb) AND lock=:lock
          AND queueing_lock=:queue_lock AND worker_id IS NULL AND abort_requested=false
          AND scheduled_at IS NULL
        RETURNING id
    """), values)
    if moved is None:
        raise AppError("原队列任务已变化、已领取或合同不符，保持原状", code="QA_EVAL_SELECTION_INVALID", status_code=409)
    other = await session.scalar(text("""
        SELECT id FROM procrastinate_jobs WHERE id<>:id AND (lock=:lock OR queue_name=:queue)
          AND status IN ('todo','doing') LIMIT 1
    """), values)
    if other is not None:
        raise AppError("同本体还有其他待办或执行中评测，拒绝选定消费", code="QA_EVAL_BUSY", status_code=409)
    return queue


async def restore_selected(session: AsyncSession, run_code: str, job_id: int) -> str:
    oid = require_ontology_id(session)
    state = await session.scalar(text("""
        UPDATE procrastinate_jobs SET queue_name=:original_queue
        WHERE id=:id AND queue_name=:queue AND task_name=:task
          AND args=CAST(:args AS jsonb) AND status<>'doing'
        RETURNING status::text
    """), {"id": job_id, "queue": selected_queue(oid, job_id), "original_queue": QUEUE,
           "task": TASK, "args": json.dumps({"run_code": run_code, "ontology_id": oid})})
    if state is None:
        raise AppError("原任务仍在执行或归属变化，保留私有队列供人工核对", code="QA_EVAL_SELECTION_UNSETTLED", status_code=409)
    return state

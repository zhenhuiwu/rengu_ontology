"""仅QA评测的专用Procrastinate worker：python -m app.modules.qa.eval.worker。

默认禁用每日模型评测，遗留 daily 待办/运行任务会阻止启动且保持原状。
启动前还须确认没有其他活跃周期 worker，以免检查后再次并发入队 daily。
"""

import argparse
import asyncio
import sys
from pathlib import Path

import procrastinate
from dotenv import load_dotenv
from sqlalchemy import or_, select, update

load_dotenv(Path(__file__).resolve().parents[4] / ".env", override=False)

from app.core.config import get_settings
from app.db import models as _models  # noqa: F401  独立进程也必须完整登记ORM关联模型。
from app.db.session import dispose_engine
from app.jobs.scope import scoped_sessions, workspace_ids
from app.jobs.recovery import ReliableApp
from app.modules.qa import eval_gen
from app.modules.qa.eval import daily, job
from app.modules.qa.eval.queue import LOCK, QUEUE, TASK, isolate_selected, restore_selected
from app.modules.qa.models import QaEvalRun, RunStatus


def build_app(*, enable_daily: bool = False, selection: tuple[int, str, int] | None = None) -> procrastinate.App:
    url = get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    worker = ReliableApp(connector=procrastinate.PsycopgConnector(conninfo=url))
    if selection is None:
        worker.task(name=TASK, queue=QUEUE, lock=LOCK)(run)
        eval_gen.register(worker, QUEUE)  # 每日按本体自动出评测题（同队列，独立锁）
        if enable_daily:
            daily.register(worker, QUEUE)
    else:
        async def selected_task(context, run_code: str, ontology_id: int):
            from app.core.errors import AppError
            if (ontology_id, run_code, context.job.id) != selection:
                raise AppError("领取任务与选定合同不符", code="QA_EVAL_SELECTION_INVALID", status_code=409)
            await run(run_code, ontology_id)
        worker.task(name=TASK, queue=QUEUE, lock=LOCK, pass_context=True)(selected_task)
    return worker


async def run(run_code: str, ontology_id: int | None = None) -> None:
    from app.common.ontology import WorkspaceInactive
    try:
        await job._background(run_code, ontology_id=ontology_id)
    except WorkspaceInactive:
        # A queued replay can be claimed just after its workspace was paused.
        try:
            async with scoped_sessions(ontology_id, worker=False)() as session, session.begin():
                await session.execute(update(QaEvalRun).where(
                    QaEvalRun.ontology_id == ontology_id, QaEvalRun.code == run_code,
                    QaEvalRun.status.in_((RunStatus.queued, RunStatus.running)),
                ).values(status=RunStatus.failed, note="工作空间后台任务已暂停，启用后可重新试跑"))
        except WorkspaceInactive:
            return  # The workspace was deleted and its run no longer exists.


async def daily_run_pending() -> bool:
    for ontology_id in await workspace_ids():
        from app.common.ontology import WorkspaceInactive
        try:
            async with scoped_sessions(ontology_id)() as session:
                if await session.scalar(
                    select(QaEvalRun.id)
                    .where(
                        QaEvalRun.status.in_((RunStatus.queued, RunStatus.running)),
                        or_(
                            QaEvalRun.execution_context["trigger"].as_string() == "daily",
                            QaEvalRun.trigger_label == "每日自动",
                        ),
                    )
                    .limit(1)
                ):
                    return True
        except WorkspaceInactive:
            continue
    return False


# 请求会话在事务开始时降到 rengu_ontology_scoped（ontology_0018）；Procrastinate schema 若在那次迁移之后才装，
# 这个角色就没有队列表 / 函数的权限，评测入队会 503。装 schema 时补授权（幂等，已装也补）。
GRANT_RUNTIME = """
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rengu_ontology_scoped') THEN
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO rengu_ontology_scoped;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO rengu_ontology_scoped;
    GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO rengu_ontology_scoped;
  END IF;
END $$;
"""

app = build_app()  # 默认只登记手动评测与自动出题；每日模型评测须显式启用。


async def run_selected(ontology_id: int, run_code: str, queue_job_id: int) -> None:
    """Official one-job consumption, with a deterministic private queue and no periodic registry."""
    from sqlalchemy.ext.asyncio import AsyncSession
    from app.common.ontology import set_ontology_scope
    from app.core.errors import AppError
    from app.db.dialects import get_adapter
    from app.db.session import get_engine
    from app.modules.versioning.sections import load_sections

    load_sections()
    worker = build_app(selection=(ontology_id, run_code, queue_job_id))
    try:
        async with get_engine().connect() as connection:
            session = AsyncSession(bind=connection, expire_on_commit=False)
            session.info["workspace_worker"] = True
            await set_ontology_scope(session, ontology_id)
            await session.rollback()
            async with session, get_adapter(session).session_lock(connection, f"qa.eval.selected.{ontology_id}.{queue_job_id}"):
                private_queue = await isolate_selected(session, run_code, queue_job_id)
                await session.commit()
                try:
                    async with worker.open_async(), job.worker_lifespan():
                        await worker.run_worker_async(queues=[private_queue], concurrency=1, wait=False,
                                                      shutdown_graceful_timeout=5)
                finally:
                    await session.rollback()
                    state = await restore_selected(session, run_code, queue_job_id)
                    await session.commit()
                if state not in ("succeeded", "failed"):
                    raise AppError("选定任务未被执行，已恢复原队列", code="QA_EVAL_SELECTION_UNSETTLED", status_code=409)
                result = await session.scalar(select(QaEvalRun).where(QaEvalRun.code == run_code))
                run_status = result.status
                print(f"Selected evaluation {run_code}: queue job {queue_job_id} {state}, run {run_status.value}")
                await session.rollback()
                if state != "succeeded" or run_status != RunStatus.done:
                    raise AppError("选定评测未正常完成，请核对原运行", code="QA_EVAL_SELECTION_FAILED", status_code=409)
    finally:
        await dispose_engine()


async def main(install_schema: bool = False, *, enable_daily: bool = False) -> None:
    from app.modules.versioning.sections import load_sections

    load_sections()
    worker = build_app(enable_daily=True) if enable_daily else app
    if install_schema:
        async with worker.open_async():
            row = await worker.connector.execute_query_one_async(
                query="SELECT to_regclass('procrastinate_jobs') IS NOT NULL AS installed"
            )
            if not row["installed"]:
                await worker.schema_manager.apply_schema_async()
            await worker.connector.execute_query_async(query=GRANT_RUNTIME)
            from app.jobs.operations_setup import prepare_queue_operations
            await prepare_queue_operations(worker.connector)
        return
    recovery_started = False
    try:
        async with worker.open_async():
            if not enable_daily:
                row = await worker.connector.execute_query_one_async(
                    query="""SELECT EXISTS (
                        SELECT 1 FROM procrastinate_jobs
                        WHERE queue_name = 'qa-eval' AND task_name = 'qa.eval.daily'
                          AND status IN ('todo', 'doing')
                    ) AS blocked"""
                )
                if row["blocked"] or await daily_run_pending():
                    raise RuntimeError(
                        "每日自动评测已禁用，但存在待办/运行中的 qa.eval.daily 或其派生评测；"
                        "已拒绝启动且保留任务，请先核查其他周期 worker"
                    )
            from app.jobs.observability import process_lifespan
            async with job.worker_lifespan(), process_lifespan("worker", queues=[QUEUE], concurrency=1,
                                                                connector=worker.connector):
                recovery_started = True
                await job.recover_interrupted_runs()
                await worker.run_worker_async(queues=[QUEUE], concurrency=1, shutdown_graceful_timeout=5)
    finally:
        # 归属锁释放后回收取消或异常退出的运行，队列中的待运行任务保留。
        try:
            if recovery_started:
                await job.recover_interrupted_runs()
        finally:
            await dispose_engine()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="仅消费QA评测队列；不启动其他模块空任务")
    parser.add_argument("--install-schema", action="store_true", help="仅初始化Procrastinate schema后退出")
    parser.add_argument("--enable-daily", action="store_true", help="显式启用每日自动模型评测（默认关闭）")
    parser.add_argument("--ontology-id", type=int, help="选定运行所属本体，须与另两项同时指定")
    parser.add_argument("--run-code", help="只执行这个原始待运行评测")
    parser.add_argument("--queue-job-id", type=int, help="原始持久队列任务号")
    arguments = parser.parse_args()
    selected = (arguments.ontology_id, arguments.run_code, arguments.queue_job_id)
    if any(value is not None for value in selected) and (not all(selected) or arguments.enable_daily or arguments.install_schema):
        parser.error("选定模式须同时提供 --ontology-id/--run-code/--queue-job-id，且不能混合全局选项")
    if sys.platform == "win32":  # psycopg async不支持ProactorEventLoop。
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    if all(selected):
        asyncio.run(run_selected(arguments.ontology_id, arguments.run_code, arguments.queue_job_id))
    else:
        asyncio.run(main(install_schema=arguments.install_schema, enable_daily=arguments.enable_daily))

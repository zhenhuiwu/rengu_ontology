"""Human-admin operational diagnostics. Platform metadata never includes job arguments."""

import asyncio
from datetime import timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Request
from pydantic import ConfigDict, Field
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.common.auth import CurrentUser, bind_workspace, require_func
from app.common.context import ViewContextDep, check_writable
from app.common.pagination import PageParamsDep
from app.core.errors import AppError, Forbidden
from app.core.schema import ApiModel, display_time, display_time_fields
from app.core.schema_probe import relation_exists
from app.db.session import SessionDep, pool_status
from app.jobs.observability import COUNT_WINDOW_HOURS, LIVE_SECONDS, RETENTION_DAYS, collect_queue_snapshot, display_metrics, is_live, local_status, now, observation_timeout
from app.jobs.recovery import PERIODIC, STALE_SECONDS
from app.modules.admin.operations_models import OpsProcess, OpsSample
from app.modules.ontology.models import OntologyWorkspace

router = APIRouter(tags=["admin"])
ViewUser = Annotated[CurrentUser, Depends(require_func("settings", "view"))]
ManageUser = Annotated[CurrentUser, Depends(require_func("settings", "manage"))]
TaskState = Literal["todo", "doing", "succeeded", "failed", "cancelled", "aborting", "aborted"]


class CleanupTtlIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    retention_days: int = Field(default=30, ge=1, le=365)
    batch_limit: int = Field(default=5000, ge=1, le=50000)
    dry_run: bool = False


async def operations_identity(session, user, request):
    if user.api_scopes is not None or user.is_service_account or user.ontology_ids is not None:
        raise Forbidden("运维监控仅供真实管理员会话访问")
    if request.headers.get("X-Ontology-Id") is None:
        raise AppError("运维监控需要显式本体工作空间", code="ONTOLOGY_CONTEXT_REQUIRED", status_code=422)
    return await bind_workspace(session, request, user)


async def authorize(session, user, request):
    return (await operations_identity(session, user, request)).ontology_id


async def read_component(session, degraded, code, query):
    try:
        async with asyncio.timeout(2.5):
            async with observation_timeout(session):
                return await query()
    except TimeoutError:
        raise AppError("运维观测超时，请稍后重新读取", code="OPERATIONS_OBSERVATION_TIMEOUT", status_code=503) from None
    except SQLAlchemyError as error:
        if getattr(error, "connection_invalidated", False) or not session.is_active:
            raise AppError("运维观测连接已失效，请稍后重新读取", code="OPERATIONS_OBSERVATION_TIMEOUT", status_code=503) from None
        degraded.append({"code": code, "message": "运维数据暂不可用，请核对迁移和运行角色权限"})
        return None


def process_item(row, observed_at):
    return display_time_fields({"id": row.id, "kind": row.kind, "queues": row.queues, "concurrency": row.concurrency,
            "startedAt": row.started_at, "heartbeatAt": row.heartbeat_at, "stoppedAt": row.stopped_at,
            "live": is_live(row, observed_at), "metrics": display_metrics(row.metrics), "pools": row.pools},
            ("startedAt", "heartbeatAt", "stoppedAt"))


async def process_rows(session):
    return list(await session.scalars(select(OpsProcess).where(
        OpsProcess.heartbeat_at >= now() - timedelta(days=RETENTION_DAYS),
    ).order_by(OpsProcess.heartbeat_at.desc(), OpsProcess.id).limit(200)))


async def queue_rows(session, observed_at, processes):
    snapshot = await collect_queue_snapshot(session, observed_at)
    result = []
    known = {row["queue"]: row for row in snapshot["queues"]}
    registered = {"rules", "qa_pages"}
    for process in processes or []:
        if process.kind == "worker":
            # Durable goal queues are not Procrastinate queues; their counts come from task status APIs.
            registered.update(queue for queue in process.queues if queue != "*" and not queue.startswith("qa-task/"))
    for queue in registered:
        known.setdefault(queue, {"queue": queue, "pending": 0, "running": 0, "failed": 0,
                                 "succeeded": 0, "stalled": 0, "due": 0, "oldestPendingAt": None,
                                 "oldestPendingSeconds": None, "lastCompletedAt": None,
                                 "countWindowHours": COUNT_WINDOW_HOURS})
    for queue, row in sorted(known.items()):
        workers = sum(p.kind == "worker" and is_live(p, observed_at) and (queue in p.queues or "*" in p.queues) for p in processes) if processes is not None else None
        age = row["oldestPendingSeconds"]
        health = "idle"
        if workers is None:
            health = "unobserved"
        elif not workers:
            health = "no_worker"
        elif row["stalled"]:
            health = "stalled"
        elif row["running"] or row["due"]:
            health = "backlog" if age is not None and age > STALE_SECONDS else "ok"
        row.update(liveWorkers=workers, workersObserved=processes is not None, health=health)
        result.append(display_time_fields(row, ("oldestPendingAt", "lastCompletedAt")))
    return result


async def workspace_counts(session, ontology_id):
    counts = []
    # Fixed internal table and column names, never values supplied by a caller.
    for table, column in (("event_delivery", "state"), ("action_run", "status"),
                          ("fn_job", "state"), ("automation_run", "state"),
                          ("external_mirror_state", "status"), ("external_cdc_subscription", "phase")):
        rows = (await session.execute(text(
            f"SELECT {column}::text AS state,count(*) AS count FROM {table} WHERE ontology_id=:id GROUP BY {column}"
        ), {"id": ontology_id})).mappings()
        counts.extend({"kind": table, **dict(row)} for row in rows)
    cdc = (await session.execute(text("""
        SELECT count(*) FILTER (WHERE enabled AND (heartbeat_at IS NULL OR heartbeat_at<:stale)) AS stale,
          count(*) FILTER (WHERE restart_required) AS restart_required,
          COALESCE(sum(pending_count) FILTER (WHERE enabled),0) AS pending,
          min(oldest_pending_at) FILTER (WHERE enabled) AS oldest
        FROM external_cdc_subscription WHERE ontology_id=:id
    """), {"id": ontology_id, "stale": now() - timedelta(seconds=LIVE_SECONDS)})).mappings().one()
    return {"counts": counts, "cdc": {"stale": cdc["stale"], "restartRequired": cdc["restart_required"],
                                        "pending": cdc["pending"], "oldestPendingAt": display_time(cdc["oldest"])}}


@router.get("/operations/summary")
async def summary(session: SessionDep, user: ViewUser, request: Request):
    ontology_id = await authorize(session, user, request)
    observed_at, degraded = now(), []
    workspace = await session.get(OntologyWorkspace, ontology_id)
    processes = await read_component(session, degraded, "PROCESS_TELEMETRY_UNAVAILABLE", lambda: process_rows(session))
    queues = await read_component(session, degraded, "QUEUE_TELEMETRY_UNAVAILABLE", lambda: queue_rows(session, observed_at, processes))
    counts = await read_component(session, degraded, "WORKSPACE_TELEMETRY_UNAVAILABLE", lambda: workspace_counts(session, ontology_id))
    local = local_status()
    if local["error"]:
        degraded.append({"code": local["error"], "message": "当前进程心跳尚未成功持久化"})
    if processes is not None and len(processes) == 200:
        degraded.append({"code": "PROCESS_LIST_LIMIT", "message": "进程清单仅显示最近200条注册记录"})
    return {
        "observedAt": display_time(observed_at), "schemaReady": processes is not None and queues is not None,
        "scope": "platform", "degraded": degraded, "canRecover": user.func.get("settings") == "manage",
        "countWindowHours": COUNT_WINDOW_HOURS,
        "processes": [process_item(row, observed_at) for row in processes or []], "queues": queues or [],
        "currentWorkspace": {"id": ontology_id, "name": workspace.name, "workersPaused": workspace.workers_paused,
                             **(counts or {"counts": [], "cdc": None})},
        "recovery": {"automatic": True, "staleSeconds": STALE_SECONDS, "intervalSeconds": 30,
                     "retentionDays": RETENTION_DAYS, "heartbeatSeconds": 20, "liveSeconds": LIVE_SECONDS,
                     "tasks": [{"queue": queue, "task": task} for queue, task in sorted(PERIODIC)]},
    }


async def available_or_error(session, degraded, code, query):
    result = await read_component(session, degraded, code, query)
    if result is None:
        raise AppError("运维存储暂不可用，请核对迁移及运行角色权限", code=code, status_code=503)
    return result


@router.get("/operations/cdc-timeline")
async def cdc_timeline(session: SessionDep, user: ViewUser, request: Request, page: PageParamsDep, ctx: ViewContextDep,
                       object_type: Annotated[str | None, Query(alias="objectType", max_length=64)] = None):
    from app.modules.admin.cdc_timeline import timeline
    viewer = await operations_identity(session, user, request)
    if ctx.preview_as:
        from app.modules.qa.service import effective_viewer
        _, _, viewer = await effective_viewer(session, viewer, ctx)
    return await available_or_error(session, [], "CDC_TIMELINE_UNAVAILABLE",
                                    lambda: timeline(session, viewer, page, object_type))


@router.get("/operations/tasks")
async def tasks(session: SessionDep, user: ViewUser, request: Request, page: PageParamsDep,
                queue: Annotated[str | None, Query(max_length=128)] = None, state: TaskState | None = None):
    await authorize(session, user, request)

    async def load():
        conditions, values = [], {}
        if queue is not None:
            conditions.append("queue_name=:queue")
            values["queue"] = queue
        if state is not None:
            conditions.append("status::text=:state")
            values["state"] = state
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        total = int(await session.scalar(text("SELECT count(*) FROM procrastinate_jobs" + where), values))
        params = page.clamp(total)
        rows = (await session.execute(text("""
            SELECT id,queue_name AS queue,task_name AS task,status::text AS state,
              scheduled_at AS "scheduledAt",attempts,worker_id AS "workerId"
            FROM procrastinate_jobs
        """ + where + " ORDER BY id DESC LIMIT :limit OFFSET :offset"),
            {**values, "limit": params.size, "offset": params.offset})).mappings().all()
        items = []
        if rows:
            ids = [row["id"] for row in rows]
            times = {row["job_id"]: row for row in (await session.execute(text("""
                SELECT job_id,max(at) FILTER (WHERE type='started') AS started,
                  max(at) FILTER (WHERE type IN ('succeeded','failed','cancelled','aborted')) AS finished
                FROM procrastinate_events WHERE job_id=ANY(:ids) GROUP BY job_id
            """), {"ids": ids})).mappings()}
            items = [display_time_fields({**dict(row), "startedAt": times.get(row["id"], {}).get("started"),
                      "finishedAt": times.get(row["id"], {}).get("finished")
                      if row["state"] in {"succeeded", "failed", "cancelled", "aborted"} else None},
                      ("scheduledAt", "startedAt", "finishedAt")) for row in rows]
        return {"items": items, "total": total, "page": params.page, "size": params.size, "scope": "platform"}

    return await available_or_error(session, [], "QUEUE_TELEMETRY_UNAVAILABLE", load)


@router.get("/operations/history")
async def history(session: SessionDep, user: ViewUser, request: Request, page: PageParamsDep,
                  process_id: Annotated[UUID | None, Query(alias="processId")] = None):
    await authorize(session, user, request)

    async def load():
        query = select(OpsSample).where(OpsSample.observed_at >= now() - timedelta(days=RETENTION_DAYS))
        if process_id is not None:
            query = query.where(OpsSample.process_id == str(process_id))
        total = int(await session.scalar(select(func.count()).select_from(query.subquery())))
        params = page.clamp(total)
        rows = await session.scalars(query.order_by(OpsSample.observed_at.desc(), OpsSample.id.desc()).limit(params.size).offset(params.offset))
        return {"items": [{"id": row.id, "observedAt": display_time(row.observed_at), "processId": row.process_id,
                           "kind": row.kind, "metrics": display_metrics(row.metrics), "pools": row.pools, "queues": row.queues} for row in rows],
                "total": total, "page": params.page, "size": params.size, "scope": "platform"}

    return await available_or_error(session, [], "PROCESS_TELEMETRY_UNAVAILABLE", load)


@router.post("/operations/recover-periodic")
async def recover_periodic_shells(session: SessionDep, user: ManageUser, request: Request, context: ViewContextDep):
    await authorize(session, user, request)
    check_writable(context.ver, context.preview_as)
    from app.jobs.recovery import recover_registered_periodic
    from app.modules.admin.repo import insert_audit

    try:
        async with observation_timeout(session):
            retired = await recover_registered_periodic(session)
    except Exception:
        raise AppError("周期任务恢复暂不可用", code="PERIODIC_RECOVERY_UNAVAILABLE", status_code=503) from None
    await insert_audit(session, actor=f"{user.name}（{user.id}）", action="回收孤儿周期任务",
                       target=f"平台安全周期壳，回收{retired}条", ip=request.client.host if request.client else "",
                       created_by=user.id)
    return {"retired": retired, "observedAt": display_time(now())}


async def _queue_backlog_for_table(session, table_name: str, ontology_id: int) -> dict[str, Any]:
    if not await relation_exists(session, f"public.{table_name}"):
        return {"available": False, "queued": 0, "running": 0, "totalActive": 0, "total": 0, "byState": {}}
    rows = (
        await session.execute(
            text(f"SELECT state, count(*) AS cnt FROM {table_name} WHERE ontology_id = :oid GROUP BY state"),
            {"oid": ontology_id},
        )
    ).mappings().all()
    by_state = {str(r["state"]): int(r["cnt"]) for r in rows}
    queued = by_state.get("queued", 0)
    running = by_state.get("running", 0)
    active_states = {"queued", "running", "waiting_input", "waiting_confirmation", "waiting_action", "cancel_requested"}
    total_active = sum(cnt for st, cnt in by_state.items() if st in active_states)
    return {
        "available": True,
        "queued": queued,
        "running": running,
        "totalActive": total_active,
        "total": sum(by_state.values()),
        "byState": by_state,
    }


async def _recent_ext_fetch_stats(session, ontology_id: int, cutoff) -> dict[str, Any]:
    if not await relation_exists(session, "public.ext_fetch_audit"):
        return {"available": False, "total": 0, "ok": 0, "degraded": 0, "error": 0, "fromCache": 0, "avgLatencyMs": 0.0, "p95LatencyMs": 0}
    row = (
        await session.execute(
            text(
                "SELECT count(*) AS total, "
                "COALESCE(sum(CASE WHEN status = 'ok' THEN 1 ELSE 0 END), 0) AS ok, "
                "COALESCE(sum(CASE WHEN status = 'degraded' THEN 1 ELSE 0 END), 0) AS degraded, "
                "COALESCE(sum(CASE WHEN status NOT IN ('ok', 'degraded') THEN 1 ELSE 0 END), 0) AS err, "
                "COALESCE(sum(CASE WHEN from_cache THEN 1 ELSE 0 END), 0) AS from_cache, "
                "COALESCE(avg(elapsed_ms), 0) AS avg_ms "
                "FROM ext_fetch_audit WHERE ontology_id = :oid AND at >= :cutoff"
            ),
            {"oid": ontology_id, "cutoff": cutoff},
        )
    ).mappings().one()
    latencies = sorted(
        int(v)
        for v in (
            await session.scalars(
                text(
                    "SELECT elapsed_ms FROM ext_fetch_audit "
                    "WHERE ontology_id = :oid AND at >= :cutoff ORDER BY id DESC LIMIT 2000"
                ),
                {"oid": ontology_id, "cutoff": cutoff},
            )
        ).all()
        if v is not None
    )
    p95 = latencies[min(len(latencies) - 1, max(0, int(len(latencies) * 0.95) - 1))] if latencies else 0
    return {
        "available": True,
        "total": int(row["total"] or 0),
        "ok": int(row["ok"] or 0),
        "degraded": int(row["degraded"] or 0),
        "error": int(row["err"] or 0),
        "fromCache": int(row["from_cache"] or 0),
        "avgLatencyMs": round(float(row["avg_ms"] or 0.0), 2),
        "p95LatencyMs": p95,
    }


async def _recent_fn_eval_stats(session, ontology_id: int, cutoff) -> dict[str, Any]:
    if not await relation_exists(session, "public.fn_eval_run"):
        return {"available": False, "totalRuns": 0, "totalCases": 0, "passedCases": 0, "avgPassRate": 0.0, "avgScore": 0.0, "avgP95Ms": 0.0, "totalTokens": 0}
    row = (
        await session.execute(
            text(
                "SELECT count(*) AS total_runs, "
                "COALESCE(sum(total_cases), 0) AS total_cases, "
                "COALESCE(sum(passed_cases), 0) AS passed_cases, "
                "COALESCE(avg(pass_rate), 0) AS avg_pass_rate, "
                "COALESCE(avg(avg_score), 0) AS avg_score, "
                "COALESCE(avg(p95_ms), 0) AS avg_p95_ms, "
                "COALESCE(sum(total_tokens), 0) AS total_tokens "
                "FROM fn_eval_run WHERE ontology_id = :oid AND created_at >= :cutoff"
            ),
            {"oid": ontology_id, "cutoff": cutoff},
        )
    ).mappings().one()
    return {
        "available": True,
        "totalRuns": int(row["total_runs"] or 0),
        "totalCases": int(row["total_cases"] or 0),
        "passedCases": int(row["passed_cases"] or 0),
        "avgPassRate": round(float(row["avg_pass_rate"] or 0.0), 4),
        "avgScore": round(float(row["avg_score"] or 0.0), 4),
        "avgP95Ms": round(float(row["avg_p95_ms"] or 0.0), 2),
        "totalTokens": int(row["total_tokens"] or 0),
    }


@router.get("/operations/metrics", summary="运行遥测指标：连接池状态、异步队列积压、外部取数与函数评测统计")
async def operations_metrics(
    session: SessionDep,
    user: ViewUser,
    request: Request,
    hours: Annotated[int, Query(ge=1, le=168)] = 24,
) -> dict[str, Any]:
    ontology_id = await authorize(session, user, request)
    observed_at = now()
    cutoff = observed_at - timedelta(hours=hours)
    degraded: list[dict[str, str]] = []

    async def _collect_backlog() -> dict[str, Any]:
        return {
            "assistant_message_queue": await _queue_backlog_for_table(session, "assistant_message_queue", ontology_id),
            "build_job": await _queue_backlog_for_table(session, "ontology_build_job", ontology_id),
            "qa_task": await _queue_backlog_for_table(session, "qa_task", ontology_id),
        }

    async def _collect_recent() -> dict[str, Any]:
        return {
            "ext_fetch_audit": await _recent_ext_fetch_stats(session, ontology_id, cutoff),
            "fn_eval_run": await _recent_fn_eval_stats(session, ontology_id, cutoff),
        }

    backlog = await read_component(session, degraded, "BACKLOG_TELEMETRY_UNAVAILABLE", _collect_backlog)
    recent_stats = await read_component(session, degraded, "RECENT_STATS_UNAVAILABLE", _collect_recent)

    return {
        "observedAt": display_time(observed_at),
        "ontologyId": ontology_id,
        "windowHours": hours,
        "pools": pool_status(),
        "backlog": backlog or {},
        "recentStats": recent_stats or {},
        "degraded": degraded,
    }


async def _purge_table_rows(
    session,
    *,
    table_name: str,
    where_sql: str,
    params: dict[str, Any],
    batch_limit: int,
    dry_run: bool,
) -> int:
    if not await relation_exists(session, f"public.{table_name}"):
        return 0
    if dry_run:
        cnt = await session.scalar(text(f"SELECT count(*) FROM {table_name} WHERE {where_sql}"), params)
        return min(int(cnt or 0), batch_limit)
    res = await session.execute(
        text(
            f"DELETE FROM {table_name} WHERE id IN ("
            f"SELECT id FROM {table_name} WHERE {where_sql} ORDER BY id ASC LIMIT :lim)"
        ),
        {**params, "lim": batch_limit},
    )
    return int(res.rowcount or 0)


@router.post("/operations:cleanup-ttl", summary="按保留天数清理过期外部取数审计、API 密钥调用日志与已完成助手进度记录")
async def cleanup_ttl(
    session: SessionDep,
    user: ManageUser,
    request: Request,
    context: ViewContextDep,
    body: CleanupTtlIn = Body(default_factory=CleanupTtlIn),
) -> dict[str, Any]:
    ontology_id = await authorize(session, user, request)
    check_writable(context.ver, context.preview_as)
    from app.modules.admin.repo import insert_audit

    observed_at = now()
    cutoff = observed_at - timedelta(days=body.retention_days)
    params = {"oid": ontology_id, "cutoff": cutoff}

    ext_deleted = await _purge_table_rows(
        session,
        table_name="ext_fetch_audit",
        where_sql="ontology_id = :oid AND at < :cutoff",
        params=params,
        batch_limit=body.batch_limit,
        dry_run=body.dry_run,
    )
    key_call_deleted = await _purge_table_rows(
        session,
        table_name="api_key_call",
        where_sql="created_at < :cutoff AND is_seed = FALSE",
        params={"cutoff": cutoff},
        batch_limit=body.batch_limit,
        dry_run=body.dry_run,
    )
    progress_deleted = 0
    if await relation_exists(session, "public.assistant_message_progress") and await relation_exists(session, "public.assistant_message_queue"):
        progress_deleted = await _purge_table_rows(
            session,
            table_name="assistant_message_progress",
            where_sql=(
                "ontology_id = :oid AND at < :cutoff AND message_id IN ("
                "SELECT id FROM assistant_message_queue "
                "WHERE ontology_id = :oid AND (finished_at IS NOT NULL "
                "OR state IN ('completed','succeeded','done','failed','cancelled','aborted')))"
            ),
            params=params,
            batch_limit=body.batch_limit,
            dry_run=body.dry_run,
        )

    total_deleted = ext_deleted + key_call_deleted + progress_deleted
    if not body.dry_run:
        await insert_audit(
            session,
            actor=f"{user.name}（{user.id}）",
            action="执行运维 TTL 过期数据清理",
            target=f"保留 {body.retention_days} 天，共清理 {total_deleted} 条（取数审计 {ext_deleted} / 密钥日志 {key_call_deleted} / 助手进度 {progress_deleted}）"[:200],
            ip=request.client.host if request.client else "",
            created_by=user.id,
        )

    return {
        "dryRun": body.dry_run,
        "ontologyId": ontology_id,
        "retentionDays": body.retention_days,
        "cutoff": display_time(cutoff),
        "deleted": {
            "extFetchAudit": ext_deleted,
            "apiKeyCall": key_call_deleted,
            "assistantProgress": progress_deleted,
        },
        "totalDeleted": total_deleted,
        "observedAt": display_time(observed_at),
    }

"""Human-admin operational diagnostics. Platform metadata never includes job arguments."""

import asyncio
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.common.auth import CurrentUser, bind_workspace, require_func
from app.common.context import ViewContextDep, check_writable
from app.common.pagination import PageParamsDep
from app.core.errors import AppError, Forbidden
from app.core.schema import display_time, display_time_fields
from app.db.session import SessionDep
from app.jobs.observability import COUNT_WINDOW_HOURS, LIVE_SECONDS, RETENTION_DAYS, collect_queue_snapshot, display_metrics, is_live, local_status, now, observation_timeout
from app.jobs.recovery import PERIODIC, STALE_SECONDS
from app.modules.admin.operations_models import OpsProcess, OpsSample
from app.modules.ontology.models import OntologyWorkspace

router = APIRouter(prefix="/operations", tags=["admin"])
ViewUser = Annotated[CurrentUser, Depends(require_func("settings", "view"))]
ManageUser = Annotated[CurrentUser, Depends(require_func("settings", "manage"))]
TaskState = Literal["todo", "doing", "succeeded", "failed", "cancelled", "aborting", "aborted"]


async def authorize(session, user, request):
    if user.api_scopes is not None or user.is_service_account or user.ontology_ids is not None:
        raise Forbidden("运维监控仅供真实管理员会话访问")
    if request.headers.get("X-Ontology-Id") is None:
        raise AppError("运维监控需要显式本体工作空间", code="ONTOLOGY_CONTEXT_REQUIRED", status_code=422)
    bound = await bind_workspace(session, request, user)
    return bound.ontology_id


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


@router.get("/summary")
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


@router.get("/tasks")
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


@router.get("/history")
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


@router.post("/recover-periodic")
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

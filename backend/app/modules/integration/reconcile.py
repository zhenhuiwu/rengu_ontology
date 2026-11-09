"""Durable reconciliation, with execution-row locks and atomic dynamic callbacks."""

import logging
import time
import uuid
from datetime import timedelta

from sqlalchemy import select

from app.contracts.actions import ReconcileOutcome, ReconcileResult
from app.core import clock
from app.core.errors import AppError, Conflict, NotFound
from app.modules.dynamic.models import ActionRun, ActionStatus
from app.modules.integration.adapters import get_adapter, unavailable
from app.modules.integration.models import (
    CallKind,
    CallResult,
    ExtSystem,
    ReconcileState,
    ReconcileTask,
    WritebackCall,
)

INTERVAL = timedelta(minutes=15)
MAX_TRIES = 3
logger = logging.getLogger(__name__)


async def lock_run(session, code: str) -> ActionRun:
    run = await session.scalar(
        select(ActionRun)
        .where(ActionRun.code == code)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None:
        raise NotFound("动作不存在")
    return run


async def success_evidence(session, run, receipt_id: str | None = None) -> bool:
    """A human label never substitutes for this run's durable successful external receipt."""
    receipt = (receipt_id or run.ext_ref or "").strip()
    if not receipt:
        return False
    from app.modules.integration.http_lifecycle import RECEIPT_FIELD, retained_contract, validate_receipt
    try:
        http_contract = retained_contract(run)
        if http_contract is not None:
            if http_contract.get("receiptId") != receipt:
                return False
            validate_receipt(http_contract, {RECEIPT_FIELD: http_contract.get("receipt")}, "SUCCESS")
    except (ValueError, TypeError):
        return False
    system = await session.scalar(select(ExtSystem).where(ExtSystem.code == run.sys_code))
    if system is None:
        return False
    calls = list(await session.scalars(select(WritebackCall).where(
        WritebackCall.action_run_id == run.id,
        WritebackCall.sys_id == system.id,
        WritebackCall.idem_key == run.idem_key,
        WritebackCall.attempt > 0,
        WritebackCall.result == CallResult.succeeded,
        WritebackCall.kind.in_((CallKind.write, CallKind.query)),
    )))
    if system.endpoint.startswith("database://"):
        # prepare(query_only=True) reads platform configuration only; never calls the source DB.
        # Reuse its exact grant path and deterministic receipt identity instead of treating SQL as HTTP.
        from app.modules.integration.source_database import prepare
        try:
            plan = await prepare(session, system, run, query_only=True)
        except AppError:
            return False
        return receipt == plan.receipt_id and any(
            call.path == plan.path and (
                (call.kind == CallKind.write and call.method == "SQL")
                or (call.kind == CallKind.query and call.method == "SELECT" and call.msg == "查到·成功")
            ) for call in calls
        )
    return any(
        (call.kind == CallKind.write and call.http_status is not None and 200 <= call.http_status < 300)
        or (call.kind == CallKind.query and call.msg == "查到·成功")
        for call in calls
    )


class DatabaseReconcileScheduler:
    def __init__(self, session):
        self.session = session

    async def ensure(self, run: ActionRun) -> ReconcileTask:
        """Caller must hold the execution row lock; creation is idempotent in that transaction."""
        task = await self.session.scalar(
            select(ReconcileTask)
            .where(ReconcileTask.action_run_id == run.id)
            .execution_options(populate_existing=True)
        )
        if task is not None:
            return task
        system = await self.session.scalar(select(ExtSystem).where(ExtSystem.code == run.sys_code))
        if system is None:
            raise unavailable("动作没有可用的外部系统，不能建立对账任务")
        manual = run.is_seed or not system.idempotent
        task = ReconcileTask(
            action_run_id=run.id,
            sys_id=system.id,
            idem_key=run.idem_key,
            state=ReconcileState.manual if manual else ReconcileState.querying,
            round=1,
            tries=3 if run.is_seed else 0,
            next_at=None if manual else clock.now() + INTERVAL,
            manual=manual,
            is_seed=run.is_seed,
        )
        self.session.add(task)
        await self.session.flush()
        return task

    async def reopen_reconcile(self, action_run_id: str) -> None:
        run = await lock_run(self.session, action_run_id)
        if run.status != ActionStatus.unknown:
            raise Conflict("只有结果未知的动作可以重新开启对账", code="STATE_INVALID")
        task = await self.ensure(run)
        system = await self.session.get(ExtSystem, task.sys_id)
        if system.idempotent:
            if system.endpoint.startswith('database://'):
                from app.modules.integration.source_database import query_adapter
                await query_adapter(self.session, system, run)
            else:
                get_adapter(system)  # Missing configuration is a real 503; no round or counter changes.
        task.round += 1
        task.tries = 0
        task.manual = not system.idempotent
        task.state = ReconcileState.manual if task.manual else ReconcileState.querying
        task.next_at = None if task.manual else clock.now()
        task.last_error = None
        await self.session.flush()

    async def resolve_reconcile(self, action_run_id: str, outcome: ReconcileOutcome, reconciler: str) -> None:
        run = await lock_run(self.session, action_run_id)
        if (
            run.status != ActionStatus.reconciled
            or run.reconcile_result is None
            or run.reconcile_result.name != outcome.value
        ):
            raise Conflict("动作尚未完成该对账结论", code="STATE_INVALID")
        task = await self.ensure(run)
        resolved(task, outcome.value, reconciler)
        await self.session.flush()


def to_manual(task: ReconcileTask, error: str | None = None) -> None:
    task.state, task.manual, task.next_at = ReconcileState.manual, True, None
    task.last_error = error


def resolved(task: ReconcileTask, result: str, reconciler: str | None) -> None:
    task.state, task.manual, task.next_at = ReconcileState.resolved, False, None
    task.reconcile_result, task.reconciler = result, reconciler
    task.resolved_at, task.last_error = clock.now(), None


async def process(session, code: str, listener, adapter_factory=get_adapter) -> ReconcileTask:
    """The HTTP GET and callback are serialized per run; callback failures retain an honest manual task."""
    run = await lock_run(session, code)
    task = await DatabaseReconcileScheduler(session).ensure(run)
    if task.state == ReconcileState.resolved:
        return task
    if run.status == ActionStatus.reconciled:
        if run.reconcile_result is None:
            to_manual(task, "ACTION_RECONCILE_RESULT_MISSING")
            return task
        resolved(task, run.reconcile_result.name, run.reconcile_by)
        return task
    if (
        run.status != ActionStatus.unknown
        or task.state != ReconcileState.querying
        or task.next_at is None
        or task.next_at > clock.now()
    ):
        return task
    system = await session.get(ExtSystem, task.sys_id)
    from app.modules.integration.execution import queued_call

    if await queued_call(session, run.id):
        return task  # A queued write has not reached the external system yet.
    if not system.idempotent:
        to_manual(task, "IDEMPOTENCY_QUERY_UNSUPPORTED")
        return task
    from app.modules.integration.http_lifecycle import retained_contract, validate_receipt
    try:
        http_contract = retained_contract(run)
    except (ValueError, TypeError):
        to_manual(task, "LIFECYCLE_HTTP_CONTRACT_INVALID")
        return task
    try:
        if system.endpoint.startswith('database://'):
            from app.modules.integration.source_database import query_adapter
            adapter = await query_adapter(session, system, run)
        else:
            adapter = adapter_factory(system)
    except AppError as exc:
        to_manual(
            task, f'{exc.code}: {exc.message}' if system.endpoint.startswith('database://') else exc.code,
        )
        return task
    started = time.perf_counter()
    result, error, lifecycle_receipt = None, None, None
    try:
        result = await adapter.query_by_key(task.idem_key)
        if http_contract is not None and result.ext_status.outcome is not None:
            if not (result.ext_ref and result.ext_ref.strip()):
                raise ValueError("HTTP lifecycle query needs a receipt identifier")
            lifecycle_receipt = validate_receipt(http_contract, result.raw,
                "SUCCESS" if result.ext_status.outcome == ReconcileOutcome.succeeded else "NOT_EXECUTED")
    except AppError as exc:
        error = f'{exc.code}: {exc.message}' if system.endpoint.startswith('database://') else exc.code
        result = None
    except (ValueError, TypeError):
        error, result = "LIFECYCLE_HTTP_RECEIPT_INVALID", None
    task.tries += 1  # Only a real query attempt consumes one of the three tries.
    task.last_ext_status = result.ext_status.value if result else None
    task.last_error = error
    session.add(
        WritebackCall(
            code=f"REC-{uuid.uuid4().hex}",
            sys_id=system.id,
            action_run_id=run.id,
            kind=CallKind.query,
            at=clock.now(),
            op_name="幂等查询",
            target_label=run.obj_label or run.code,
            method="SELECT" if system.endpoint.startswith('database://') else "GET",
            path=adapter.path("query"),
            idem_key=task.idem_key,
            elapsed_ms=round((time.perf_counter() - started) * 1000),
            http_status=getattr(adapter, "last_http", None),
            result=CallResult.failed if error else CallResult.succeeded,
            attempt=task.tries,
            actor="系统",
            msg=error or result.ext_status.value,
        )
    )
    if result and result.ext_status.outcome is not None:
        if lifecycle_receipt is not None:
            from app.modules.integration.http_lifecycle import retain_receipt
            retain_receipt(run, lifecycle_receipt, result.ext_ref)
        try:
            async with session.begin_nested():
                await listener.on_reconciled(
                    run.code, ReconcileResult(result.ext_status.outcome, result.ext_ref,
                        result.raw if system.endpoint.startswith('database://') else {})
                )
        except Exception as exc:
            from app.modules.dynamic.service import retain_callback_failure
            try:
                await retain_callback_failure(session, code, ReconcileResult(
                    result.ext_status.outcome, result.ext_ref,
                    result.raw if system.endpoint.startswith('database://') else {},
                ), exc)
            except AppError as rejected:
                to_manual(task, f"CALLBACK_{rejected.code}")
            else:
                resolved(task, result.ext_status.outcome.value, "系统")
        else:
            resolved(task, result.ext_status.outcome.value, "系统")
    elif task.tries >= MAX_TRIES:
        to_manual(task, error)
    else:
        task.next_at = clock.now() + INTERVAL
    await session.flush()
    return task


async def discover(session) -> None:
    """Recover unknown executions after restarts; seed history stays manual and never gets queried."""
    rows = await session.scalars(
        select(ActionRun)
        .outerjoin(ReconcileTask, ReconcileTask.action_run_id == ActionRun.id)
        .where(
            ActionRun.status == ActionStatus.unknown,
            ReconcileTask.id.is_(None),
            ActionRun.sys_code.in_(select(ExtSystem.code)),
        )
        .order_by(ActionRun.id)
        .with_for_update(of=ActionRun, skip_locked=True)
        .limit(200)
    )
    scheduler = DatabaseReconcileScheduler(session)
    for run in rows:
        try:
            await scheduler.ensure(run)
        except AppError as exc:
            # shortcut: missing system prevents a task FK; retry after system configuration.
            logger.warning("Cannot create reconciliation task for %s: %s", run.code, exc.code)
            continue

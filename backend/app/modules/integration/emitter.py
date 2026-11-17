"""Retain dynamic action events in the real event outbox; no subscriber delivery claim."""

import hashlib
from datetime import datetime

from sqlalchemy import select

from app.contracts.actions import EVENT_ACTION_EXECUTED, EVENT_ACTION_OUTCOME_UNKNOWN
from app.core import clock
from app.core.errors import AppError, NotFound
from app.modules.dynamic.models import ActionRun
from app.modules.event.ingress import receive
from app.modules.event.ingress_schema import IngressIn
from app.modules.event.models import Event
from app.modules.integration.models import CallKind, CallResult, ExtSystem, WritebackCall


class DatabaseEventEmitter:
    def __init__(self, session):
        self.session = session

    async def emit(self, event_id: str, event_type: str, payload: dict[str, object]) -> None:
        if event_type not in (EVENT_ACTION_EXECUTED, EVENT_ACTION_OUTCOME_UNKNOWN):
            raise AppError("未配置该内部事件的载荷映射", code="EVENT_DELIVERY_UNAVAILABLE", status_code=503)
        run = await self.session.scalar(select(ActionRun).where(
            ActionRun.code == payload.get("actionRunId")
        ).with_for_update())
        if run is None:
            raise NotFound("事件来源动作不存在")
        review = dict(run.review_snapshot) if isinstance(run.review_snapshot, dict) else {}
        local_effects = review.get("localEffects")
        if event_type == EVENT_ACTION_EXECUTED and isinstance(local_effects, dict) and local_effects.get("state") == "applied":
            return
        call = await self.session.scalar(select(WritebackCall).where(
            WritebackCall.action_run_id == run.id, WritebackCall.kind == CallKind.write))
        occurred_at = clock.now()
        if event_type == EVENT_ACTION_OUTCOME_UNKNOWN:
            from app.modules.integration.execution import CLAIMED, QUEUED, unknown_event_contract

            fact = review.get("unknownEvent") or {}
            if (call is None or call.attempt < 1 or call.result != CallResult.unknown
                    or call.msg in (QUEUED, CLAIMED) or call.idem_key != run.idem_key
                    or fact.get("eventId") != event_id or fact.get("callId") != call.code
                    or fact.get("typeVersion") != run.type_version
                    or fact.get("elapsedMs") != call.elapsed_ms):
                raise AppError("标准未知事件缺少真实外部提交证据", code="ACTION_UNKNOWN_EVIDENCE_REQUIRED", status_code=409)
            try:
                occurred_at = datetime.fromisoformat(fact["occurredAt"])
                if occurred_at.tzinfo is None:
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                raise AppError("原未知结果时间不可用，不能用补发时间代替", code="ACTION_UNKNOWN_EVIDENCE_REQUIRED", status_code=409) from None
            expected = fact.get("eventContract")
            if not isinstance(expected, dict):
                raise AppError("原标准未知事件合同未保留，不能借当前定义补发",
                               code="ACTION_UNKNOWN_EVENT_CONTRACT_UNAVAILABLE", status_code=409)
            if expected != await unknown_event_contract(self.session):
                raise AppError("标准未知事件或其订阅合同已变化，需人工核查，未套用新定义",
                               code="ACTION_UNKNOWN_EVENT_CONTRACT_CHANGED", status_code=409)
        from app.modules.integration.action_edits import (
            business_edits,
            execution_definition,
            recheck_local_effects,
        )

        definition = await execution_definition(self.session, run)
        values = {"runId": run.code, "actionType": definition["api"]}
        if event_type == EVENT_ACTION_EXECUTED:
            values.update(
                targetId=run.obj_id or "",
                initiator=run.initiator,
                confirmer=run.confirmer or "",
                writeback=run.result_code or "",
            )
        else:
            system = await self.session.scalar(select(ExtSystem).where(ExtSystem.code == run.sys_code))
            if system is None or call.elapsed_ms is None:
                raise AppError(
                    "动作结果未知事件缺少实际系统或等待时长",
                    code="EVENT_CONTEXT_UNAVAILABLE",
                    status_code=503,
                )
            values.update(system=system.code, idemKey=run.idem_key, waitedMs=call.elapsed_ms)
        identity = f"{run.ontology_id}:{event_id}"
        code = f"dynamic:{hashlib.sha256(identity.encode()).hexdigest()[:56]}"
        legacy_code = f"dynamic:{hashlib.sha256(event_id.encode()).hexdigest()[:56]}"
        previous = await self.session.scalar(select(Event).where(
            Event.code.in_((code, legacy_code)), Event.source == "dynamic",
            Event.obj_kind == "ActionRun", Event.object_id == run.code,
            Event.definition_snapshot["id"].as_string() == event_type,
        ).order_by(Event.id).limit(1))
        if previous:
            code = previous.code
        from app.modules.machine.principal import resolve_actor

        actor = call.actor if call else (run.approver or run.confirmer or run.created_by)
        user = await resolve_actor(self.session, actor or "")
        if (
            event_type == EVENT_ACTION_EXECUTED
            and not previous
            and (definition["writeback"]["edits"] or definition["writeback"]["effects"])
        ):
            if run.sys_code:
                from app.modules.integration.reconcile import success_evidence
                if not await success_evidence(self.session, run):
                    raise AppError(
                        "缺少真实外部成功证据，人工标注不能触发业务属性修改",
                        code="ACTION_EDITS_EVIDENCE_REQUIRED",
                        status_code=409,
                    )
            if definition["writeback"]["edits"]:
                await business_edits(self.session, user, run, definition, apply=True)
            else:
                await recheck_local_effects(self.session, user, run, definition)
        await receive(
            self.session,
            IngressIn(
                event_id=code,
                event_type=event_type,
                occurred_at=previous.occurred_at if previous else occurred_at,
                source="dynamic",
                object_type="ActionRun",
                object_id=run.code,
                payload=values,
                dedup_key=run.code,
            ),
        )
        if not previous:
            from app.modules.integration.action_effects import retain_effects

            await retain_effects(self.session, user, run, definition, event_type)
        if event_type == EVENT_ACTION_EXECUTED:
            run.review_snapshot = {**review, "localEffects": {
                "state": "applied", "appliedAt": clock.now().isoformat(), "eventId": event_id,
            }}
        if event_type == EVENT_ACTION_OUTCOME_UNKNOWN:
            from app.modules.integration.reconcile import DatabaseReconcileScheduler, lock_run

            await DatabaseReconcileScheduler(self.session).ensure(await lock_run(self.session, run.code))

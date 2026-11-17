"""Quality acceptance and event-to-task recovery over isolated, committed PostgreSQL."""

import asyncio
import json
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.common.auth import resolve_user
from app.core import clock
from app.core.errors import AppError
from app.main import app
from app.modules.action.models import TypeStatus
from app.modules.admin.models import SysUser
from app.modules.event.models import Event, EventOutcome, EventSource, EventType
from app.modules.event.sections import event_def
from app.modules.qa import quality_goals, quality_triggers, task_agent, task_service, task_worker
from app.modules.qa.quality_trigger_models import QualityGoalEvent, QualityGoalTrigger
from app.modules.qa.task_models import QaTask, QaTaskStep
from app.modules.versioning.models import OntologyRelease, ReleaseKind
from app.modules.versioning.repo import ReleaseRepo
from app.modules.versioning.service import next_ver
from tests.qa_task_check_support import RELATION, SOURCE, bootstrap_task_checks

URL = "/api/qa/v1/quality-goals"
HEADERS = {"X-Demo-As": "U010001", "X-Ontology-Id": "1"}


def row(config=None):
    return SimpleNamespace(
        goal_revision=1,
        context={
            "qualityGoal": config
            or {
                "relationIds": ["L1", "L2"],
                "requireClean": False,
                "requireStreaming": False,
            }
        },
    )


def evidence(code="L1", **patch):
    return SimpleNamespace(
        kind="e-" + code,
        goal_revision=1,
        state="completed",
        operation="inspect_relation",
        params={"relationId": code},
        result={
            "summary": {"status": "passed"},
            "findings": [],
            "sourceRead": {"dataSources": [{"objectType": "Synthetic"}]},
            **patch,
        },
    )


def test_acceptance_cannot_skip_criteria_or_reuse_an_old_revision():
    target = row()
    assert quality_goals.acceptance(target, [evidence()])["status"] == "in_progress"
    old = evidence("L2")
    old.goal_revision = 0
    assert quality_goals.acceptance(target, [evidence(), old])["status"] == "in_progress"
    assert quality_goals.acceptance(target, [evidence(), evidence("L2")])["status"] == "achieved"
    assert (
        quality_goals.acceptance(target, [evidence(), evidence("L2", sourceRead={})])["status"]
        == "unverifiable"
    )


def test_report_delivery_and_clean_data_are_separate_acceptance_conditions():
    config = {"relationIds": ["L1"], "requireClean": True, "requireStreaming": False}
    findings = [{"severity": "error", "count": 2, "code": "RELATION_ORPHAN"}]
    result = evidence(findings=findings, summary={"status": "findings"})
    assert quality_goals.acceptance(row(config), [result])["status"] == "not_met"
    config["requireClean"] = False
    assert quality_goals.acceptance(row(config), [result])["status"] == "achieved"
    config["requireStreaming"] = True
    result.result["warnings"] = [{"code": "REALTIME_FRESHNESS_UNKNOWN"}]
    assert quality_goals.acceptance(row(config), [result])["status"] == "unverifiable"


@pytest.fixture
async def quality(engine, monkeypatch):
    assert engine.url.database.startswith("rengu_test") and engine.url.host in ("127.0.0.1", "localhost")
    await bootstrap_task_checks(engine)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(task_service, "get_sessionmaker", lambda: factory)
    from app.modules.admin import model_settings

    monkeypatch.setattr(
        model_settings,
        "load_model_runtime",
        AsyncMock(return_value=SimpleNamespace(value=SimpleNamespace(enabled=False))),
    )
    async with task_service.sessions(1) as session:
        user = await resolve_user(session, "U010001")
        event_type = EventType(
            code="QGE-" + uuid4().hex[:12],
            api="qualityEvent" + uuid4().hex[:12],
            name="合成设备记录变化",
            source=EventSource.sync,
            obj_kind=SOURCE,
            object=SOURCE,
            object_api=SOURCE,
            status=TypeStatus.published,
            version="v1",
            retention_days=7,
            payload=[],
            subscribers=[],
            created_by=user.id,
        )
        session.add(event_type)
        await session.flush()
        previous = await ReleaseRepo(session).latest_formal_ver()
        original = await ReleaseRepo(session).by_ver(previous)
        snapshot = deepcopy(original.snapshot)
        snapshot["eventTypes"] = {event_type.code: event_def(event_type)}
        release = OntologyRelease(
            ver=next_ver(previous, clock.now()),
            scope="formal",
            kind=ReleaseKind.publish,
            snapshot=snapshot,
            snapshot_sha256=uuid4().hex,
            published_by_id=await session.scalar(select(SysUser.id).where(SysUser.code == user.id)),
            published_at=clock.now(),
            change_order_ids=[],
            note="隔离数据质量目标验收",
        )
        session.add(release)
        await session.flush()
        event_type_id, event_code, release_id = event_type.id, event_type.code, release.id
        definition = event_def(event_type)
    codes = []
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=HEADERS
    ) as client:
        yield SimpleNamespace(
            client=client,
            user=user,
            factory=factory,
            event_code=event_code,
            event_type_id=event_type_id,
            release_id=release_id,
            definition=definition,
            codes=codes,
        )
    async with task_service.sessions(1) as session:
        trigger_ids = select(QualityGoalTrigger.id).where(QualityGoalTrigger.event_type_id == event_type_id)
        task_ids = list(
            await session.scalars(
                select(QualityGoalEvent.task_id).where(
                    QualityGoalEvent.trigger_id.in_(trigger_ids), QualityGoalEvent.task_id.is_not(None)
                )
            )
        )
        task_ids += list(await session.scalars(select(QaTask.id).where(QaTask.code.in_(codes))))
        await session.execute(delete(QualityGoalEvent).where(QualityGoalEvent.trigger_id.in_(trigger_ids)))
        await session.execute(
            delete(QualityGoalTrigger).where(QualityGoalTrigger.event_type_id == event_type_id)
        )
        await session.execute(delete(QaTaskStep).where(QaTaskStep.task_id.in_(task_ids)))
        await session.execute(delete(QaTask).where(QaTask.id.in_(task_ids)))
        await session.execute(delete(Event).where(Event.event_type_id == event_type_id))
        await session.execute(delete(EventType).where(EventType.id == event_type_id))


def config():
    return {"relationIds": [RELATION], "requireClean": True, "requireStreaming": False}


async def finish_task(code):
    for _ in range(5):
        if not await task_worker.drive(code, 1):
            break
    async with task_service.sessions(1) as session:
        user = await resolve_user(session, "U010001")
        return await task_service.public(session, user, await task_service.own(session, user, code))


async def test_manual_http_goal_uses_real_reads_and_persists_failed_acceptance(quality):
    request = {"Idempotency-Key": uuid4().hex}
    response = await quality.client.post(URL, json=config(), headers=request)
    assert response.status_code == 201, response.text
    code = response.json()["id"]
    quality.codes.append(code)
    replay = await quality.client.post(URL, json=config(), headers=request)
    assert replay.status_code == 200 and replay.json()["id"] == code
    conflict = await quality.client.post(URL, json={**config(), "requireClean": False}, headers=request)
    assert conflict.status_code == 409
    assert await task_worker.sweep(ontology_id=1, queue="quality") == 1
    result = await finish_task(code)
    assert result["state"] == "completed", result
    assert result["acceptance"]["status"] == "not_met"
    assert result["conclusion"]["status"] == "not_met"
    assert result["conclusion"]["reportStatus"] == "delivered"
    assert result["conclusion"]["facts"][0]["result"]["executionMode"] == "database_aggregate"
    assert [s["operation"] for s in result["steps"]] == ["inspect_relation", "quality_report"]
    assert result["budget"]["used"] == 2
    assert result["actionSuggestions"] is False and result["pendingAction"] is None
    revised = await quality.client.post(
        f"/api/qa/v1/tasks/{code}:revise",
        json={"expectedVersion": result["version"], "clientMessageId": uuid4().hex, "goal": "改为业务操作"},
    )
    assert revised.status_code == 409


async def create_trigger(quality):
    body = {**config(), "name": "合成变更后的完整性检查", "eventType": quality.event_code, "enabled": True}
    headers = {"Idempotency-Key": uuid4().hex}
    result = await quality.client.post(URL + "/triggers", json=body, headers=headers)
    assert result.status_code == 201, result.text
    replay = await quality.client.post(URL + "/triggers", json=body, headers=headers)
    assert replay.status_code == 200 and replay.json()["id"] == result.json()["id"]
    return result.json(), body


async def add_event(quality, **patch):
    async with task_service.sessions(1) as session:
        value = {
            "code": "QEV-" + uuid4().hex[:18],
            "event_type_id": quality.event_type_id,
            "occurred_at": task_service.now(),
            "ingested_at": task_service.now(),
            "obj_kind": SOURCE,
            "object_id": "platform-1",
            "payload": {},
            "outcome": EventOutcome.pending,
            "definition_snapshot": quality.definition,
            "release_id": quality.release_id,
            "is_test": False,
            "is_seed": False,
            **patch,
        }
        session.add(Event(**value))
    return value["code"]


async def discover():
    async with task_service.sessions(1, worker=True) as session:
        return await quality_triggers.discover(session)


async def test_event_dispatch_is_concurrent_idempotent_and_uses_the_same_execution_loop(quality):
    trigger, _ = await create_trigger(quality)
    await add_event(quality, ingested_at=task_service.now() - timedelta(days=1))
    await add_event(quality, is_test=True)
    event = await add_event(quality)
    second_event = await add_event(quality)
    counts = await asyncio.gather(discover(), discover())
    assert sum(counts) == 2
    assert await discover() == 0
    runs = (await quality.client.get(URL + f"/triggers/{trigger['id']}/runs")).json()
    assert runs["total"] == 2 and {r["eventId"] for r in runs["items"]} == {event, second_event}
    assert len({r["taskId"] for r in runs["items"]}) == 1, (
        "a burst merges into the not-yet-started inspection"
    )
    result = await finish_task(runs["items"][0]["taskId"])
    assert result["state"] == "completed" and result["acceptance"]["status"] == "not_met"
    assert result["origin"]["eventId"] == event and result["origin"]["triggerId"] == trigger["id"]
    await add_event(quality)
    assert await discover() == 1
    after = (await quality.client.get(URL + f"/triggers/{trigger['id']}/runs")).json()
    assert after["items"][0]["taskId"] != result["id"], "later changes need fresh evidence"


async def test_version_conflict_pause_delete_and_contract_change_do_not_replay_events(quality):
    trigger, body = await create_trigger(quality)
    path = URL + f"/triggers/{trigger['id']}"
    stale = await quality.client.put(path, json={**body, "lockVersion": trigger["lockVersion"] + 1})
    assert stale.status_code == 409
    paused = await quality.client.post(path + ":pause", json={"expectedVersion": trigger["lockVersion"]})
    assert paused.status_code == 200, paused.text
    await add_event(quality)
    assert await discover() == 0
    resumed = await quality.client.put(path, json={**body, "lockVersion": paused.json()["lockVersion"]})
    assert resumed.status_code == 200, resumed.text
    assert await discover() == 0, "events received while paused must not be replayed on resume"
    async with task_service.sessions(1) as session:
        stored = await session.scalar(
            select(QualityGoalTrigger).where(QualityGoalTrigger.code == trigger["id"])
        )
        stored.contract_fingerprint = "obsolete"
    await add_event(quality)
    assert await discover() == 0
    listed = (await quality.client.get(URL + "/triggers")).json()["items"][0]
    assert listed["error"]
    removed = await quality.client.delete(path, params={"lockVersion": listed["lockVersion"]})
    assert removed.status_code == 204
    assert (await quality.client.get(URL + "/triggers")).json()["items"] == []


async def test_model_failure_or_denied_external_use_retains_verified_report(monkeypatch):
    target = row({"relationIds": ["L1"], "requireClean": False, "requireStreaming": False})
    monkeypatch.setattr(
        task_agent,
        "authorize_observations",
        AsyncMock(side_effect=AppError("denied", code="GOVERNANCE_DENIED", status_code=403)),
    )
    reserve = AsyncMock()
    report = await quality_goals.report(None, None, target, [evidence()], reserve)
    assert report["analysisSource"] == "verified_checks" and report["modelWarning"]
    reserve.assert_not_awaited()


async def test_event_waits_for_source_sync_and_resumes_without_a_second_receipt(quality, monkeypatch):
    trigger, _ = await create_trigger(quality)
    event = await add_event(quality)
    original = task_service.create
    monkeypatch.setattr(
        task_service,
        "create",
        AsyncMock(side_effect=AppError("来源尚未就绪", code="QA_TASK_SOURCE_INCOMPLETE", status_code=409)),
    )
    assert await discover() == 0
    waiting = (await quality.client.get(URL + f"/triggers/{trigger['id']}/runs")).json()
    assert waiting["total"] == 1 and waiting["items"][0]["state"] == "waiting"
    monkeypatch.setattr(task_service, "create", original)
    assert await discover() == 1
    accepted = (await quality.client.get(URL + f"/triggers/{trigger['id']}/runs")).json()
    assert accepted["total"] == 1 and accepted["items"][0]["taskId"]
    assert accepted["items"][0]["eventId"] == event


async def test_invalid_scope_and_preview_do_not_create_quality_goals(quality):
    for body in (
        {**config(), "requireClean": "true"},
        {**config(), "relationIds": [RELATION, RELATION]},
        {**config(), "relationIds": ["not-published"]},
        {**config(), "allowActions": True},
    ):
        response = await quality.client.post(URL, json=body, headers={"Idempotency-Key": uuid4().hex})
        assert response.status_code in (403, 409, 422), response.text
    response = await quality.client.post(
        URL + "?ver=v2026.10.1", json=config(), headers={"Idempotency-Key": uuid4().hex}
    )
    assert response.status_code == 403, response.text


async def test_time_budget_is_persisted_and_lease_renewal_keeps_the_original_deadline(quality, monkeypatch):
    response = await quality.client.post(
        URL, json={**config(), "timeBudgetMinutes": 60}, headers={"Idempotency-Key": uuid4().hex}
    )
    assert response.status_code == 201, response.text
    code = response.json()["id"]
    quality.codes.append(code)
    work = await task_service.claim(code, 1)
    async with task_service.sessions(1) as session:
        task = await task_service.own(session, quality.user, code)
        assert task.expires_at - task.started_at == timedelta(minutes=60)
        deadline, started, version = task.expires_at, task.started_at, task.lock_version
    monkeypatch.setattr(task_service, "now", lambda: started + timedelta(minutes=1))
    assert await task_service.renew_quality_lease(code, 1, work["token"])
    async with task_service.sessions(1) as session:
        task = await task_service.own(session, quality.user, code)
        assert task.expires_at == deadline and task.lease_until == started + timedelta(minutes=4)
        assert task.reads_used == task.model_calls_used == task.tool_calls_used == 0
        assert task.lock_version == version
        await task_service.pause(session, task, task.lock_version)
    assert not await task_service.renew_quality_lease(code, 1, work["token"])
    assert not await task_service.finish(code, 1, work, result={"late": True})


@pytest.mark.parametrize("minutes", [0, 121, "30", True])
async def test_invalid_time_budgets_are_rejected(quality, minutes):
    response = await quality.client.post(
        URL, json={**config(), "timeBudgetMinutes": minutes}, headers={"Idempotency-Key": uuid4().hex}
    )
    assert response.status_code == 422


async def test_quality_worker_cancels_a_long_read_when_lease_is_lost(monkeypatch):
    cancelled = asyncio.Event()

    async def slow_read():
        try:
            await asyncio.sleep(60)
        finally:
            cancelled.set()

    monkeypatch.setattr(task_worker, "QUALITY_LEASE_INTERVAL", 0.001)
    monkeypatch.setattr(task_service, "renew_quality_lease", AsyncMock(return_value=False))
    with pytest.raises(AppError) as error:
        await task_worker.quality_work_with_lease({"id": "old", "token": "expired"}, 1, slow_read())
    assert error.value.code == "QA_TASK_LEASE_LOST" and cancelled.is_set()


async def test_deleted_event_object_still_starts_an_authorized_scope_check(quality):
    trigger, _ = await create_trigger(quality)
    event = await add_event(quality, object_id="already-deleted-row")
    assert await discover() == 1
    runs = (await quality.client.get(URL + f"/triggers/{trigger['id']}/runs")).json()
    assert runs["items"][0]["eventId"] == event and runs["items"][0]["taskId"]


async def test_model_receives_business_summary_without_raw_rows_or_technical_field_dump(monkeypatch):
    from app.modules.admin import model_settings
    from app.modules.qa import llm

    captured = []
    monkeypatch.setattr(task_agent, "authorize_observations", AsyncMock())
    monkeypatch.setattr(
        model_settings,
        "load_model_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                value=SimpleNamespace(
                    enabled=True, auth_mode="none", model="synthetic", base_url="http://unused", timeout_sec=1
                ),
                api_key=SecretStr(""),
            )
        ),
    )

    class Model:
        def __init__(self, *args, before_dispatch):
            self.before_dispatch = before_dispatch

        async def generate_json(self, messages):
            await self.before_dispatch()
            captured.extend(messages)
            return json.dumps({"text": "已完成核查，当前没有质量问题。"})

    monkeypatch.setattr(llm, "DashScopeLLM", Model)
    target = row({"relationIds": ["L1"], "requireClean": False, "requireStreaming": False})
    fact = evidence(
        summary={"status": "passed", "sourceRows": 3, "targetRows": 2, "targetPrimaryKeyDuplicateRows": 0},
        rows=[{"private": "never-send"}],
    )
    reserve = AsyncMock()
    result = await quality_goals.report(None, None, target, [fact], reserve)
    assert result["analysisSource"] == "model"
    reserve.assert_awaited_once()
    assert "源端记录数" in captured[1]["content"]
    assert (
        "targetPrimaryKeyDuplicateRows" not in captured[1]["content"]
        and "never-send" not in captured[1]["content"]
    )

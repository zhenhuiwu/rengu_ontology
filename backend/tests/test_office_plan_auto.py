import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select

from app.core.errors import AppError
from app.main import app
from app.modules.office import agent
from app.modules.office.models import OfficeOperation, OfficeTicket
from app.modules.qa import task_service, task_worker
from tests.qa_task_check_support import bootstrap_task_checks

BASE = "/api/qa/v1/office"


def proposal(asset, assignee, *, closed=True):
    steps = [
        {
            "id": "open",
            "operation": "open_ticket",
            "assetId": asset,
            "dependsOn": [],
            "title": "打印机维修",
            "priority": "high",
        },
        {
            "id": "assign",
            "operation": "assign_ticket",
            "assetId": asset,
            "dependsOn": ["open"],
            "assignee": assignee,
        },
    ]
    if closed:
        steps.append({"id": "close", "operation": "close_ticket", "assetId": asset, "dependsOn": ["assign"]})
    return {"summary": "建立高优先级工单并指派；实际维修与验收后再关闭。", "priority": "high", "steps": steps}


@pytest.fixture
async def office(engine, monkeypatch):
    assert engine.url.database.startswith("rengu_test") and engine.url.host in ("127.0.0.1", "localhost")
    await bootstrap_task_checks(engine, admin_password="Office-fixture-only-42")
    from app.modules.admin import model_settings
    from app.modules.qa import llm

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
    calls = []

    class Planner:
        def __init__(self, *args, before_dispatch):
            self.before = before_dispatch

        async def generate_json(self, messages):
            await self.before()
            inputs = json.loads(messages[1]["content"])
            calls.append(inputs)
            return json.dumps(
                proposal(
                    inputs["observed"]["assets"][0]["id"],
                    inputs["memberCandidates"][0]["id"],
                    closed=inputs["outcome"] == "closed",
                )
            )

    monkeypatch.setattr(llm, "DashScopeLLM", Planner)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Demo-As": "U010001", "X-Ontology-Id": "1"},
    ) as client:
        rejected = await client.post(BASE + "/install")
        assert rejected.status_code == 409, rejected.text
        response = await client.post(
            "/api/ontology/v1/workspaces",
            json={
                "code": "office-" + uuid4().hex[:12],
                "name": "独立办公维修",
                "domain": "办公设备",
                "description": "隔离测试办公工单",
            },
        )
        assert response.status_code == 201, response.text
        oid = response.json()["id"]
        client.headers["X-Ontology-Id"] = str(oid)
        installed = await client.post(BASE + "/install")
        assert installed.status_code == 200, installed.text
        added = await client.post(
            BASE + "/assets",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "验收打印机", "kind": "printer", "note": "合成设备，不对应实物"},
        )
        assert added.status_code == 201, added.text
        yield SimpleNamespace(client=client, oid=oid, asset=added.json()["id"], calls=calls)


async def create(office, mode="auto", outcome="closed"):
    response = await office.client.post(
        BASE + "/goals",
        headers={"Idempotency-Key": uuid4().hex},
        json={
            "goal": "为选定打印机建立高优先级维修工单，安排维修并在人工验收后关闭",
            "mode": mode,
            "assetIds": [office.asset],
            "outcome": outcome,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def detail(office, code):
    response = await office.client.get("/api/qa/v1/tasks/" + code)
    assert response.status_code == 200, response.text
    return response.json()


async def drive(office, code):
    for _ in range(12):
        if not await task_worker.drive(code, office.oid):
            return await detail(office, code)
    raise AssertionError("办公任务没有进入终结或等待状态")


async def test_plan_is_read_only_and_approval_runs_exact_plan(office):
    code = await create(office, mode="plan", outcome="assigned")
    result = await drive(office, code)
    assert result["officeGoal"]["stage"] == "plan_ready", result
    assert (await office.client.get(BASE + "/tickets")).json()["total"] == 0
    bad = await office.client.post(
        BASE + f"/goals/{code}:approve", json={"expectedVersion": result["version"], "planHash": "f" * 64}
    )
    assert bad.status_code == 409
    approved = await office.client.post(
        BASE + f"/goals/{code}:approve",
        json={"expectedVersion": result["version"], "planHash": result["officeGoal"]["planHash"]},
    )
    assert approved.status_code == 200, approved.text
    final = await drive(office, code)
    assert final["state"] == "completed" and final["officeGoal"]["acceptance"]["status"] == "achieved", final
    assert (await office.client.get(BASE + "/tickets")).json()["items"][0]["status"] == "assigned"


async def test_auto_waits_for_real_human_feedback_then_verifies_closure(office):
    code = await create(office)
    waiting = await drive(office, code)
    assert waiting["state"] == "waiting_input" and waiting["officeGoal"]["stage"] == "waiting_feedback", (
        waiting
    )
    assert waiting["budget"]["expiresAt"] is None
    ticket = (await office.client.get(BASE + "/tickets")).json()["items"][0]
    assert ticket["status"] == "assigned" and not ticket["acceptedBy"]
    refused = await office.client.post(
        BASE + f"/tickets/{ticket['id']}/feedback",
        headers={"Idempotency-Key": uuid4().hex},
        json={"expectedVersion": ticket["version"], "operation": "accept_repair"},
    )
    assert refused.status_code == 409
    report = await office.client.post(
        BASE + f"/tickets/{ticket['id']}/feedback",
        headers={"Idempotency-Key": uuid4().hex},
        json={
            "expectedVersion": ticket["version"],
            "operation": "report_repair",
            "report": "合成流程验收，不代表实际维修",
        },
    )
    assert report.status_code == 200, report.text
    assert (await detail(office, code))["state"] == "waiting_input"
    ticket = report.json()["ticket"]
    accepted = await office.client.post(
        BASE + f"/tickets/{ticket['id']}/feedback",
        headers={"Idempotency-Key": uuid4().hex},
        json={"expectedVersion": ticket["version"], "operation": "accept_repair"},
    )
    assert accepted.status_code == 200, accepted.text
    final = await drive(office, code)
    assert final["state"] == "completed", final
    assert final["conclusion"]["status"] == "goal_verified"
    ticket = (await office.client.get(BASE + "/tickets")).json()["items"][0]
    assert ticket["status"] == "closed" and ticket["acceptedBy"] == ticket["reportedBy"] == "U010001"


async def test_receipt_replay_after_commit_does_not_open_duplicate_ticket(office):
    code = await create(office, outcome="assigned")
    assert await task_worker.drive(code, office.oid)
    work = await task_service.claim(code, office.oid)
    first = await agent.execute(work, office.oid)
    repeated = await agent.execute(work, office.oid)
    assert first["runId"] == repeated["runId"]
    async with task_service.sessions(office.oid) as session:
        assert await session.scalar(select(func.count()).select_from(OfficeTicket)) == 1
        assert await session.scalar(select(func.count()).select_from(OfficeOperation)) == 1
    assert await task_service.finish(code, office.oid, work, result=first)
    assert (await drive(office, code))["state"] == "completed"


@pytest.mark.parametrize("change", ["outside", "tool", "cycle", "missing_dependency", "shrink"])
def test_plan_scope_and_dependency_validation(change):
    config = {"assetIds": ["printer"], "outcome": "closed"}
    observed = {"tickets": {"printer": None}}
    plan = proposal("printer", "person")
    if change == "outside":
        plan["steps"][0]["assetId"] = "not-selected"
    elif change == "tool":
        plan["steps"][0]["operation"] = "execute_arbitrary_action"
    elif change == "cycle":
        plan["steps"][0]["dependsOn"] = ["close"]
    elif change == "missing_dependency":
        plan["steps"][1]["dependsOn"] = []
    else:
        plan["steps"] = []
    with pytest.raises(AppError):
        agent.validate_plan(plan, config, observed, [{"id": "person"}])


async def test_office_goal_is_unavailable_in_an_existing_business_workspace(office):
    result = await office.client.post(
        BASE + "/goals",
        headers={"X-Ontology-Id": "1", "Idempotency-Key": uuid4().hex},
        json={"goal": "建办公工单", "mode": "auto", "assetIds": [office.asset], "outcome": "assigned"},
    )
    assert result.status_code == 403
    meta = (await office.client.get("/api/ontology/v1/meta/capabilities")).json()
    assert set(meta["applications"]["officeMaintenance"]["operations"]) == set(agent.service.OPERATIONS)


async def test_paused_or_cancelled_goal_cannot_dispatch_a_pending_write(office):
    code = await create(office, outcome="assigned")
    assert await task_worker.drive(code, office.oid)
    work = await task_service.claim(code, office.oid)
    current = await detail(office, code)
    stopped = await office.client.post(
        f"/api/qa/v1/tasks/{code}:cancel", json={"expectedVersion": current["version"]}
    )
    assert stopped.status_code == 200
    with pytest.raises(AppError):
        await agent.execute(work, office.oid)
    assert (await office.client.get(BASE + "/tickets")).json()["total"] == 0


async def test_auto_replans_a_known_version_conflict_without_duplicate_tickets(office):
    from app.common.auth import resolve_user
    from app.modules.office import service

    code = await create(office, outcome="assigned")
    assert await task_worker.drive(code, office.oid)
    assert await task_worker.drive(code, office.oid)
    ticket = (await office.client.get(BASE + "/tickets")).json()["items"][0]
    async with task_service.sessions(office.oid) as session:
        user = await resolve_user(session, "U010001")
        await service.execute(
            session,
            user,
            "assign_ticket",
            {
                "assetId": office.asset,
                "ticketId": ticket["id"],
                "expectedVersion": ticket["version"],
                "assignee": "U010001",
            },
            uuid4().hex,
        )
    result = await drive(office, code)
    assert result["state"] == "completed", result
    assert result["officeGoal"]["replans"] == 1 and len(office.calls) == 2
    assert (await office.client.get(BASE + "/tickets")).json()["total"] == 1


async def test_plan_observation_change_requires_new_review(office):
    code = await create(office, mode="plan", outcome="assigned")
    result = await drive(office, code)
    asset = (await office.client.get(BASE + "/assets")).json()["items"][0]
    changed = await office.client.put(
        BASE + f"/assets/{asset['id']}",
        json={
            "name": asset["name"],
            "kind": asset["kind"],
            "location": "另一个办公室",
            "note": asset["note"],
            "archived": False,
            "lockVersion": asset["version"],
        },
    )
    assert changed.status_code == 200
    response = await office.client.post(
        BASE + f"/goals/{code}:approve",
        json={"expectedVersion": result["version"], "planHash": result["officeGoal"]["planHash"]},
    )
    assert response.status_code == 409 and response.json()["code"] == "OFFICE_PLAN_CHANGED"
    assert (await office.client.get(BASE + "/tickets")).json()["total"] == 0


async def test_human_feedback_while_paused_is_observed_after_resume(office):
    code = await create(office)
    waiting = await drive(office, code)
    paused = await office.client.post(
        f"/api/qa/v1/tasks/{code}:pause", json={"expectedVersion": waiting["version"]}
    )
    assert paused.status_code == 200, paused.text
    ticket = (await office.client.get(BASE + "/tickets")).json()["items"][0]
    for operation in ("report_repair", "accept_repair"):
        response = await office.client.post(
            BASE + f"/tickets/{ticket['id']}/feedback",
            headers={"Idempotency-Key": uuid4().hex},
            json={"expectedVersion": ticket["version"], "operation": operation, "report": "合成工单流程反馈"},
        )
        assert response.status_code == 200, response.text
        ticket = response.json()["ticket"]
    assert (await detail(office, code))["state"] == "paused"
    resumed = await office.client.post(
        f"/api/qa/v1/tasks/{code}:resume", json={"expectedVersion": paused.json()["version"]}
    )
    assert resumed.status_code == 200, resumed.text
    assert (await drive(office, code))["state"] == "completed"


@pytest.mark.parametrize("state", ["paused", "cancelled"])
async def test_inactive_plan_cannot_be_approved_into_execution(monkeypatch, state):
    from app.modules.office import api, schemas

    row = SimpleNamespace(
        state=state,
        lock_version=7,
        context={
            "officeGoal": {
                "stage": "plan_ready",
                "planHash": "a" * 64,
            }
        },
    )
    monkeypatch.setattr(api.service, "authorize", AsyncMock())
    monkeypatch.setattr(api, "require_workers_enabled", AsyncMock())
    monkeypatch.setattr(api, "own", AsyncMock(return_value=row))
    advance = AsyncMock()
    monkeypatch.setattr(api.agent, "advance", advance)
    with pytest.raises(AppError) as error:
        await api.approve("task", schemas.Approval(expectedVersion=7, planHash="a" * 64), None, None)
    assert error.value.code == "OFFICE_PLAN_CHANGED"
    advance.assert_not_awaited()


async def test_missing_office_checkpoint_is_not_reported_as_success(monkeypatch):
    row = SimpleNamespace(
        id=1,
        state="queued",
        lease_token=None,
        lease_until=None,
        expires_at=None,
        task_type="goal-agent-v1",
        reads_used=0,
        context={"officeGoal": {"mode": "auto"}},
    )
    session = SimpleNamespace(
        scalar=AsyncMock(return_value=row), scalars=AsyncMock(return_value=[]), flush=AsyncMock()
    )

    @asynccontextmanager
    async def sessions(*args, **kwargs):
        yield session

    monkeypatch.setattr(task_service, "sessions", sessions)
    monkeypatch.setattr(task_service, "actor", AsyncMock())
    monkeypatch.setattr(task_service, "current_contract", AsyncMock())
    monkeypatch.setattr(task_service, "steps", AsyncMock(return_value=[]))
    assert await task_service.claim("task", 1) is None
    assert row.state == "blocked" and row.error_code == "QA_TASK_GOAL_UNVERIFIED"


async def test_feedback_replay_does_not_wake_or_consume_goal_budget_twice(monkeypatch):
    from app.modules.office import api, schemas

    receipt = {"runId": "original", "status": "succeeded", "replayed": True}
    session = SimpleNamespace(
        execute=AsyncMock(
            return_value=SimpleNamespace(first=lambda: (SimpleNamespace(code="ticket"), "asset"))
        )
    )
    monkeypatch.setattr(api.service, "authorize", AsyncMock())
    monkeypatch.setattr(api.service, "execute", AsyncMock(return_value=receipt))
    wake = AsyncMock()
    monkeypatch.setattr(api.agent, "wake", wake)
    result = await api.feedback(
        "ticket",
        schemas.TicketFeedback(expectedVersion=1, operation="report_repair", report="原反馈"),
        session,
        None,
        "same-key",
    )
    assert result == receipt
    wake.assert_not_awaited()

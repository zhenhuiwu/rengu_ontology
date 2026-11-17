import json
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.common.auth import check_func, resolve_user
from app.core.errors import AppError
from app.jobs import observability
from app.modules.admin.models import SysRole, SysRoleMember, SysUser, UserStatus
from app.modules.admin.operations_models import OpsProcess
from app.modules.office import agent, service
from app.modules.office.models import OfficeAsset, OfficeTicket
from app.modules.ontology.models import OntologyMember, OntologyWorkspace
from app.modules.qa import task_service
from app.modules.qa.task_health import queue_tag
from tests.test_office_plan_auto import BASE, create, drive, office  # noqa: F401


def observed(priority="normal", assignee="TECH-B"):
    return {
        "observedAt": "synthetic",
        "tickets": {
            "printer": {
                "id": "ticket",
                "priority": priority,
                "status": "assigned",
                "assignee": assignee,
                "assigneeEligible": True,
            }
        },
    }


def test_audit_ids_do_not_collide_under_a_fixed_clock():
    from app.modules.admin.repo import _new_code

    stamp = task_service.now()
    codes = [_new_code(stamp) for _ in range(4096)]
    assert len(set(codes)) == len(codes)
    assert all(len(code) <= 64 for code in codes)


@pytest.mark.parametrize(
    "operation,fields",
    [
        ("assign_ticket", {"assignee": "TECH-A"}),
        ("raise_priority", {"priority": "high"}),
    ],
)
def test_acceptance_checks_each_promised_parameter(operation, fields):
    config = {"assetIds": ["printer"], "outcome": "assigned"}
    step = {"id": "change", "operation": operation, "assetId": "printer", "dependsOn": [], **fields}
    plan = agent.validate_plan(
        {"summary": "approved changes", "priority": "normal", "steps": [step]},
        config,
        observed(),
        [{"id": "TECH-A"}, {"id": "TECH-B"}],
    )
    config["plan"] = plan
    assert agent.acceptance(config, observed())["status"] == "in_progress"
    matching = observed(assignee="TECH-A") if operation == "assign_ticket" else observed(priority="high")
    assert agent.acceptance(config, matching)["status"] == "achieved"


def test_per_asset_requirements_and_close_dependencies_are_not_collapsed():
    config = {
        "assetIds": ["printer", "laptop"],
        "outcome": "assigned",
        "plan": {
            "priority": "low",
            "steps": [
                {"operation": "raise_priority", "assetId": "printer", "priority": "high"},
                {"operation": "raise_priority", "assetId": "laptop", "priority": "normal"},
                {"operation": "assign_ticket", "assetId": "printer", "assignee": "A"},
                {"operation": "assign_ticket", "assetId": "laptop", "assignee": "B"},
            ],
        },
    }
    assert agent.requirements(config) == {
        "printer": {"priority": "high", "assignee": "A"},
        "laptop": {"priority": "normal", "assignee": "B"},
    }
    with pytest.raises(AppError, match="优先级调整"):
        agent.validate_plan(
            {
                "summary": "close too soon",
                "priority": "normal",
                "steps": [
                    {"id": "raise", "operation": "raise_priority", "assetId": "printer", "priority": "high"},
                    {"id": "close", "operation": "close_ticket", "assetId": "printer"},
                ],
            },
            {"assetIds": ["printer"], "outcome": "closed"},
            observed(),
            [],
        )


def test_preserving_existing_assignee_is_a_persisted_acceptance_condition():
    config = {
        "assetIds": ["printer"],
        "outcome": "assigned",
        "plan": {"priority": "high", "steps": []},
        "plannedObservation": observed(assignee="TECH-A"),
    }
    assert agent.acceptance(config, observed(priority="high"))["status"] == "in_progress"
    assert agent.acceptance(config, observed(priority="high", assignee="TECH-A"))["status"] == "achieved"


async def add_staff(oid, *, count=1, can_write=True):
    from app.modules.admin.login import hash_password
    from app.modules.admin.models import AuthCredential
    encoded = hash_password("Synthetic-staff-only-42")
    prefix = "ZZ-" + uuid4().hex[:10]
    async with task_service.sessions(oid) as session:
        qa = SysRole(
            code=prefix + "-QA",
            name=prefix + "-QA",
            func={"qa-workbench": "view"},
            objs=[],
            changed_at=task_service.now(),
            changed_by="fixture",
        )
        action = SysRole(
            code=prefix + "-ACT",
            name=prefix + "-ACT",
            func={"action-center": "manage" if can_write else "view"},
            objs=[],
            changed_at=task_service.now(),
            changed_by="fixture",
        )
        session.add_all([qa, action])
        await session.flush()
        people = []
        for index in range(count):
            person = SysUser(
                code=f"{prefix}-{index:02}", name=f"维修成员{index:02}-{prefix}", status=UserStatus.active,
                account=f"{prefix}-{index:02}@example.invalid",
            )
            session.add(person)
            await session.flush()
            session.add(AuthCredential(user_id=person.id, password_hash=encoded))
            session.add_all(
                [
                    OntologyMember(ontology_id=oid, user_id=person.id, role="editor"),
                    SysRoleMember(role_id=qa.id, user_id=person.id, seq=index),
                    SysRoleMember(role_id=action.id, user_id=person.id, seq=index),
                ]
            )
            people.append({"id": person.code, "name": person.name})
        return people, action.code


async def test_candidate_filter_matches_actual_feedback_permissions(office):  # noqa: F811
    bad, _ = await add_staff(office.oid, can_write=False)
    good, role = await add_staff(office.oid)
    page = (await office.client.get(BASE + "/members")).json()
    assert good[0]["id"] in {m["id"] for m in page["items"]}
    assert bad[0]["id"] not in {m["id"] for m in page["items"]}
    async with task_service.sessions(office.oid) as session:
        candidate = await resolve_user(session, good[0]["id"])
        check_func(candidate, "qa-workbench", "view")
        check_func(candidate, "action-center", "manage")
        actor = await resolve_user(session, "U010001")
        asset = await session.scalar(select(OfficeAsset).where(OfficeAsset.code == office.asset))
        ticket = OfficeTicket(
            code="WO-" + uuid4().hex,
            asset_id=asset.id,
            title="fixture",
            priority="normal",
            status="open",
            repair_report="",
        )
        session.add(ticket)
        await session.flush()
        with pytest.raises(AppError) as error:
            await service.execute(
                session,
                actor,
                "assign_ticket",
                {
                    "assetId": asset.code,
                    "ticketId": ticket.code,
                    "assignee": bad[0]["id"],
                    "expectedVersion": ticket.lock_version,
                },
                uuid4().hex,
            )
        assert error.value.code == "OFFICE_ASSIGNEE_INVALID"
        revoked = await session.scalar(select(SysRole).where(SysRole.code == role))
        revoked.func = {"action-center": "view"}
    after = (await office.client.get(BASE + "/members")).json()
    assert good[0]["id"] not in {m["id"] for m in after["items"]}
    response = await office.client.post(
        BASE + "/goals",
        headers={"Idempotency-Key": uuid4().hex},
        json={
            "goal": "派单",
            "mode": "auto",
            "assetIds": [office.asset],
            "outcome": "assigned",
            "preferredAssignee": bad[0]["id"],
        },
    )
    assert response.status_code == 403


async def test_member_search_discovers_beyond_first_page_and_is_checkpointed(office, monkeypatch):  # noqa: F811
    from app.modules.qa import llm
    from tests.test_office_plan_auto import proposal

    people, _ = await add_staff(office.oid, count=32)
    target = people[-1]

    class Planner:
        def __init__(self, *args, before_dispatch):
            self.before = before_dispatch

        async def generate_json(self, messages):
            await self.before()
            data = json.loads(messages[1]["content"])
            if not data["memberSearches"]:
                assert target["id"] not in {m["id"] for m in data["memberCandidates"]}
                assert data["memberDirectory"]["nextPage"] == 2
                return json.dumps({"kind": "search_members", "query": target["name"], "page": 1})
            assert data["memberSearches"][0]["items"] == [target]
            return json.dumps(proposal(office.asset, target["id"], closed=False))

    monkeypatch.setattr(llm, "DashScopeLLM", Planner)
    code = await create(office, outcome="assigned")
    result = await drive(office, code)
    assert result["state"] == "completed", result
    assert any(s["operation"] == "office_members" and s["state"] == "completed" for s in result["steps"])
    assert result["officeGoal"]["acceptance"]["criteria"][0]["actualAssignee"] == target["id"]


async def test_health_matches_scope_queue_and_heartbeat_age(office):  # noqa: F811
    stamp = observability.now()
    async with task_service.sessions(office.oid) as session:
        for tag, time in [
            (queue_tag(office.oid + 1000, "office"), stamp),
            (queue_tag(office.oid, "office", True), stamp),
            (queue_tag(office.oid, "office"), stamp - timedelta(seconds=100)),
        ]:
            session.add(
                OpsProcess(
                    id=str(uuid4()),
                    kind="worker",
                    queues=[tag],
                    concurrency=1,
                    started_at=time,
                    heartbeat_at=time,
                    metrics={},
                    pools={},
                )
            )
    status = (await office.client.get(BASE + "/status")).json()["runtime"]
    assert status["online"] is False
    async with task_service.sessions(office.oid) as session:
        session.add(
            OpsProcess(
                id=str(uuid4()),
                kind="worker",
                queues=[queue_tag(office.oid, "office")],
                concurrency=1,
                started_at=stamp,
                heartbeat_at=stamp,
                metrics={},
                pools={},
            )
        )
    assert (await office.client.get(BASE + "/status")).json()["runtime"]["ready"] is True
    async with task_service.sessions(office.oid) as session:
        workspace = await session.get(OntologyWorkspace, office.oid)
        workspace.workers_paused = True
    state = (await office.client.get(BASE + "/status")).json()["runtime"]
    assert state["online"] is True and state["ready"] is False and state["paused"] is True


async def test_approval_rechecks_assignee_permissions_before_any_write(office, monkeypatch):  # noqa: F811
    from app.modules.qa import llm
    from tests.test_office_plan_auto import proposal

    people, role = await add_staff(office.oid)

    class Planner:
        def __init__(self, *args, before_dispatch):
            self.before = before_dispatch

        async def generate_json(self, messages):
            await self.before()
            return json.dumps(proposal(office.asset, people[0]["id"], closed=False))

    monkeypatch.setattr(llm, "DashScopeLLM", Planner)
    code = await create(office, mode="plan", outcome="assigned")
    result = await drive(office, code)
    assert result["officeGoal"]["stage"] == "plan_ready"
    async with task_service.sessions(office.oid) as session:
        revoked = await session.scalar(select(SysRole).where(SysRole.code == role))
        revoked.func = {"action-center": "view"}
    response = await office.client.post(
        BASE + f"/goals/{code}:approve",
        json={"expectedVersion": result["version"], "planHash": result["officeGoal"]["planHash"]},
    )
    assert response.status_code == 409, response.text
    assert (await office.client.get(BASE + "/tickets")).json()["total"] == 0


async def test_three_asset_goal_checks_each_assignee_and_priority(office, monkeypatch):  # noqa: F811
    from app.modules.qa import llm

    people, _ = await add_staff(office.oid, count=3)
    assets = [office.asset]
    for kind in ("laptop", "projector"):
        response = await office.client.post(
            BASE + "/assets",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": kind, "kind": kind, "note": "合成设备"},
        )
        assert response.status_code == 201
        assets.append(response.json()["id"])
    priorities = ["high", "normal", "low"]

    class Planner:
        def __init__(self, *args, before_dispatch):
            self.before = before_dispatch

        async def generate_json(self, messages):
            await self.before()
            steps = []
            for index, asset in enumerate(assets):
                steps.extend(
                    [
                        {
                            "id": f"open{index}",
                            "operation": "open_ticket",
                            "assetId": asset,
                            "title": "合成维修",
                            "priority": priorities[index],
                        },
                        {
                            "id": f"assign{index}",
                            "operation": "assign_ticket",
                            "assetId": asset,
                            "dependsOn": [f"open{index}"],
                            "assignee": people[index]["id"],
                        },
                    ]
                )
            return json.dumps({"summary": "逐台分派", "priority": "low", "steps": steps})

    monkeypatch.setattr(llm, "DashScopeLLM", Planner)
    response = await office.client.post(
        BASE + "/goals",
        headers={"Idempotency-Key": uuid4().hex},
        json={
            "goal": "分派三台设备，分别为高、普通、低优先级",
            "mode": "auto",
            "assetIds": assets,
            "outcome": "assigned",
        },
    )
    assert response.status_code == 201, response.text
    final = await drive(office, response.json()["id"])
    assert final["state"] == "completed", final
    criteria = final["officeGoal"]["acceptance"]["criteria"]
    assert [c["actualPriority"] for c in criteria] == priorities
    assert [c["actualAssignee"] for c in criteria] == [p["id"] for p in people]
    assert all(c["status"] == "satisfied" for c in criteria)
    assert len(final["officeGoal"]["done"]) == 6


async def test_rejection_reason_reaches_the_ticket_and_repair_can_continue(office):  # noqa: F811
    code = await create(office)
    assert (await drive(office, code))["officeGoal"]["stage"] == "waiting_feedback"
    ticket = (await office.client.get(BASE + "/tickets")).json()["items"][0]
    for operation, report in (("report_repair", "已更换配件"), ("reject_repair", "仍然卡纸，请检查送纸机构")):
        response = await office.client.post(
            BASE + f"/tickets/{ticket['id']}/feedback",
            headers={"Idempotency-Key": uuid4().hex},
            json={"expectedVersion": ticket["version"], "operation": operation, "report": report},
        )
        assert response.status_code == 200, response.text
        ticket = response.json()["ticket"]
    visible = (await office.client.get(BASE + "/tickets")).json()["items"][0]
    assert visible["rejectionReason"] == "仍然卡纸，请检查送纸机构"
    assert visible["repairReport"] == "已更换配件" and visible["status"] == "in_progress"
    for operation, report in (("report_repair", "重新调整送纸机构并试印"), ("accept_repair", "")):
        response = await office.client.post(
            BASE + f"/tickets/{ticket['id']}/feedback",
            headers={"Idempotency-Key": uuid4().hex},
            json={"expectedVersion": ticket["version"], "operation": operation, "report": report},
        )
        assert response.status_code == 200, response.text
        ticket = response.json()["ticket"]
    assert (await drive(office, code))["state"] == "completed"
    final = (await office.client.get(BASE + "/tickets")).json()["items"][0]
    assert final["status"] == "closed" and final["rejectionReason"] is None

"""Office-only business operations; no external endpoints, arbitrary objects, or dynamic actions."""

from copy import deepcopy
from uuid import uuid4

from sqlalchemy import func, select, text

from app.common.auth import check_func
from app.common.ontology import require_ontology_id
from app.core.errors import AppError, Conflict, Forbidden, IdempotencyConflict, NotFound
from app.core.schema import _fmt_dt_seconds
from app.db.dialects import get_adapter
from app.modules.admin.models import SysUser
from app.modules.admin.repo import insert_audit
from app.modules.office.models import OfficeAsset, OfficeOperation, OfficeProfile, OfficeTicket
from app.modules.ontology.models import OntologyMember
from app.modules.qa import task_service
from app.modules.qa.task_actions import digest

PRIORITY = {"low": 0, "normal": 1, "high": 2}
OPERATIONS = {
    "open_ticket": "为范围内办公设备建立维修工单；已有在办工单时复用",
    "assign_ticket": "指派给本工作空间启用的可编辑成员；不覆盖他人已有指派",
    "raise_priority": "提高维修优先级，不降低已有优先级",
    "close_ticket": "只有人工提交维修结果并人工验收后才关闭工单",
}


async def ready(session):
    return bool(await session.scalar(text("SELECT to_regclass('public.office_profile')")))


async def enabled(session):
    return await ready(session) and await session.scalar(select(OfficeProfile.id).limit(1)) is not None


async def authorize(session, user, *, write=False):
    task_service.human(user)
    if user.ontology_id != require_ontology_id(session) or not await enabled(session):
        raise Forbidden("当前空间未启用独立办公维修应用", code="OFFICE_SCOPE_REQUIRED")
    if write:
        check_func(user, "action-center", "manage")


async def capability(session, user):
    if user.func.get("qa-workbench") not in ("view", "manage") or not await enabled(session):
        return None
    from app.modules.office.schemas import GoalIn, Plan

    return {
        "id": "office-maintenance",
        "version": 1,
        "humanSessionOnly": True,
        "assetKinds": ["printer", "laptop", "projector", "meeting_panel"],
        "objects": ["OfficeAsset", "OfficeRepairTicket"],
        "operations": OPERATIONS,
        "goalSchema": GoalIn.model_json_schema(by_alias=True),
        "planSchema": Plan.model_json_schema(by_alias=True),
        "goalOutcomes": ["assigned", "closed"],
        "scope": "current-workspace-office-records-only",
    }


async def install(session, user):
    task_service.human(user)
    if user.ontology_role != "owner" or user.func.get("releases") != "manage":
        raise Forbidden("只有工作空间所有者可以启用办公维修应用")
    if not await ready(session):
        raise AppError("请先应用0072办公维修迁移", code="OFFICE_SCHEMA_NOT_READY", status_code=503)
    await get_adapter(session).xact_lock(session, "office.install")
    if await enabled(session):
        return
    session.add(OfficeProfile(created_by=user.id))
    await session.flush()
    await audit(session, user, "启用办公维修应用", str(user.ontology_id))


async def audit(session, user, action, target):
    await insert_audit(
        session, actor=f"{user.name}（{user.id}）", action=action, target=target, ip="", created_by=user.id
    )


def asset_out(row):
    return {
        "id": row.code,
        "name": row.name,
        "kind": row.kind,
        "location": row.location,
        "health": row.health,
        "note": row.note,
        "archived": row.archived,
        "version": row.lock_version,
    }


def ticket_out(row, asset_code):
    return {
        "id": row.code,
        "assetId": asset_code,
        "title": row.title,
        "priority": row.priority,
        "status": row.status,
        "assignee": row.assignee,
        "repairReport": row.repair_report,
        "reportedBy": row.reported_by,
        "acceptedBy": row.accepted_by,
        "acceptedAt": _fmt_dt_seconds(row.accepted_at) if row.accepted_at else None,
        "version": row.lock_version,
    }


def member_query(session, query=""):
    from app.modules.admin.permissions import workspace_member_query

    return workspace_member_query(session, query, required={"qa-workbench": "view", "action-center": "manage"}).where(
        OntologyMember.role.in_(("owner", "editor"))
    )


async def members(session, *, codes=None):
    statement = member_query(session)
    if codes is not None:
        statement = statement.where(SysUser.code.in_(codes))
    rows = await session.execute(statement)
    return [{"id": code, "name": name} for code, name in rows]


async def member_page(session, query="", page=1):
    statement = member_query(session, query)
    total = int(
        await session.scalar(select(func.count()).select_from(statement.order_by(None).subquery())) or 0
    )
    rows = await session.execute(statement.offset((page - 1) * 20).limit(20))
    return {
        "query": query,
        "items": [{"id": code, "name": name} for code, name in rows],
        "total": total,
        "page": page,
        "size": 20,
        "nextPage": page + 1 if page * 20 < total else None,
    }


async def rejection_reasons(session, ticket_codes):
    if not ticket_codes:
        return {}
    ticket = OfficeOperation.request["payload"]["ticketId"].as_string()
    rows = await session.execute(
        select(ticket, OfficeOperation.request["payload"]["report"].as_string())
        .where(OfficeOperation.operation == "reject_repair", ticket.in_(ticket_codes))
        .distinct(ticket)
        .order_by(ticket, OfficeOperation.id.desc())
    )
    return dict(rows.all())


async def scope(session, user, config, targets=None, *, use_active_when_unbound=False):
    await authorize(session, user)
    if (
        targets is None
        and config.get("preferredAssignee")
        and not await members(session, codes=[config["preferredAssignee"]])
    ):
        raise Forbidden("指定维修人当前没有本空间工单办理权限", code="OFFICE_ASSIGNEE_INVALID")
    result = await _scope_records(session, config, targets,ontology_id=user.ontology_id,
                                   use_active_when_unbound=use_active_when_unbound)
    await _scope_eligibility(session, result)
    return result


async def _scope_records(session, config, targets=None, *, ontology_id,use_active_when_unbound=False):
    from types import SimpleNamespace
    rows=(await session.execute(select(OfficeAsset.__table__).where(
        OfficeAsset.code.in_(config["assetIds"]),OfficeAsset.archived.is_(False),OfficeAsset.ontology_id==ontology_id))).mappings()
    assets=[SimpleNamespace(**row) for row in rows]
    if {a.code for a in assets} != set(config["assetIds"]):
        raise Forbidden("设备不属于当前办公工作空间或已归档", code="OFFICE_ASSET_SCOPE")
    tickets = {}
    for asset in assets:
        query = select(OfficeTicket.__table__).where(OfficeTicket.asset_id == asset.id,OfficeTicket.ontology_id==ontology_id)
        if targets is not None and (targets.get(asset.code) is not None or not use_active_when_unbound):
            query = query.where(OfficeTicket.code == targets.get(asset.code))
        else:
            query = query.where(OfficeTicket.status.not_in(("closed", "cancelled")))
        record=(await session.execute(query)).mappings().first()
        ticket=SimpleNamespace(**record) if record else None
        tickets[asset.code] = ticket_out(ticket, asset.code) if ticket else None
    return {
        "assets": [asset_out(a) for a in assets],
        "tickets": tickets,
        "observedAt": _fmt_dt_seconds(task_service.now()),
    }


async def _scope_eligibility(session, result):
    tickets = result["tickets"]
    assignees = {ticket["assignee"] for ticket in tickets.values() if ticket and ticket["assignee"]}
    eligible = {member["id"]: member["name"] for member in await members(session, codes=assignees)}
    for ticket in tickets.values():
        if ticket:
            ticket["assigneeEligible"] = ticket["assignee"] in eligible
    return eligible


async def contract(session, user, row):
    from app.modules.static.capabilities import capabilities

    await authorize(session, user)
    catalog = (await capabilities(session, user)).get("applications", {}).get("officeMaintenance")
    if not catalog:
        raise Forbidden("办公维修能力不可用", code="OFFICE_SCOPE_REQUIRED")
    value = {
        "schemaVersion": 1,
        "application": catalog,
        "ontologyId": user.ontology_id,
        "owner": user.id,
        "role": user.ontology_role,
        "permissions": user.func,
        "assetIds": sorted(row.context["officeGoal"]["assetIds"]),
    }
    return {**value, "fingerprint": digest(value)}


async def read_scope(session, user, config, targets=None, *, use_active_when_unbound=True):
    from app.modules.qa.readonly import local_read
    from app.common import source_read

    await authorize(session, user)
    async with local_read(session) as connection:
        result = await _scope_records(connection,config,targets,ontology_id=user.ontology_id,
                                      use_active_when_unbound=use_active_when_unbound)
        assignee_names = await _scope_eligibility(session, result)
        stamp = task_service.now().isoformat()
        sources = [
            {
                "sourceType": "PostgreSQL",
                "objectType": "office.asset",
                "table": "office_asset",
                "readMode": "sql",
                "readAt": stamp,
            },
            {
                "sourceType": "PostgreSQL",
                "objectType": "office.ticket",
                "table": "office_ticket",
                "readMode": "sql",
                "readAt": stamp,
            },
        ]
        source_read.record(session, sources)
        return {
            **result,
            "assigneeNames": assignee_names,
            "sources": sources,
            "complete": True,
            "observedAt": stamp,
            "consistency": {"mode": "shared_local_snapshot"},
        }


def operation_satisfied(operation, ticket, payload):
    return bool(ticket and (
        operation == "open_ticket" and ticket["status"] != "cancelled"
        or operation == "close_ticket" and ticket["status"] == "closed"
        or operation == "assign_ticket" and ticket["assignee"] == payload.get("assignee") and ticket["status"] != "cancelled"
        or operation == "raise_priority" and ticket["status"] != "cancelled" and PRIORITY[ticket["priority"]] >= PRIORITY[payload["priority"]]
    ))


def operation_effect(operation, ticket, payload):
    """The same state transition is used for explanation and the locked business write."""
    if operation == "open_ticket":
        return {} if ticket else {"status": "open", "priority": payload["priority"]}
    if ticket is None:
        raise Conflict("先建立当前设备的维修工单", code="OFFICE_TICKET_REQUIRED")
    if operation == "assign_ticket":
        if ticket["status"] not in ("open", "assigned") or ticket["assignee"] not in (None, payload["assignee"]):
            raise Conflict("工单已有不同指派或已经开始维修，未覆盖原安排", code="OFFICE_STATE_CHANGED")
        return {"assignee": payload["assignee"], "status": "assigned"}
    if operation == "raise_priority":
        if ticket["status"] in ("closed", "cancelled"):
            raise Conflict("终结工单不能更改优先级")
        return {"priority": max((ticket["priority"], payload["priority"]), key=PRIORITY.__getitem__)}
    if operation == "close_ticket":
        if ticket["status"] != "verified" or not all(ticket.get(k) for k in ("acceptedBy", "acceptedAt", "repairReport")):
            raise Conflict("缺少人工维修反馈和验收，不能自动关单", code="OFFICE_HUMAN_EVIDENCE_REQUIRED")
        return {"status": "closed"}
    raise Forbidden("此操作不是可推演的办公动作", code="OFFICE_TOOL_NOT_ALLOWED")


async def execute(session, user, operation, payload, key, *, human=False, before_write=None):
    await authorize(session, user, write=True)
    if operation not in OPERATIONS and not (
        human
        and operation
        in (
            "start_repair",
            "report_repair",
            "accept_repair",
            "reject_repair",
            "cancel_ticket",
        )
    ):
        raise Forbidden("操作不在办公维修白名单", code="OFFICE_TOOL_NOT_ALLOWED")
    request = {"operation": operation, "payload": payload}
    identity = task_service.scoped_key(user.ontology_id, user.id, key)
    await get_adapter(session).xact_lock(session, "office.operation." + identity)
    old = await session.scalar(select(OfficeOperation).where(OfficeOperation.request_key == identity))
    if old:
        if old.request != request:
            raise IdempotencyConflict("原操作标识对应不同内容")
        if before_write:
            await before_write()
        return {"runId": old.code, "status": "succeeded", "replayed": True, **old.result}
    asset = await session.scalar(
        select(OfficeAsset)
        .where(OfficeAsset.code == payload["assetId"], OfficeAsset.archived.is_(False))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if asset is None:
        raise NotFound("办公设备不存在或已归档")
    if before_write:
        await before_write()
    ticket_query = select(OfficeTicket).where(OfficeTicket.asset_id == asset.id)
    if payload.get("ticketId"):
        ticket_query = ticket_query.where(OfficeTicket.code == payload["ticketId"])
    else:
        ticket_query = ticket_query.where(OfficeTicket.status.not_in(("closed", "cancelled")))
    ticket = await session.scalar(ticket_query.with_for_update().execution_options(populate_existing=True))
    previous = ticket_out(ticket, asset.code) if ticket else {}
    previous_health = asset.health
    if (
        ticket
        and payload.get("expectedVersion") is not None
        and ticket.lock_version != payload["expectedVersion"]
    ):
        raise Conflict("工单已被修改，请重新核对", code="OFFICE_VERSION_CONFLICT")
    if operation == "open_ticket":
        operation_effect(operation, ticket_out(ticket, asset.code) if ticket else None, payload)
        if ticket is None:
            ticket = OfficeTicket(
                code="WO-" + uuid4().hex[:16],
                asset_id=asset.id,
                title=payload["title"],
                priority=payload["priority"],
                status="open",
                repair_report="",
                created_by=user.id,
            )
            session.add(ticket)
    elif ticket is None:
        raise Conflict("先建立当前设备的维修工单", code="OFFICE_TICKET_REQUIRED")
    elif operation == "assign_ticket":
        changes = operation_effect(operation, ticket_out(ticket, asset.code), payload)
        if not await members(session, codes=[payload["assignee"]]):
            raise Forbidden("维修人须具备本空间工单办理权限", code="OFFICE_ASSIGNEE_INVALID")
        ticket.assignee, ticket.status = changes["assignee"], changes["status"]
    elif operation == "raise_priority":
        ticket.priority = operation_effect(operation, ticket_out(ticket, asset.code), payload)["priority"]
    elif operation == "close_ticket":
        ticket.status = operation_effect(operation, ticket_out(ticket, asset.code), payload)["status"]
    elif operation in ("start_repair", "report_repair"):
        if ticket.assignee != user.id and user.ontology_role != "owner":
            raise Forbidden("只有指派的维修人或空间所有者可以提交维修反馈")
        if not ticket.assignee or ticket.status not in ("assigned", "in_progress", "awaiting_acceptance"):
            raise Conflict("当前工单不能提交维修反馈")
        if operation == "report_repair":
            if not payload.get("report", "").strip():
                raise Conflict("请填写实际维修结果")
            ticket.repair_report, ticket.reported_by = payload["report"].strip(), user.id
            ticket.status = "awaiting_acceptance"
        else:
            ticket.status = "in_progress"
        ticket.accepted_by, ticket.accepted_at = None, None
    elif operation in ("accept_repair", "reject_repair"):
        if ticket.status != "awaiting_acceptance" or not ticket.repair_report or not ticket.reported_by:
            raise Conflict("须先有维修反馈才能验收")
        if operation == "accept_repair":
            ticket.accepted_by, ticket.accepted_at, ticket.status = user.id, task_service.now(), "verified"
            asset.health = "normal"
        else:
            if not payload.get("report", "").strip():
                raise Conflict("请填写验收未通过的原因")
            ticket.status, ticket.accepted_by, ticket.accepted_at = "in_progress", None, None
    elif operation == "cancel_ticket":
        if ticket.status == "closed":
            raise Conflict("已验收关闭的工单不能取消")
        ticket.status = "cancelled"
    await session.flush()
    from app.modules.qa.goal_events import emit_office

    current = ticket_out(ticket, asset.code)
    fields = ("assetId", "status", "assignee", "priority", "version")
    changed = [key for key in current if key not in ("id", "version") and previous.get(key) != current[key]]
    await emit_office(
        session, "office.ticket.changed", ticket.code, {key: current[key] for key in fields}, changed
    )
    if previous_health != asset.health:
        await emit_asset(session, asset, ["health"])
    result = {"ticket": ticket_out(ticket, asset.code), "observedAt": _fmt_dt_seconds(task_service.now())}
    receipt = OfficeOperation(
        code="OR-" + uuid4().hex,
        request_key=identity,
        actor=user.id,
        operation=operation,
        request=deepcopy(request),
        result=result,
        created_by=user.id,
    )
    session.add(receipt)
    await session.flush()
    await audit(session, user, "办公维修：" + operation, ticket.code)
    return {"runId": receipt.code, "status": "succeeded", "replayed": False, **result}


async def emit_asset(session, row, changed):
    from app.modules.qa.goal_events import emit_office

    payload = {key: value for key, value in asset_out(row).items() if key not in ("id", "note")}
    await emit_office(session, "office.asset.changed", row.code, payload, changed)

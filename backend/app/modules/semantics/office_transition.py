"""Ground office plans with the same pure transitions used by the locked business write."""

from copy import deepcopy

from app.core.errors import AppError
from app.modules.office import service as office
from app.modules.qa import task_service
from app.modules.qa.goal_acceptance import fresh
from app.modules.qa.goal_contracts import Acceptance
from app.modules.qa.goal_tools import OfficeCall

STATE_TYPES = {
    "ticketExists": "boolean",
    "status": "string",
    "priorityRank": "integer",
    "assignee": "string",
    "assigneeEligible": "boolean",
    "hasFeedback": "boolean",
    "hasAcceptance": "boolean",
}


def state(ticket):
    """Project only facts whose exact meaning is checked by office acceptance."""
    return {
        "ticketExists": ticket is not None,
        "status": ticket["status"] if ticket else None,
        "priorityRank": office.PRIORITY[ticket["priority"]] if ticket else -1,
        "assignee": (ticket.get("assignee") or None) if ticket else None,
        "assigneeEligible": bool(ticket and ticket.get("assigneeEligible") is True),
        "hasFeedback": bool(ticket and ticket.get("reportedBy") and ticket.get("repairReport")),
        "hasAcceptance": bool(ticket and ticket.get("acceptedBy") and ticket.get("acceptedAt")),
    }


def _subject(asset):
    return {"objectType": "office.asset", "objectId": asset}


def _predicate(field, value, op="eq"):
    return {"kind": "field", "field": field, "op": op, "value": value}


def acceptance(node):
    """Translate the fixed office_ticket criterion without weakening the original completion test."""
    assets = node.get("assetIds") or []
    if not assets or len(set(assets)) != len(assets):
        raise ValueError("办公方案验收需要明确且不重复的设备")
    priority = node.get("priority", "normal")
    outcome = node.get("outcome", "closed")
    if priority not in office.PRIORITY or outcome not in ("exists", "assigned", "closed"):
        raise ValueError("办公方案验收条件无效")
    if node.get("op", "eq") not in ("eq", "ne"):
        raise ValueError("办公方案验收只支持真假等值比较")
    children = []
    for asset in assets:
        conditions = [
            _predicate("ticketExists", True),
            _predicate("status", "cancelled", "ne"),
            _predicate("priorityRank", office.PRIORITY[priority], "gte"),
        ]
        if outcome != "exists":
            conditions.extend(
                [
                    _predicate("assignee", None, "notNull"),
                    {
                        "kind": "any",
                        "children": [_predicate("assigneeEligible", True), _predicate("status", "closed")],
                    },
                ]
            )
            if node.get("assignee"):
                conditions.append(_predicate("assignee", node["assignee"]))
        if outcome == "closed":
            conditions.extend(
                [
                    _predicate("status", "closed"),
                    _predicate("hasFeedback", True),
                    _predicate("hasAcceptance", True),
                ]
            )
        children.append(
            {
                "kind": "grounded",
                "subject": _subject(asset),
                "expression": {"kind": "all", "children": conditions},
            }
        )
    expression = {"kind": "all", "children": children}
    if node.get("op") == "ne":
        expression = {"kind": "not", "children": [expression]}
    return {"subject": _subject(assets[0]), "expression": expression}


def _model(step, call, before, after, *, unmodelled=None):
    subject = _subject(call.asset_id)
    effects = [
        {**subject, "field": field, "value": value, "origin": "office", "dataType": STATE_TYPES[field]}
        for field, value in after.items()
        if value != before[field] or type(value) is not type(before[field])
    ]
    return {
        "schemaVersion": 1,
        "action": {"id": call.operation, "version": "office-v1"},
        "preconditions": [
            {
                **subject,
                "expression": {
                    "kind": "all",
                    "children": [_predicate(field, value) for field, value in before.items()],
                },
            }
        ],
        "effects": effects,
        "lifecycle": [],
        "readSet": [{**subject, "fields": list(STATE_TYPES)}],
        "writeSet": [{**subject, "fields": [effect["field"] for effect in effects]}] if effects else [],
        "unmodelled": unmodelled or [],
        "coverage": "partial" if unmodelled else "business_transition",
        "operation": call.operation,
        "stepId": step["id"],
    }


async def build(session, user, task, steps, *, asset_ids=(), reserve_read=None):
    from app.modules.qa.goal_runtime import uses_legacy_office
    if not uses_legacy_office(task.context["goalRuntime"]):
        return {"models": {}, "observations": [], "subjects": {}, "issues": []}
    calls = [
        (step, OfficeCall.model_validate(step["arguments"]))
        for step in steps
        if step["tool"] == "office_operation"
    ]
    assets = sorted(set(asset_ids) | {call.asset_id for _, call in calls})
    if not assets:
        return {"models": {}, "observations": [], "subjects": {}, "issues": []}
    config = task.context["goalRuntime"]
    permitted = {
        asset
        for scope in config["scope"]
        if scope["objectType"] == "office.asset"
        for asset in scope["objectIds"]
    }
    if not set(assets) <= permitted:
        return {
            "models": {},
            "observations": [],
            "subjects": {},
            "issues": [{"stepId": None, "code": "GOAL_WRITE_SCOPE", "message": "办公方案对象超出已选择范围"}],
        }
    if reserve_read:
        await reserve_read()
    observed = await office.read_scope(
        session, user, {"assetIds": assets}, config.get("officeTargets"), use_active_when_unbound=True
    )
    criterion = Acceptance(kind="office_ticket", asset_ids=assets, outcome="exists")
    if not fresh(observed, criterion, task_service.now()) or set(observed.get("tickets", {})) != set(assets):
        raise ValueError("办公方案缺少完整、新鲜、固定范围的实际状态证据")
    people = {call.assignee for _, call in calls if call.operation == "assign_ticket" and call.assignee}
    eligible = {person["id"] for person in await office.members(session, codes=people)} if people else set()
    tickets = deepcopy(observed["tickets"])
    observations = [
        {
            **_subject(asset),
            "rows": [state(tickets[asset])],
            "fieldTypes": dict(STATE_TYPES),
            "sources": observed.get("sources", []),
            "complete": observed.get("complete"),
            "observedAt": observed.get("observedAt"),
        }
        for asset in assets
    ]
    models, issues = {}, []
    for step, call in calls:
        ticket = tickets[call.asset_id]
        before = state(ticket)
        payload = call.model_dump(mode="json", by_alias=True)
        if call.operation == "assign_ticket" and call.assignee not in eligible:
            issues.append(
                {
                    "stepId": step["id"],
                    "code": "OFFICE_ASSIGNEE_INVALID",
                    "message": "所选维修人当前没有办理权限",
                }
            )
            continue
        try:
            changes = (
                {}
                if office.operation_satisfied(call.operation, ticket, payload)
                else office.operation_effect(call.operation, ticket, payload)
            )
            if changes:
                if ticket is None:
                    ticket = {
                        "assignee": None,
                        "assigneeEligible": False,
                        "repairReport": "",
                        "reportedBy": None,
                        "acceptedBy": None,
                        "acceptedAt": None,
                        **changes,
                    }
                else:
                    ticket.update(changes)
                if "assignee" in changes:
                    ticket["assigneeEligible"] = ticket["assignee"] in eligible
                tickets[call.asset_id] = ticket
            models[step["id"]] = _model(step, call, before, state(ticket))
        except AppError as error:
            if error.code == "OFFICE_HUMAN_EVIDENCE_REQUIRED":
                models[step["id"]] = _model(
                    step,
                    call,
                    before,
                    before,
                    unmodelled=[
                        {"operation": "office_feedback", "reason": error.message, "waitForHuman": True}
                    ],
                )
            else:
                issues.append({"stepId": step["id"], "code": error.code, "message": error.message})
    return {
        "models": models,
        "observations": observations,
        "subjects": {asset: _subject(asset) for asset in assets},
        "issues": issues,
    }

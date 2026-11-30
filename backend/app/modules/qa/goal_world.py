"""Grounded goal state and executable transition models; model text is never an observation."""

from copy import deepcopy
from datetime import datetime

from app.core.errors import AppError
from app.modules.qa import task_service
from app.modules.qa.goal_contracts import Acceptance


def after_receipt(result, receipt):
    """A fresh-looking mirror captured before an action cannot prove its effect."""
    from app.core.schema import _tz
    from app.modules.data.external_mirror import mirror_sources

    def moment(value):
        try:
            parsed = datetime.fromisoformat(value)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=_tz())
        except (ValueError, TypeError):
            return None

    receipts = [receipt, *(r.get("receipt", {}) for r in receipt.get("resources", []))]
    completed = [moment(r.get("finishedAt") or r.get("observedAt")) for r in receipts]
    boundary = max((at for at in completed if at is not None), default=None)

    def visit(node):
        for child in node.get("children", []):
            visit(child)
        mirrors = list(mirror_sources((node.get("evidence") or {}).get("sources", [])))
        if mirrors and (
            boundary is None
            or any(
                (published := moment(s.get("dataPublishedAt"))) is None or published < boundary
                for s in mirrors
            )
        ):
            node.update(status="unverifiable", reason="缺少原操作完成之后的镜像发布观测，不能用旧值证明效果")
            if boundary is not None:
                node["receiptFreshnessPending"] = True
        if any(child.get("status") == "unverifiable" for child in node.get("children", [])):
            node["status"] = "unverifiable"
        if any(child.get("receiptFreshnessPending") for child in node.get("children", [])):
            node["receiptFreshnessPending"] = True

    visit(result)
    return result


def specification(config):
    value = config.get("acceptance")
    return (
        {"kind": "all", "children": [value, *config["planVerification"]]}
        if value and config.get("planVerification")
        else value
    )


def summarize(result, previous=None, *, criteria=None):
    """Project only verified predicates; raw observations remain in their original checkpoints."""
    facts = []

    from app.modules.qa.resource_catalog import digest

    def visit(node, path, condition=None):
        if node.get("children"):
            for index, child in enumerate(node["children"]):
                declared = (condition or {}).get("children", [])
                visit(child, f"{path}.{index}", declared[index] if index < len(declared) else None)
            if node.get("kind") != "sustained":
                return
        proof = node.get("evidence") or {}
        status = node.get("status", "unverifiable")
        facts.append(
            {
                "path": path,
                "predicateId": digest(
                    Acceptance.model_validate(condition).model_dump(mode="json", by_alias=True)
                )
                if condition
                else None,
                "kind": node.get("kind"),
                "truth": {"satisfied": "true", "pending": "false"}.get(status, "unknown"),
                **({"actual": node["actual"]} if "actual" in node else {}),
                **({"expected": node["expected"]} if "expected" in node else {}),
                "reason": node.get("reason"),
                "observedAt": proof.get("observedAt"),
                "complete": proof.get("complete"),
                "sources": proof.get("sources", []),
                "nextCheckAt": node.get("nextCheckAt"),
            }
        )

    visit(result, "root", criteria)
    before = {f["predicateId"]: f for f in (previous or {}).get("facts", []) if f.get("predicateId")}
    changes = [
        {
            "path": f["path"],
            "before": before[f["predicateId"]].get("actual"),
            "after": f.get("actual"),
            "truthBefore": before[f["predicateId"]]["truth"],
            "truthAfter": f["truth"],
        }
        for f in facts
        if f["predicateId"] in before
        and (f.get("actual"), f["truth"])
        != (before[f["predicateId"]].get("actual"), before[f["predicateId"]]["truth"])
    ]
    return {
        "status": result["status"],
        "facts": facts,
        "changes": changes,
        "gaps": [
            {
                "path": f["path"],
                "need": "wait_sample"
                if f.get("nextCheckAt") and f.get("kind") == "sustained"
                else "observe"
                if f["truth"] == "unknown"
                else "change_state",
                "reason": f["reason"],
            }
            for f in facts
            if f["truth"] != "true"
        ],
        "nextCheckAt": result.get("nextCheckAt"),
        "meaning": "事实仅对所读来源、权限范围和观测时点成立；未知不是否定，声明效果不是事实。",
    }


def record(config, result, step, *, event_revision, criteria=None):
    def dependencies(node):
        evidence = node.get("evidence") or {}
        value = set(evidence.get("globalDependencyObjectTypes", []))
        for child in node.get("children", []):
            value.update(dependencies(child))
        return value
    config["observationObjectTypes"] = sorted(set(config.get("observationObjectTypes", [])) | dependencies(result))
    previous = config.get("world")
    if previous and previous.get("goalRevision") != step.goal_revision:
        previous = None
    config["world"] = {
        **summarize(result, previous, criteria=criteria or specification(config)),
        "version": 1,
        "stepId": step.kind,
        "goalRevision": step.goal_revision,
        "eventRevision": event_revision,
        "observedAt": task_service.now().isoformat(),
        "invalidated": False,
    }


async def inspect_action(session, user, arguments, *, forecast=False):
    from app.common.context import ViewContext
    from app.modules.action.checker import DatabaseSubmissionChecker, definition
    from app.modules.semantics.action_transition import extract_action, observe_effects
    from app.modules.qa.goal_tools import ActionCall, resource

    call = ActionCall.model_validate(arguments)
    await resource(session, user, "actions", call.id, call.version)
    action = await definition(session, call.id, ViewContext(), "published", None)
    if action.get("targetKind") != call.object_type:
        raise AppError("目标类型与动作定义不符", code="GOAL_TOOL_ARGUMENTS", status_code=422)
    if forecast:
        from time import monotonic
        previous = session.info.get("plan_preview_budget")
        session.info["plan_preview_budget"] = {"calls": 0, "deadline": monotonic() + 10}
        try:
            model = await extract_action(session, user, action, call, planning=True, step_id="operation",
                                         reserve_read=session.info.get("condition_reserve_read"))
        finally:
            if previous is None:
                session.info.pop("plan_preview_budget", None)
            else:
                session.info["plan_preview_budget"] = previous
        call = call.model_copy(update={"params": model["resolvedParams"]})
        check = await DatabaseSubmissionChecker(session, user).run(
            action, {"params": call.params, "objKind": call.object_type, "objId": call.object_id})
    else:
        check = await DatabaseSubmissionChecker(session, user).run(
            action, {"params": call.params, "objKind": call.object_type, "objId": call.object_id})
        model = await extract_action(session, user, action, call)
    if forecast:
        expected, unknown, observations = await observe_effects(session, user, model, call.params,
            reserve_read=session.info.get("condition_reserve_read"))
    else:
        expected, unknown, observations = await observe_effects(session, user, model, call.params)
    result = {
        "applicable": check["passed"], "checks": check, "transitionContract": model,
        "observations": list(observations.values()), "expectedChanges": expected,
        "unmodelledEffects": unknown, "definitionVersion": call.version,
        "verification": [e["criterion"] for e in expected] or None,
        "coverage": "partial" if unknown else "declared_fields" if expected else "receipt_only",
        "observedAt": task_service.now().isoformat(), "hypothetical": True,
    }
    if forecast:
        from app.modules.semantics.bounded_process import run_bounded
        from app.modules.semantics.plan_validation import validate_grounded
        state = [{**observation, "objectId": object_id} for (_, object_id), observation in observations.items()]
        try:
            projection = await run_bounded(validate_grounded,
                ([{"id": "operation", "tool": "execute_action", "dependsOn": []}], {"operation": model}, state,
                 {"expression": {"kind": "literal", "value": True}, "planningStart": result["observedAt"]}), 15)
        except TimeoutError:
            projection = {"status": "timeout", "issues": [{"code": "PLAN_VALIDATION_TIMEOUT", "message": "操作推演超过15秒"}], "steps": []}
        projection.pop("predictedGoal", None)
        projection.pop("goalGuaranteedWithinModel", None)
        for scenario in projection.get("scenarios", []):
            scenario.pop("predictedGoal", None)
        if not check["passed"]:
            projection["status"] = "invalid"
            projection["issues"] = [{"code": "ACTION_PRECONDITION_FAILED", "message": row.get("fail", "当前提交条件未满足")} for row in check.get("failed", [])]
        result["projection"] = {**projection, "purpose": "operation_projection", "hypothetical": True}
        if result.get("externalWrite") and check["passed"] and projection.get("status") == "unverifiable":
            result["readyToExecute"] = True
            result["executionHint"] = (
                "前置提交条件已通过；外部写回动作无本地静态推演合同属正常现象，不阻断执行，"
                "请勿重复调用 inspect_operation，可直接提交 plan 执行 execute_action 并通过实时查询或 kind=connector 验收。"
            )
        if model.get("outcomes"):
            result["expectedChangesOnSuccess"] = result["expectedChanges"]
            result["expectedChanges"], result["verification"] = [], None
            result["coverage"] = "scenario_model"
    return result


async def inspect_office(session, user, task, arguments):
    from app.modules.qa.goal_runtime import uses_legacy_office
    if not uses_legacy_office(task.context["goalRuntime"]):
        raise AppError("此检查只适用于原任务合同", code="GOAL_TOOL_NOT_ALLOWED", status_code=403)
    from app.modules.office import service as office
    from app.modules.qa.goal_tools import OfficeCall

    call = OfficeCall.model_validate(arguments)
    config = task.context["goalRuntime"]
    if not any(
        s["objectType"] == "office.asset" and call.asset_id in s["objectIds"] for s in config["scope"]
    ):
        raise AppError(
            "设备不在原目标范围内",
            code="GOAL_WRITE_SCOPE",
            status_code=403,
            details={"suggestedScope": [{"objectType": "office.asset", "objectIds": [str(call.asset_id)]}]}
            if call.asset_id else None,
        )
    observed = await office.read_scope(
        session, user, {"assetIds": [call.asset_id]}, config.get("officeTargets")
    )
    ticket = observed["tickets"][call.asset_id]
    failed, changes = [], {}
    satisfied = office.operation_satisfied(call.operation, ticket, call.model_dump(by_alias=True))
    try:
        changes = (
            {}
            if satisfied
            else office.operation_effect(call.operation, ticket, call.model_dump(by_alias=True))
        )
        if call.operation == "assign_ticket" and not await office.members(session, codes=[call.assignee]):
            raise AppError("维修人当前没有办理权限", code="OFFICE_ASSIGNEE_INVALID")
    except AppError as error:
        failed.append({"name": "业务状态", "fail": error.message, "code": error.code})
    outcome = (
        "closed"
        if call.operation == "close_ticket"
        else "assigned"
        if call.operation == "assign_ticket"
        else "exists"
    )
    criterion = {
        "kind": "office_ticket",
        "assetIds": [call.asset_id],
        "outcome": outcome,
        "priority": changes.get("priority", ticket["priority"] if ticket else "low"),
        "assignee": call.assignee if call.operation == "assign_ticket" else None,
    }
    return {
        "applicable": not failed,
        "alreadySatisfied": satisfied,
        "checks": {"passed": not failed, "failed": failed},
        "expectedChanges": [
            {"field": k, "before": ticket.get(k) if ticket else None, "after": v} for k, v in changes.items()
        ],
        "before": observed,
        "verification": criterion if not failed else None,
        "coverage": "business_transition",
        "observedAt": task_service.now().isoformat(),
        "hypothetical": True,
        "waitForHuman": any(f["code"] == "OFFICE_HUMAN_EVIDENCE_REQUIRED" for f in failed),
    }


async def inspect(session, user, task, tool, arguments, *, forecast=False):
    if tool == "execute_action":
        return await inspect_action(session, user, arguments, forecast=forecast)
    if tool == "office_operation":
        return await inspect_office(session, user, task, arguments)
    raise AppError("请选择已建模的动作或办公操作", code="GOAL_TOOL_ARGUMENTS", status_code=422)


async def after_step(
    session, task, config, *, plan_step=None, source_step=None, effects=None, bootstrap=False, effect_states=None
):
    """Persist observation before advancing; it is independently reclaimable after a restart."""
    await task_service.add_agent_step(
        session,
        task,
        "goal_observe",
        {
            "planStepId": plan_step,
            "sourceStep": source_step,
            "effects": deepcopy(effects),
            "eventRevision": config.get("eventRevision", 0),
            "bootstrap": bootstrap,
            **({"effectStates": effect_states} if effect_states else {}),
        },
    )
    task.state, config["phase"] = "queued", "observing"


async def observe(session, user, task, parameters, reserve_read=None):
    from app.modules.qa.goal_runtime import verify

    result = await verify(session, user, task, reserve_read)
    effects = parameters.get("effects")
    revision = task.context["goalRuntime"].get("eventRevision", 0)
    effect_result = None
    if effects:
        states = (parameters.get("effectStates") or []) if parameters.get("eventRevision") == revision else []
        children = [
            await verify(session, user, task, reserve_read, criteria=spec,
                         state=states[index] if index < len(states) else {}, include_plan=False)
            for index, spec in enumerate(effects if isinstance(effects, list) else [effects])
        ]
        statuses = {child["status"] for child in children}
        effect_result = {
            "kind": "all",
            "children": children,
            "status": "unverifiable"
            if "unverifiable" in statuses
            else "pending"
            if "pending" in statuses
            else "satisfied",
        }
        due = [child["nextCheckAt"] for child in children if child.get("nextCheckAt")]
        if due:
            effect_result["nextCheckAt"] = min(due)
    if effect_result and parameters.get("sourceStep"):
        from sqlalchemy import select
        from app.modules.qa.task_models import QaTaskStep

        original = await session.scalar(
            select(QaTaskStep).where(
                QaTaskStep.task_id == task.id,
                QaTaskStep.kind == parameters["sourceStep"],
                QaTaskStep.goal_revision == task.goal_revision,
            )
        )
        effect_result = after_receipt(effect_result, (original.result or {}) if original else {})
    return {
        "goal": result,
        "effects": effect_result,
        "eventRevision": revision,
    }

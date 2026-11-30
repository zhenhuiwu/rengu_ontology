"""Thin adapters to existing business services; the task owns orchestration, services own effects."""

import json
from types import SimpleNamespace
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from app.common.auth import check_func
from app.core.errors import AppError, Conflict, Forbidden
from app.modules.qa import goal_reads, resource_catalog, task_service
from app.modules.qa.goal_contracts import Code, Input, ResourceKind, TriggerInput, discovery_schema
from app.modules.qa.metric_query import MetricQueryIn
from app.modules.qa.interface_query import InterfaceSearch

READ_TOOLS = {
    "search_resources",
    "explore_ontology",
    "inspect_readiness",
    "read_definition",
    "read_evidence",
    "read_scope",
    "search_members",
    "query_objects",
    "query_interface",
    "query_metric",
    "invoke_function",
    "submit_function",
    "query_relation",
    "fetch_connector",
    "evaluate_rule",
    "read_office",
    "inspect_state",
    "inspect_operation",
    "evaluate_condition",
    "read_condition_facts",
    "list_goal_triggers",
    "list_trigger_receipts",
}
WRITE_TOOLS = {"run_rule", "execute_action", "start_automation", "office_operation", "save_goal_trigger", "retire_goal_trigger"}


class ResourceCall(Input):
    id: Code
    version: str | int | None = None
    input: dict = Field(default_factory=dict)


class DefinitionRead(Input):
    kind: ResourceKind
    id: Code
    path: list[str] = Field(default_factory=list, max_length=12)
    offset: int = Field(default=0, ge=0, strict=True)
    version: str | int | None = None


class OfficeRead(Input):
    asset_ids: list[Code] = Field(default_factory=list, max_length=3)


class MetricCall(Input):
    id: Code
    version: str = Field(pattern=r"^v[1-9][0-9]{0,14}$")
    input: MetricQueryIn = Field(default_factory=MetricQueryIn)


class InterfaceCall(Input):
    id: Code
    version: int | None = Field(default=None, ge=1, strict=True)
    input: InterfaceSearch = Field(default_factory=InterfaceSearch)


class ActionCall(Input):
    id: Code
    version: str = Field(min_length=1, max_length=32)
    object_type: Code
    object_id: Code
    params: dict = Field(default_factory=dict)


class RuleCall(Input):
    id: Code
    version: int = Field(ge=1, strict=True)
    event_id: Code | None = None


class OfficeCall(Input):
    operation: Literal["open_ticket", "assign_ticket", "raise_priority", "close_ticket"]
    asset_id: Code
    assignee: Code | None = None
    priority: Literal["low", "normal", "high"] = "normal"
    title: str = Field(default="办公设备维修", min_length=1, max_length=200)


class InspectOperation(Input):
    tool: Literal["execute_action", "office_operation"]
    arguments: dict


class ConnectorFetch(Input):
    sys_code: Code
    op_code: Code
    inputs: dict = Field(default_factory=dict)
    bypass_cache: bool = Field(default=False, strict=True)


class GoalTriggerList(Input):
    page: int = Field(default=1, ge=1, le=100, strict=True)


class TriggerReceiptsList(Input):
    code: Code = Field(description="触发器编码（GT-...）")
    page: int = Field(default=1, ge=1, le=100, strict=True)


class RetireGoalTriggerCall(Input):
    code: Code = Field(description="待停用归档的触发器编码（GT-...）")
    version: int = Field(ge=1, strict=True, description="触发器当前版本号（从 list_goal_triggers 获取）")


class SaveGoalTriggerCall(TriggerInput):
    code: Code | None = Field(
        default=None,
        description="可选：更新已有触发器时填其编码（GT-...）并带 expectedVersion；新建时省略。",
    )


async def validate_call(session, user, tool, arguments):
    """Review the same fixed contracts without submitting a job or staging an action."""
    if tool == "inspect_readiness":
        from app.modules.qa.ontology_readiness import ReadinessQuery
        ReadinessQuery.model_validate(arguments)
    elif tool == "explore_ontology":
        from app.modules.qa.ontology_exploration import Neighborhood
        Neighborhood.model_validate(arguments)
    elif tool == "inspect_operation":
        call = InspectOperation.model_validate(arguments)
        await validate_call(session, user, call.tool, call.arguments)
    elif tool == "inspect_state":
        from app.modules.qa.goal_contracts import Acceptance
        if set(arguments) - {"criteria"}:
            raise AppError("状态核验仅接受criteria", code="GOAL_TOOL_ARGUMENTS", status_code=422)
        if arguments.get("criteria"):
            Acceptance.model_validate(arguments["criteria"])
    elif tool == "office_operation":
        call = OfficeCall.model_validate(arguments)
        if call.operation == "assign_ticket" and not call.assignee:
            raise AppError("指派步骤缺少已核实维修人", code="GOAL_TOOL_ARGUMENTS", status_code=422)
        if call.operation == "assign_ticket":
            from app.modules.office.service import members

            if not await members(session, codes=[call.assignee]):
                raise Conflict("方案维修人当前没有办理权限", code="OFFICE_ASSIGNEE_INVALID")
    elif tool == "execute_action":
        call = ActionCall.model_validate(arguments)
        await resource(session, user, "actions", call.id, call.version)
    elif tool in ("run_rule", "evaluate_rule"):
        RuleCall.model_validate(arguments)
    elif tool == "query_objects":
        goal_reads.ObjectQuery.model_validate(arguments)
    elif tool == "read_office":
        OfficeRead.model_validate(arguments)
    elif tool == "read_condition_facts":
        from app.modules.semantics.schemas import FactQuery
        FactQuery.model_validate(arguments)
    elif tool == "evaluate_condition":
        from app.modules.semantics.schemas import Evaluation
        if not isinstance(arguments.get("id"), str):
            raise AppError("请选择已发布业务条件", code="CONDITION_INVALID", status_code=422)
        Evaluation.model_validate({k: v for k, v in arguments.items() if k != "id"})
    elif tool == "query_relation":
        goal_reads.RelationQuery.model_validate(arguments)
    elif tool == "fetch_connector":
        ConnectorFetch.model_validate(arguments)
    elif tool == "list_goal_triggers":
        GoalTriggerList.model_validate(arguments)
    elif tool == "list_trigger_receipts":
        TriggerReceiptsList.model_validate(arguments)
    elif tool == "retire_goal_trigger":
        from app.modules.qa import goal_events

        call = RetireGoalTriggerCall.model_validate(arguments)
        row = await goal_events.own(session, user, call.code)
        if row.retired_at is not None:
            raise Conflict("触发器已停用归档", code="GOAL_TRIGGER_RETIRED")
        if row.lock_version != call.version:
            raise Conflict("触发器版本已变化，请先调用 list_goal_triggers 获取最新版本号", code="VERSION_CONFLICT")
    elif tool == "save_goal_trigger":
        from app.modules.qa import goal_events

        call = SaveGoalTriggerCall.model_validate(arguments)
        template_json = json.dumps(call.template.model_dump(mode="json", by_alias=True), ensure_ascii=False)
        if call.kind == "schedule":
            if call.interval_seconds is None:
                goal_events.validate_schedule(call.cron, call.timezone)
            else:
                # Still validate timezone for interval schedules.
                goal_events.validate_schedule("* * * * *", call.timezone)
            if goal_events.PLACEHOLDER.findall(template_json):
                raise AppError("定时目标模板不能包含事件字段占位符", code="GOAL_TEMPLATE_INVALID", status_code=422)
        else:
            schema = await goal_events.event_schema(session, user, call.event_type)
            await goal_events.validate_event_trigger(session, user, call, schema)
    elif tool in (
        "invoke_function",
        "submit_function",
        "start_automation",
        "query_metric",
        "query_interface",
    ):
        call = ResourceCall.model_validate(arguments)
        if tool in ("invoke_function", "submit_function"):
            import ast

            from app.contracts.functions import typed, version_snapshot
            from app.modules.functions.remote_schema import validate_value

            snapshot = await version_snapshot(session, user, call.id, call.version)
            if snapshot.get("runtimeMode", "local") == "local":
                from app.modules.functions.runtime import definition

                fn = definition(snapshot["code"], snapshot["name"])
                names = {arg.arg for arg in fn.args.args}
                required = {arg.arg for arg in fn.args.args[: len(fn.args.args) - len(fn.args.defaults)]}
                if set(call.input) - names or required - set(call.input):
                    raise AppError("函数入参缺失或含未声明字段", code="GOAL_TOOL_ARGUMENTS", status_code=422)
                for arg in fn.args.args:
                    if arg.arg in call.input:
                        typed(call.input[arg.arg], ast.unparse(arg.annotation) if arg.annotation else "Any")
            else:
                validate_value(call.input, snapshot["remote"]["inputSchema"], "input")
            if (tool == "submit_function") != (snapshot.get("runtimeMode") == "remote_job"):
                raise AppError(
                    "请选择与函数同步或异步模式匹配的工具", code="GOAL_TOOL_ARGUMENTS", status_code=422
                )
        elif tool == "start_automation":
            from app.modules.automation import service
            from app.modules.automation.plan import Plan, validate_inputs

            row = await service.definition(session, call.id)
            if not row.enabled or type(call.version) is not int or row.version != call.version:
                raise Conflict("流程版本已变化", code="GOAL_RESOURCE_CHANGED")
            plan = Plan.model_validate(row.definition)
            validate_inputs(plan, call.input)
            await service.validate_targets(session, user, plan, ancestors=(call.id,))
        elif tool == "query_metric":
            MetricCall.model_validate(arguments)
        else:
            InterfaceCall.model_validate(arguments)


def specs(*, legacy_office=False):
    from app.modules.qa.ontology_exploration import Neighborhood
    from app.modules.qa.ontology_readiness import ReadinessQuery
    tools = [
        {"name": "inspect_readiness", "description": "检查对象主键、定义和读取绑定，定位本体工程缺口；仅检查配置，不代表实际数据已核验。",
         "schema": ReadinessQuery.model_json_schema(by_alias=True)},
        {"name": "explore_ontology", "description": "从已知对象类型沿显式关系发现相邻对象、动作、条件、规则和事件。按nextCursor继续，随后按需读取定义或遍历实例。",
         "schema": Neighborhood.model_json_schema(by_alias=True)},
        {"name": "inspect_state", "description": "独立读取当前目标条件的实际状态和缺口；参数{}使用固定验收条件。"
         "可传criteria（验收条件合同）检验假设，假设不会替换原目标。未知证据不能当成否定。"},
        {"name": "inspect_operation", "description": "只读评估真实提交条件和已建模的预计变化；不执行。"
         "预计效果不是已发生事实；未建模的效果明确列出。", "schema": InspectOperation.model_json_schema(by_alias=True)},
        {
            "name": "search_resources",
            "description": "搜索已授权能力。query/kind/cursor可选，返回nextCursor时可继续。",
        },
        {
            "name": "read_definition",
            "description": "按kind/id读取定义。path和offset继续读取嵌套或后续定义页。",
            "schema": DefinitionRead.model_json_schema(by_alias=True),
        },
        {
            "name": "read_evidence",
            "description": "读取本目标已保存证据：{stepId,path:[],offset:0}；不传stepId时分页列出证据。",
        },
        {
            "name": "read_scope",
            "description": "按objectType和offset分页读取固定对象编号或已授权集合的当前成员。"
            "{$scope:对象类型}仍只引用固定编号，动态集合请读取当前成员后指定实际对象编号。",
        },
        {
            "name": "search_members",
            "description": "按姓名或编号搜索当前工作空间已开通账号的成员：{query,page}，返回nextPage时可继续。操作准入按对应能力核对。",
        },
        {"name": "query_objects", "schema": goal_reads.ObjectQuery.model_json_schema(by_alias=True)},
        {
            "name": "query_interface",
            "description": "{id, input:接口查询参数}",
            "schema": InterfaceCall.model_json_schema(by_alias=True),
        },
        {
            "name": "query_metric",
            "description": "{id, version:固定口径版本, input:指标查询参数}。仅关系聚合指标支持 groupBy/filters；普通公式指标请传空 groupBy 与 filters 查询总体值。",
            "schema": MetricCall.model_json_schema(by_alias=True),
        },
        {
            "name": "invoke_function",
            "description": "同步纯计算；输入字段和固定版本先从定义读取。",
            "schema": ResourceCall.model_json_schema(by_alias=True),
        },
        {
            "name": "submit_function",
            "description": "提交异步纯计算并保存jobId；在途或未知不得重发。已知失败仅按authorizedRetries授权重试。",
            "schema": ResourceCall.model_json_schema(by_alias=True),
        },
        {
            "name": "query_relation",
            "description": "integrity核对全关系完整性；"
            "navigate从明确对象范围沿已发布关系遍历，支持普通值关联及动态外部索引指针（dynamic_es_index/dynamic_iotdb_path，可带startTime/endTime/limitPerTarget），保留分页和历史时点。",
            "schema": goal_reads.RelationQuery.model_json_schema(by_alias=True),
        },
        {
            "name": "fetch_connector",
            "description": "调用当前本体已启用的只读外部连接器操作（仅允许 purpose=fetch），获取实时态势、归档帧或其他外部只读数据，不产生写入副作用。",
            "schema": ConnectorFetch.model_json_schema(by_alias=True),
        },
        {
            "name": "evaluate_rule",
            "description": "只评估已发布规则，不产生告警或业务效果。",
            "schema": RuleCall.model_json_schema(by_alias=True),
        },
        {
            "name": "run_rule",
            "description": "执行范围内的已授权规则效果。",
            "schema": RuleCall.model_json_schema(by_alias=True),
        },
        {
            "name": "execute_action",
            "description": "遵守动作策略执行，需审批时等待原运行。",
            "schema": ActionCall.model_json_schema(by_alias=True),
        },
        {
            "name": "start_automation",
            "description": "启动明确版本的已有流程，复用其分支、并行、循环、函数和补偿。",
            "schema": ResourceCall.model_json_schema(by_alias=True),
        },
        {
            "name": "list_goal_triggers",
            "description": "查看当前账号已创建的持续监测触发器（事件触发或定时触发）及其编号、版本号与状态，避免重复创建。",
            "schema": GoalTriggerList.model_json_schema(by_alias=True),
        },
        {
            "name": "list_trigger_receipts",
            "description": "分页查看指定持续监测触发器的历史触发回执（含事件编号、新建/合并的目标编号、过滤/限流/阻塞原因），用于排查哨兵为何触发或未触发。",
            "schema": TriggerReceiptsList.model_json_schema(by_alias=True),
        },
        {
            "name": "save_goal_trigger",
            "description": "创建或更新持续监测触发器（事件触发 kind=event 或定时/周期触发 kind=schedule，支持五段 cron 或 intervalSeconds 秒级周期）。每次匹配已发布业务事件或到达计划时间时，系统自动按 template 启动新目标。须放入 plan 中执行，并配 kind=trigger 验收。",
            "schema": discovery_schema(
                SaveGoalTriggerCall.model_json_schema(by_alias=True),
                legacy_office=legacy_office,
            ),
        },
        {
            "name": "retire_goal_trigger",
            "description": "停用并软删除归档指定的持续监测触发器（需先通过 list_goal_triggers 获取准确 code 与 version）。须放入 plan 中执行，并配 kind=trigger（triggerCode=code, op=eq, expected=false）验收。",
            "schema": RetireGoalTriggerCall.model_json_schema(by_alias=True),
        },
        {"name": "evaluate_condition", "description": "按固定版本核验可复用业务条件，返回真假、未知、冲突及原始事实证据。参数{id,version,objectId}；先读取conditions定义。"},
        {"name": "read_condition_facts", "description": "分页读取当前身份持续维护的条件事实，参数{id,after?,size?}。只有current可作为有效推导，pending/stale/blocked均为未知。验收业务效果继续调用evaluate_condition独立读取。"},
        {"name": "read_office", "description": "读取办公设备版本和原工单。可指定已发现或事件指向的assetIds；省略时读取目标范围，不扩大写入授权。",
         "schema": OfficeRead.model_json_schema(by_alias=True)},
        {
            "name": "office_operation",
            "description": "办公服务仅提供open_ticket/assign_ticket/raise_priority/close_ticket；"
            "维修反馈和验收必须由人提交。",
            "schema": OfficeCall.model_json_schema(by_alias=True),
        },
    ]

    if not legacy_office:
        tools = [item for item in tools if item["name"] not in ("read_office", "office_operation")]
        inspection = next(item for item in tools if item["name"] == "inspect_operation")
        inspection["schema"]["properties"]["tool"] = {"const": "execute_action", "type": "string"}
    return tools


def check_task_tool(config, tool, arguments):
    from app.modules.qa.goal_runtime import uses_legacy_office

    requested = arguments.get("tool") if tool == "inspect_operation" else tool
    if requested in ("read_office", "office_operation") and not uses_legacy_office(config):
        raise Forbidden("此工具只用于兼容原任务合同，请使用已发布本体能力", code="GOAL_TOOL_NOT_ALLOWED")


async def resource(session, user, kind, code, version=None):
    value = await resource_catalog.definition(session, user, kind, code)
    if (
        version is not None
        and str(value.get("version")) != str(version)
        and kind in ("actions", "rules", "automations", "interfaces")
    ):
        raise Conflict("能力版本已变化，请读取新定义并重新规划", code="GOAL_RESOURCE_CHANGED")
    return value


async def rule(session, user, arguments, *, execute=False, scope=None, goal_origin=None, approved_members=None):
    from app.core import clock
    from app.modules.dynamic.rule_runtime import run_rule
    from app.modules.dynamic.rules_models import Rule, RuleScheduleRun, RuleStatus
    from app.modules.versioning.repo import ReleaseRepo

    body = RuleCall.model_validate(arguments)
    check_func(user, "rules", "manage" if execute else "view")
    await resource(session, user, "rules", body.id, body.version)
    row = await session.scalar(select(Rule).where(Rule.code == body.id))
    release = await ReleaseRepo(session).latest()
    definition = ((release.snapshot or {}).get("rules") or {}).get(body.id) if release else None
    if not definition or row.status == RuleStatus.disabled or definition.get("version") != body.version:
        raise Conflict("规则没有匹配的正式发布版本", code="GOAL_RESOURCE_CHANGED")
    trigger = definition.get("trigger") or {}
    if trigger.get("kind") == "事件":
        if not body.event_id:
            raise AppError("事件规则需要真实历史事件编号", code="RULE_EVENT_REQUIRED", status_code=422)
        if execute:
            from app.modules.dynamic.event_rule_runtime import dispatch
            from app.modules.event.models import Event
            from app.modules.qa.goal_runtime import in_scope

            event = await session.scalar(select(Event).where(Event.code == body.event_id))
            if event is None or not await in_scope(session, user, scope or [], event.obj_kind, event.object_id,
                                                   approved_members=approved_members):
                raise Forbidden("事件对象超出目标授权范围")
            return await dispatch(
                session, user, rule_code=row.code, event_id=body.event_id, goal_origin=goal_origin
            )
        mode = "events"
    else:
        mode = "snapshot"
    scope_ids = []
    for item in scope or []:
        if item["objectType"] != definition["objKind"]:
            continue
        if item.get("dynamic"):
            from app.modules.delivery.collections import identities

            if reserve := session.info.get("condition_reserve_read"):
                await reserve()
            _, ids = await identities(session, user, item["collection"], item["objectType"])
            if approved_members is not None:
                approved = set(approved_members.get(item["collection"]["id"], []))
                ids = [oid for oid in ids if oid in approved]
        else:
            ids = item["objectIds"]
        scope_ids.extend(str(i) for i in ids)
    evaluation = await run_rule(
        session,
        user,
        definition,
        definition,
        SimpleNamespace(mode=mode, range="30d", anchor=None, page=1, size=200),
        internal=execute,
        object_ids=scope_ids if scope else None,
        event_ids=[body.event_id] if body.event_id else None,
    )
    if not execute:
        return {k: v for k, v in evaluation.items() if not k.startswith("_")}
    from app.modules.dynamic.scheduler import create_alerts, fingerprint

    if trigger.get("runAsUserId") != user.id or trigger.get("enabled") is not True:
        raise Forbidden("规则执行身份或启用状态不匹配")
    allowed = set(scope_ids)
    matches = [m for m in evaluation.pop("_matches", []) if str(m["objId"]) in allowed]
    at = clock.now()
    run = RuleScheduleRun(
        rule_id=row.id,
        rule_version=row.version,
        release_id=release.id,
        scheduled_at=at,
        started_at=at,
        state="running",
        definition=definition,
        permission_fingerprint=fingerprint(user),
        created_by=user.id,
    )
    session.add(run)
    await session.flush()
    counts = await create_alerts(session, user, row, run, matches, goal_origin=goal_origin)
    run.state, run.finished_at = ("partial" if evaluation["unknown"] else "done"), clock.now()
    result = {
        "status": run.state,
        "runId": run.id,
        **counts,
        "scopeMatched": len(matches),
        **{k: evaluation[k] for k in ("ranAt", "candidates", "evaluated", "unknown", "would")},
    }
    run.result = result
    return result


async def execute(session, user, task, step, tool, arguments, operation_key):
    from app.modules.qa import goal_runtime

    config = task.context["goalRuntime"]
    check_task_tool(config, tool, arguments)
    if tool == "inspect_readiness":
        from app.modules.qa.ontology_readiness import inspect
        return await inspect(session, user, arguments)
    if tool == "explore_ontology":
        from app.modules.qa.ontology_exploration import explore
        result = await explore(session, user, arguments)
        settings = await goal_runtime.profile(session, user)
        for item in result["items"]:
            if item["kind"] in ("actions", "rules"):
                item["executionAllowed"] = item["id"] in settings.definition.get(item["kind"], [])
        return result
    if tool == "read_condition_facts":
        from app.modules.semantics.maintenance import facts
        from app.modules.semantics.schemas import FactQuery
        call = FactQuery.model_validate(arguments)
        return await facts(session, user, call.id, after=call.after, size=call.size,
                           reserve_read=session.info.get("condition_reserve_read"))
    if tool == "evaluate_condition":
        from app.modules.semantics.service import evaluate
        await validate_call(session, user, tool, arguments)
        return await evaluate(session, user, arguments["id"], arguments["version"], arguments["objectId"],
                              reserve_read=session.info.get("condition_reserve_read"))
    if tool == "inspect_state":
        from app.modules.qa.goal_contracts import Acceptance
        await validate_call(session, user, tool, arguments)
        criteria = Acceptance.model_validate(arguments["criteria"]).model_dump(mode="json", by_alias=True) if arguments.get("criteria") else None
        from app.modules.qa.goal_world import specification
        result = await goal_runtime.verify(session, user, task, reserve_read=session.info.get("condition_reserve_read"), criteria=criteria,
            state={} if criteria else config.get("acceptanceState", {}), include_plan=criteria is None)
        return {**result, "hypothesis": criteria is not None, "specification": criteria or specification(config),
                "eventRevision": config.get("eventRevision", 0)}
    if tool == "inspect_operation":
        from app.modules.qa.goal_world import inspect
        call = InspectOperation.model_validate(arguments)
        await validate_call(session, user, call.tool, call.arguments)
        return await inspect(session, user, task, call.tool, call.arguments, forecast=True)
    dependency_kind = {"query_interface": "interfaces", "query_relation": "relations"}.get(tool)
    if dependency_kind:
        prior = config.get("dependencies", {}).get(dependency_kind + ":" + str(arguments.get("id")))
        current = await resource_catalog.definition(session, user, dependency_kind, arguments.get("id"))
        if prior and prior.get("version") != current["resourceVersion"]:
            raise Conflict(
                "所选接口或关系定义已变化，请重新读取并规划未执行步骤", code="GOAL_RESOURCE_CHANGED"
            )
    if tool not in READ_TOOLS | WRITE_TOOLS:
        raise Forbidden("目标不支持此工具", code="GOAL_TOOL_NOT_ALLOWED")
    if await goal_runtime.is_write(session, tool, arguments):
        await goal_runtime.authorize_write(session, user, task, tool, arguments)
    if tool == "search_resources":
        if set(arguments) - {"query", "kind", "cursor"}:
            raise AppError("资源搜索参数不受支持", code="VALIDATION_FAILED", status_code=422)
        result = await resource_catalog.search(
            session,
            user,
            arguments.get("query", ""),
            kind=arguments.get("kind"),
            cursor=arguments.get("cursor"),
        )
        settings = await goal_runtime.profile(session, user)
        for item in result["items"]:
            if item["kind"] in ("actions", "rules", "automations"):
                item["executionAllowed"] = item["id"] in settings.definition.get(item["kind"], [])
        return result
    if tool == "read_definition":
        DefinitionRead.model_validate(arguments)
        result = await resource_catalog.read(
            session,
            user,
            arguments["kind"],
            arguments["id"],
            path=arguments.get("path", []),
            offset=arguments.get("offset", 0),
            version=arguments.get("version"),
        )
        if arguments["kind"] in ("actions", "rules", "automations"):
            settings = await goal_runtime.profile(session, user)
            result["executionAllowed"] = arguments["id"] in settings.definition.get(arguments["kind"], [])
        return result
    if tool == "read_evidence":
        from app.modules.qa.resource_discovery import read_value
        from app.modules.qa.task_models import QaTaskStep

        if set(arguments) - {"stepId", "path", "offset"}:
            raise AppError("证据读取参数不受支持", code="VALIDATION_FAILED", status_code=422)
        statement = select(QaTaskStep).where(
            QaTaskStep.task_id == task.id, QaTaskStep.state == "completed", QaTaskStep.result.is_not(None)
        )
        offset = arguments.get("offset", 0)
        if type(offset) is not int or offset < 0:
            raise AppError("证据页码无效", code="VALIDATION_FAILED", status_code=422)
        if not arguments.get("stepId"):
            records = list(
                await session.scalars(
                    statement.where(QaTaskStep.goal_revision == task.goal_revision)
                    .order_by(QaTaskStep.id)
                    .offset(offset)
                    .limit(11)
                )
            )
            return {
                "items": [
                    {"id": s.kind, "operation": s.operation, "arguments": goal_runtime.compact(s.params)}
                    for s in records[:10]
                ],
                "nextOffset": offset + 10 if len(records) > 10 else None,
            }
        record = await session.scalar(statement.where(QaTaskStep.kind == arguments["stepId"]))
        if record is None:
            raise AppError("证据不存在或尚未完成", code="GOAL_EVIDENCE_MISSING", status_code=404)
        await goal_runtime.revision_access(session, user, task, record.goal_revision)
        return read_value(
            record.result,
            section="evidence",
            resource_id=record.kind,
            fingerprint=str(task.goal_revision),
            path=arguments.get("path", []),
            offset=offset,
        )
    if tool == "read_scope":
        if (
            set(arguments) - {"objectType", "offset"}
            or type(arguments.get("offset", 0)) is not int
            or arguments.get("offset", 0) < 0
        ):
            raise AppError("范围读取参数无效", code="VALIDATION_FAILED", status_code=422)
        object_type, start = arguments.get("objectType"), arguments.get("offset", 0)
        total, ids = 0, []
        for scope in config["scope"]:
            if scope["objectType"] != object_type:
                continue
            offset, size = max(0, start - total), 50 - len(ids)
            if scope.get("dynamic"):
                from app.modules.delivery.collections import identity_page

                if reserve := session.info.get("condition_reserve_read"):
                    await reserve()
                batch, count = await identity_page(session, user, scope["collection"], object_type, offset=offset, size=size)
            else:
                count = len(scope["objectIds"])
                batch = scope["objectIds"][offset : offset + size]
            ids.extend(batch)
            total += count
        return {
            "objectType": object_type,
            "objectIds": ids,
            "total": total,
            "nextOffset": start + 50 if start + 50 < total else None,
        }
    if tool == "search_members":
        from app.modules.admin.permissions import workspace_member_query
        from sqlalchemy import func

        if (
            set(arguments) - {"query", "page"}
            or type(arguments.get("page", 1)) is not int
            or not 1 <= arguments.get("page", 1) <= 10000
        ):
            raise AppError("人员查询参数无效", code="VALIDATION_FAILED", status_code=422)
        if not isinstance(arguments.get("query", ""), str) or len(arguments.get("query", "")) > 100:
            raise AppError("人员搜索文本最多100字", code="VALIDATION_FAILED", status_code=422)
        query, page = arguments.get("query", ""), arguments.get("page", 1)
        statement = workspace_member_query(session, query)
        total = int(await session.scalar(select(func.count()).select_from(statement.order_by(None).subquery())) or 0)
        rows = await session.execute(statement.offset((page - 1) * 20).limit(20))
        return {"query": query, "items": [{"id": code, "name": name} for code, name in rows],
                "total": total, "page": page, "size": 20, "nextPage": page + 1 if page * 20 < total else None}
    if tool == "query_objects":
        await resource(session, user, "objects", arguments.get("objectType"))
        return await goal_reads.objects(session, user, arguments)
    if tool == "query_relation":
        body = goal_reads.RelationQuery.model_validate(arguments)
        if body.mode == "navigate":
            return await goal_reads.relation(session, user, arguments)
        from app.modules.qa.task_tools import inspect_relation

        if set(arguments) - {"id", "mode"}:
            raise AppError("关系查询需要唯一关系编号", code="VALIDATION_FAILED", status_code=422)

        async def reserved():
            return None

        return await inspect_relation(
            session, user, {"relationId": arguments["id"]}, reserved, aggregate=True
        )
    if tool == "fetch_connector":
        from app.common.ontology import require_ontology_id
        from app.core.schema_probe import relation_exists
        from app.modules.integration.models import ExtSystem, ExtSystemStatus
        from app.modules.integration.protocol_transports import ExtOperation, execute_connector_operation

        check_func(user, "external-systems", "view")
        call = ConnectorFetch.model_validate(arguments)
        if not await relation_exists(session, "public.ext_operation"):
            raise AppError("当前工作空间尚未启用外部连接器操作表", code="CONNECTOR_UNAVAILABLE", status_code=422)
        oid = require_ontology_id(session)
        sys_row = await session.scalar(
            select(ExtSystem).where(
                ExtSystem.ontology_id == oid,
                ExtSystem.code == call.sys_code,
                ExtSystem.status != ExtSystemStatus.disabled,
            )
        )
        if sys_row is None:
            raise AppError(f"外部连接器不存在或已停用：{call.sys_code}", code="CONNECTOR_NOT_FOUND", status_code=422)
        op_row = await session.scalar(
            select(ExtOperation).where(
                ExtOperation.ontology_id == oid,
                ExtOperation.sys_id == sys_row.id,
                ExtOperation.code == call.op_code,
                ExtOperation.status == "active",
            )
        )
        if op_row is None:
            raise AppError(f"外部操作不存在或已停用：{call.sys_code}.{call.op_code}", code="CONNECTOR_OP_NOT_FOUND", status_code=422)
        if op_row.purpose != "fetch":
            raise Forbidden(
                f"fetch_connector 仅允许调用只读操作（purpose=fetch），禁止触发 {op_row.purpose}",
                code="CONNECTOR_WRITE_FORBIDDEN",
            )
        res = await execute_connector_operation(
            session,
            user,
            call.sys_code,
            call.op_code,
            call.inputs,
            caller_kind="goal_runtime",
            bypass_cache=call.bypass_cache,
        )
        return {"sysCode": call.sys_code, "opCode": call.op_code, **res}
    if tool == "list_goal_triggers":
        from app.modules.qa import goal_events

        body = GoalTriggerList.model_validate(arguments)
        return await goal_events.listing(session, user, page=body.page)
    if tool == "list_trigger_receipts":
        from app.modules.qa import goal_events

        body = TriggerReceiptsList.model_validate(arguments)
        return await goal_events.receipts(session, user, body.code, page=body.page)
    if tool == "save_goal_trigger":
        from app.modules.qa import goal_events

        body = SaveGoalTriggerCall.model_validate(arguments)
        raw = body.model_dump(mode="json", by_alias=True, exclude={"code"})
        saved = await goal_events.save(session, user, raw, key=operation_key, code=body.code)
        return {
            "status": "succeeded",
            "trigger": saved,
            "triggerCode": saved["id"],
            "observedAt": task_service.now().isoformat(),
        }
    if tool == "retire_goal_trigger":
        from app.modules.qa import goal_events

        body = RetireGoalTriggerCall.model_validate(arguments)
        res = await goal_events.retire(session, user, body.code, body.version)
        return {
            "status": "succeeded",
            "triggerCode": body.code,
            **res,
            "observedAt": task_service.now().isoformat(),
        }
    if tool in ("query_interface", "query_metric", "invoke_function", "submit_function", "start_automation"):
        call = ResourceCall.model_validate(arguments)
        kind = {
            "query_interface": "interfaces",
            "query_metric": "metrics",
            "invoke_function": "functions",
            "submit_function": "functions",
            "start_automation": "automations",
        }[tool]
        definition = await resource(session, user, kind, call.id, call.version)
        if tool == "query_interface":
            typed_call = InterfaceCall.model_validate(arguments)
            return await goal_reads.interface(
                session,
                user,
                typed_call.id,
                typed_call.input.model_dump(mode="json", by_alias=True, exclude_unset=True),
            )
        if tool == "query_metric":
            typed_call = MetricCall.model_validate(arguments)
            return await goal_reads.metric(
                session,
                user,
                typed_call.id,
                {
                    **typed_call.input.model_dump(mode="json", by_alias=True, exclude_unset=True),
                    "metricVersion": typed_call.version,
                },
            )
        if not call.version:
            raise AppError("调用需要明确版本", code="VALIDATION_FAILED", status_code=422)
        origin = {
            "kind": "goal",
            "runId": task.code,
            "stepId": str(step.id),
            "goalRuntime": goal_runtime.origin(task, step),
        }
        if tool == "invoke_function":
            from app.modules.functions.schemas import TestIn
            from app.modules.machine.router import function_invoke

            check_func(user, "functions", "view")
            if definition.get("runtimeMode") == "remote_job":
                raise AppError("此函数须提交持久异步任务", code="FUNCTION_ASYNC_REQUIRED", status_code=409)
            session.info["function_origin"] = origin
            return await function_invoke(
                call.id, TestIn(input=call.input, version=call.version), session, user
            )
        if tool == "submit_function":
            from app.modules.functions import jobs

            job = await jobs.create(
                session, user, call.id, call.version, call.input, operation_key, origin=origin
            )
            return {
                "resource": {"kind": "function", "id": job.code},
                "status": job.state,
                "receipt": jobs.public(job),
                "waiting": True,
            }
        from app.modules.automation import service

        if type(call.version) is not int or call.version < 1:
            raise AppError("流程版本须使用定义中的整数版本", code="VALIDATION_FAILED", status_code=422)
        run = await service.start(
            session, user, call.id, call.version, call.input, operation_key, origin=origin
        )
        return {"resource": {"kind": "automation", "id": run.code}, "status": run.state, "waiting": True}
    if tool in ("evaluate_rule", "run_rule"):
        approved_members = (config.get("approvedCollectionMembers", {})
                            if tool == "run_rule" and config.get("authorization") == "approved_plan" else None)
        return await rule(
            session,
            user,
            arguments,
            execute=tool == "run_rule",
            scope=config["scope"],
            goal_origin=goal_runtime.origin(task, step),
            approved_members=approved_members,
        )
    if tool == "execute_action":
        from app.modules.automation.runner import action_service
        from app.modules.dynamic.schemas import StageIn
        from app.modules.qa.task_actions import _receipt

        call = ActionCall.model_validate(arguments)
        await resource(session, user, "actions", call.id, call.version)
        from app.modules.semantics.simulation_contract import action_window
        window = await action_window(session, arguments)
        if window.get("notBefore") and task_service.now() < window["notBefore"]:
            raise Conflict("尚未到达本步骤的开始时间", code="GOAL_TIME_WINDOW_PENDING")
        if window.get("deadline") and task_service.now() >= window["deadline"]:
            raise Conflict("本步骤已超过声明的完成时间窗口，停止新派发", code="GOAL_TIME_WINDOW_EXPIRED")
        from app.modules.action.models import ActionType
        from app.modules.action.sections import action_def
        from app.modules.dynamic.models import ActionStatus
        from app.modules.integration.action_edits import CREATE_PLACEHOLDER_ID, is_create_only_action

        act_row = await session.scalar(select(ActionType).where(ActionType.code == call.id))
        create_only = bool(act_row is not None and is_create_only_action(action_def(act_row)))
        stage_obj_id = CREATE_PLACEHOLDER_ID if create_only else call.object_id
        stage_obj_label = "新建对象" if create_only else call.object_id
        service = await action_service(session, user)
        run, created = await service.stage(
            StageIn(
                type_id=call.id,
                source={"type": "手动"},
                obj_kind=call.object_type,
                obj_id=stage_obj_id,
                obj_label=stage_obj_label,
                params=json.dumps(call.params, ensure_ascii=False),
                idempotency_key=operation_key,
            ),
            expected_type_version=call.version,
            goal_origin=goal_runtime.origin(task, step),
        )
        step.result = {"resource": {"kind": "action", "id": run.code}, "runId": run.code, "waiting": True}
        await session.flush()
        if created:
            run = await service.apply_policy(run)
            meta = service.catalog.action_meta(call.id) or {}
            if (
                run.status == ActionStatus.staged
                and config.get("authorization") == "approved_plan"
                and service.policy_mode != "suggest"
                and run.confirmer == user.id
                and meta.get("approvalRequired") is False
            ):
                run = await service.confirm(run.code)
        receipt = await _receipt(service, run)
        return {
            "resource": {"kind": "action", "id": run.code},
            "runId": run.code,
            "status": receipt["outcome"],
            "receipt": receipt,
            "waiting": receipt["outcome"] != "succeeded",
        }
    from app.modules.office import service as office

    if tool == "read_office":
        body = OfficeRead.model_validate(arguments)
        assets = body.asset_ids or [
            code
            for scope in config["scope"]
            if scope["objectType"] == "office.asset"
            for code in scope["objectIds"]
        ]
        if not assets:
            raise Conflict(
                "尚未选择办公设备范围，不能把空范围当作没有设备；请先查询已发布资产对象或请用户选择设备",
                code="GOAL_WRITE_SCOPE",
            )
        return await office.read_scope(
            session, user, {"assetIds": assets}, config.get("officeTargets"), use_active_when_unbound=True
        )
    call = OfficeCall.model_validate(arguments)
    if call.operation not in office.OPERATIONS:
        raise Forbidden("AI不能提交人工维修或验收结果", code="OFFICE_TOOL_NOT_ALLOWED")
    observed = await office.scope(
        session,
        user,
        {"assetIds": [call.asset_id]},
        {call.asset_id: config["officeTargets"][call.asset_id]}
        if config.get("officeTargets", {}).get(call.asset_id)
        else None,
    )
    ticket = observed["tickets"][call.asset_id]
    satisfied = office.operation_satisfied(call.operation, ticket, call.model_dump(by_alias=True))
    if satisfied:
        return {
            "status": "succeeded",
            "ticket": ticket,
            "alreadySatisfied": True,
            "observedAt": task_service.now().isoformat(),
        }
    payload = {
        "assetId": call.asset_id,
        "ticketId": ticket["id"] if ticket else None,
        "expectedVersion": ticket["version"] if ticket else None,
    }
    if call.operation == "open_ticket":
        payload.update(title=call.title, priority=call.priority)
    elif call.operation == "assign_ticket":
        payload["assignee"] = call.assignee
    elif call.operation == "raise_priority":
        payload["priority"] = call.priority
    elif not ticket or ticket["status"] != "verified":
        if ticket is None:
            raise Conflict("请先建立工单后再等待维修反馈", code="OFFICE_TICKET_REQUIRED")
        return {
            "waiting": True,
            "deferred": True,
            "resource": {"kind": "office_feedback", "id": ticket["id"]},
            "status": "waiting_feedback",
            "arguments": arguments,
        }
    previous_origin = session.info.get("goal_event_origin")
    session.info["goal_event_origin"] = {
        "taskId": task.code,
        "triggerChain": (task.context.get("origin") or {}).get("triggerChain", []),
    }
    try:
        return await office.execute(session, user, call.operation, payload, operation_key)
    finally:
        session.info["goal_event_origin"] = previous_origin

"""Materialize a live operation page from the user's retained, structured work."""
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import ConfigDict, Field, TypeAdapter, ValidationError, model_validator
from sqlalchemy import select

from app.common.auth import CurrentUserDep, check_func, require_func
from app.common.context import ViewContextDep
from app.common.ontology import require_ontology_id
from app.core.errors import AppError, Conflict, Forbidden, NotFound
from app.core.schema import ApiModel
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.ontology_algebra.ast import ObjectSetExpr
from app.modules.qa import page_execution, pages_api, retained, service, task_service
from app.modules.qa.models import PageSourceKind, QaPage, QaTurn, TurnKind, TurnStatus
from app.modules.qa.schemas import PageFullOut, WorkshopConfig
from app.modules.qa.task_models import QaTaskStep
from app.modules.qa.workshop_config import expression_type, workshop_catalog

router = APIRouter(dependencies=[Depends(require_func("qa-pages", "view")), Depends(require_func("qa-workbench", "view"))])
ResourceId = Annotated[str, Field(min_length=1, max_length=128)]
EXPRESSION = TypeAdapter(ObjectSetExpr)
READ_TOOLS = {"query_objects", "query_object_set", "query_relation"}


class FromWorkbench(ApiModel):
    model_config = ConfigDict(extra="forbid")
    turn_id: ResourceId | None = None
    task_id: ResourceId | None = None

    @model_validator(mode="after")
    def one_origin(self):
        if bool(self.turn_id) == bool(self.task_id):
            raise ValueError("请选择一个问答轮次或目标任务")
        return self


def read_source(tool, args, catalog):
    """Preserve the executed predicate tree. Pagination and aggregate output are views of that set."""
    if tool not in READ_TOOLS or not isinstance(args, dict):
        return None
    if args.get("asOf") or args.get("as_of"):
        raise Conflict("原查询是历史快照，请先查询当前对象再生成操作页", code="WORKSHOP_HISTORICAL_SOURCE")
    if tool == "query_objects" and args.get("objectType"):
        return {k: args[k] for k in ("objectType", "kw", "filters", "objectIds") if k in args}
    if tool == "query_relation" and args.get("mode") == "navigate" and args.get("objectType"):
        # The starting set is the actionable master; its configured link reproduces the related detail.
        return {"objectType": args["objectType"], "filters": args.get("sourceFilters", {}),
                "kw": args.get("sourceKw", ""), "objectIds": args.get("objectIds", []), "_relationId": args.get("id")}
    if tool == "query_object_set" and isinstance(args.get("expression"), dict):
        expr = args["expression"]
        if expr.get("kind") == "base":
            return {"objectType": expr["objectType"]}
        if expr.get("kind") == "filter" and (expr.get("source") or {}).get("kind") == "base":
            return {"objectType": expr["source"]["objectType"],
                    **{k: expr[k] for k in ("kw", "filters", "objectIds") if k in expr}}
        return {"objectType": expression_type(EXPRESSION.validate_python(expr), catalog), "expression": expr}
    return None


def action_source(kind, identity):
    if isinstance(kind, str) and kind:
        return {"objectType": kind, **({"objectIds": [str(identity)]} if identity not in (None, "", "__new__") else {})}
    return None


async def run_source(session, user, run_id):
    from app.modules.dynamic.models import ActionRun
    from app.modules.dynamic.row_scope import scoped_instances

    check_func(user, "action-center", "view")
    stmt = select(ActionRun).where(ActionRun.code == run_id, ActionRun.deleted_at.is_(None))
    run = await session.scalar(await scoped_instances(session, stmt, user, ActionRun.obj_kind, ActionRun.obj_id))
    source = action_source(run.obj_kind, run.obj_id) if run else None
    if source:
        source["_actionId"] = run.action_type_code
    return source


async def from_turn(session, user, code, catalog):
    from app.modules.qa.workshop_query_source import legacy_turn_source

    turn = await session.scalar(select(QaTurn).where(QaTurn.code == code, QaTurn.ontology_id == user.ontology_id))
    if turn is None or turn.is_seed or turn.status != TurnStatus.done or turn.kind not in (TurnKind.answer, TurnKind.empty):
        raise NotFound("没有可固化的原问答")
    await retained.authorize_history(session, user, turn)
    answer = (turn.snapshot or {}).get("answer") or {}
    reads = answer.get("discoveryReads") or []
    index = answer.get("workshopReadIndex")
    action = answer["action"] if isinstance(answer.get("action"), dict) else {}
    stage = action.get("stage") or {}
    target = stage.get("objKind")
    if type(index) is int and 0 <= index < len(reads) and not target:
        chosen = reads[index]
        if chosen["tool"] == "query_plan":
            return await legacy_turn_source(session, user, turn, catalog)
        return read_source(chosen["tool"], chosen.get("arguments"), catalog)
    if not target and (answer.get("queryExecution") or {}).get("kind") == "federated-query-v1":
        return await legacy_turn_source(session, user, turn, catalog)
    for item in reversed(reads):
        args = item.get("arguments") or {}
        if args.get("asOf") or args.get("as_of"):
            continue
        src = read_source(item.get("tool"), item.get("arguments"), catalog)
        if src and (not target or src["objectType"] == target):
            if target:
                src["_actionId"] = stage.get("typeId") or action.get("type")
            return src
    if target:
        return {**action_source(target, stage.get("objId")), "_actionId": stage.get("typeId") or action.get("type")}
    if action.get("runId"):
        return await run_source(session, user, action["runId"])
    return await legacy_turn_source(session, user, turn, catalog)


async def dynamic_goal_expression(session, user, object_type, scopes):
    from app.modules.delivery.collections import definition

    base = {"kind": "base", "objectType": object_type}
    expressions = []
    fixed = list(dict.fromkeys(str(oid) for item in scopes if not item.get("dynamic")
                               for oid in item.get("objectIds", [])))
    if fixed:
        expressions.append({"kind": "filter", "source": base, "objectIds": fixed})
    for item in scopes:
        if not item.get("dynamic"):
            continue
        ref = item["collection"]
        row = await definition(session, user, ref["id"], version=ref["version"], object_type=object_type)
        query = row.definition["query"]
        expressions.append({"kind": "filter", "source": base, "filters": query.get("filters", {}),
                            "kw": query.get("kw", ""), "objectIds": row.definition.get("ids", [])})
    while len(expressions) > 1:
        expressions = [
            {"kind": "union", "left": expressions[i], "right": expressions[i + 1]}
            if i + 1 < len(expressions) else expressions[i] for i in range(0, len(expressions), 2)
        ]
    return expressions[0]


async def from_task(session, user, task, catalog):
    if (task.ontology_id != user.ontology_id or task.tenant_id != user.tenant_id
            or task.data_purpose != session.info.get("data_purpose")):
        raise Forbidden("目标任务不在当前工作空间、身份或数据用途范围")
    public = await task_service.public(session, user, task)
    if public.get("evidenceUnavailable"):
        raise Forbidden(public["evidenceUnavailable"])
    scopes = (public.get("goalRuntime") or {}).get("scope") or []
    proposal = public.get("pendingAction") or public.get("suggestedAction") or {}
    action = proposal.get("input") or {}
    preferred = action.get("objKind") or (scopes[0]["objectType"] if scopes else None)
    source = None
    stmt = select(QaTaskStep).where(QaTaskStep.task_id == task.id, QaTaskStep.goal_revision == task.goal_revision,
        QaTaskStep.state == "completed").order_by(QaTaskStep.id.desc())
    for step in await session.scalars(stmt):
        params = step.params or {}
        tool = params.get("tool", step.operation)
        args = params.get("arguments", params)
        if tool == "execute_action" and not action:
            action = {"actionType": args.get("id"), "objKind": args.get("objectType"), "objId": args.get("objectId")}
            preferred = preferred or action["objKind"]
        if args.get("asOf") or args.get("as_of"):
            continue
        candidate = read_source(tool, args, catalog)
        if candidate and (not preferred or preferred == candidate["objectType"]):
            source = candidate
            break
    source = source or action_source(preferred, action.get("objId") if not scopes else None)
    if not source and (public.get("actionRun") or {}).get("runId"):
        source = await run_source(session, user, public["actionRun"]["runId"])
    if source:
        if source["objectType"] == action.get("objKind"):
            source["_actionId"] = action.get("actionType")
        applicable = [s for s in scopes if s.get("objectType") == source["objectType"]]
        if any(s.get("dynamic") for s in applicable):
            scope = await dynamic_goal_expression(session, user, source["objectType"], applicable)
            expression = source.get("expression")
            source["expression"] = {"kind": "intersect", "left": expression, "right": scope} if expression else scope
            return source
        if applicable:
            ids = list(dict.fromkeys(str(i) for s in applicable for i in s.get("objectIds", [])))
            if len(applicable) == 1 and applicable[0].get("collection") and not source.get("expression"):
                source["collectionId"] = applicable[0]["collection"]["id"]
            if source.get("objectIds"):
                allowed = set(ids)
                ids = [i for i in source["objectIds"] if i in allowed]
            if not ids:
                raise Conflict("原目标和读取记录没有共同的对象范围", code="WORKSHOP_EMPTY_SCOPE")
            source["objectIds"] = ids
    return source


@router.post("/pages:from-workbench", status_code=201, response_model=PageFullOut, response_model_exclude_none=True)
async def from_workbench(body: FromWorkbench, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep, request: Request):
    pages_api.check_writable(ctx.ver, ctx.preview_as)
    if user.ontology_id != require_ontology_id(session) or user.is_service_account or user.api_scopes is not None:
        raise Forbidden("生成操作页需要当前本体的登录会话")
    user = await page_execution.current_viewer(session, user)
    if user.ontology_role not in ("owner", "editor"):
        raise Forbidden("生成操作页需要当前本体的编辑权限")
    task = await task_service.own(session, user, body.task_id) if body.task_id else None
    ref = f"目标 {task.code} · 修订 {task.goal_revision}" if task else f"问答 {body.turn_id}"
    pk, _ = await service.effective_user(session, user, ctx)
    await get_adapter(session).xact_lock(session, f"qa.workshop.origin.{user.ontology_id}.{pk}.{ref}")
    existing = await session.scalar(select(QaPage).where(QaPage.owner_id == pk,
        QaPage.ontology_id == user.ontology_id, QaPage.source_kind == PageSourceKind.workbench,
        QaPage.source_ref == ref, QaPage.workshop.is_not(None)))
    if existing:
        return await pages_api._out(session, existing.code, user, ctx)
    catalog = await workshop_catalog(session, user, request)
    try:
        source = (await from_turn(session, user, body.turn_id, catalog) if body.turn_id
                  else await from_task(session, user, task, catalog))
    except ValidationError as exc:
        raise Conflict("原查询的结构已无法按当前定义解释", code="WORKSHOP_SOURCE_CHANGED") from exc
    obj = next((o for o in catalog["objects"] if source and o["id"] == source["objectType"]), None)
    if not obj:
        raise Conflict("原记录没有当前可读取的明确对象集", code="WORKSHOP_SOURCE_UNAVAILABLE")
    links = [r["id"] for r in catalog["relations"] if obj["id"] in (r["from"], r["to"])]
    actions = [a["id"] for a in catalog["actions"] if a["object"] == obj["id"] and a["canExecute"]]
    for resources, preferred in ((links, source.pop("_relationId", None)), (actions, source.pop("_actionId", None))):
        if preferred in resources:
            resources.remove(preferred)
            resources.insert(0, preferred)
    try:
        widgets = [*(["action_bar"] if actions else []), "object_table", "linked_detail"]
        config = WorkshopConfig.model_validate({**source, "widgets": widgets,
                                               "relationIds": links[:100], "actionIds": actions[:100]})
    except ValidationError as exc:
        raise AppError("原记录的范围无法保存为操作页", code="WORKSHOP_SOURCE_INVALID", status_code=422) from exc
    label = f"{obj['name'][:22]}操作页"
    await get_adapter(session).xact_lock(session, "qa.page.code")
    names = set(await session.scalars(select(QaPage.name).where(QaPage.owner_id == pk, QaPage.name.startswith(label, autoescape=True))))
    name, number = label, 1
    while name in names:
        number += 1
        name = f"{label[:29-len(str(number))]}·{number}"
    return await pages_api.create_workshop_page(session, user, ctx, name, config, ref)

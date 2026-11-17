"""Human-only, permission-filtered runtime discovery; never loads or builds a runtime graph."""

from typing import Literal

from sqlalchemy import String, and_, case, cast, false, func, literal, or_, select, union_all
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.sql.elements import Grouping

from app.common.auth import check_func
from app.common.ontology import require_ontology_id
from app.common.pagination import PageParams
from app.core.errors import AppError, Forbidden
from app.core.schema import ApiModel, _fmt_dt_seconds

RuntimeKind = Literal["automation", "function", "function_job", "action", "event", "rule", "query"]


class RuntimeRecord(ApiModel):
    kind: RuntimeKind
    run_id: str
    name: str
    status: str
    at: str | None


async def _allowed_codes(session, user, kind):
    """Use the root's resource-read decision once per metadata catalog, before count."""
    from app.modules.governance import policy
    from app.modules.static.lineage import identity
    from app.common.auth import owns_current_workspace

    if owns_current_workspace(session, user):
        return None

    definition = await policy.load_definition(session)
    if not definition["resources"]:
        return None
    graph = await policy.policy_graph(session)
    states = await policy.policy_states(session, definition)
    roles = await policy.policy_roles(session, user)
    selected = policy.operation_policy(definition, roles, session.info.get("data_purpose"), "read")
    return [node["code"] for node in graph["nodes"] if node["kind"] == kind
            and policy.decide(selected, states, roles, identity(kind, node["code"]),
                              "read", session.info.get("data_purpose"))["allowed"]]


def _json_object(value):
    value = cast(value, JSONB)
    # PostgreSQL JSONB subscripts require parentheses around a CASE expression.
    return Grouping(case((func.jsonb_typeof(value) == "object", value), else_=cast(literal("{}"), JSONB)))


def _completion_shape(definition, payload, api, types):
    """SQL equivalent of the standard completion-envelope shape checks; no payload leaves SQL."""
    keys = list(types)
    fields = definition["payload"]
    elements = func.jsonb_array_elements(case(
        (func.jsonb_typeof(fields) == "array", fields), else_=cast(literal("[]"), JSONB)
    )).table_valued("value").alias()
    field = cast(elements.c.value, JSONB)
    expected_type = case(*[(field["api"].astext == key, value) for key, value in types.items()])
    valid_field = and_(func.jsonb_typeof(field) == "object", field["api"].astext.in_(keys),
                       field["type"].astext == expected_type,
                       func.jsonb_typeof(field["required"]) == "boolean")
    invalid = select(literal(1)).select_from(elements).where(func.coalesce(valid_field, False).is_(False)).exists()
    duplicates = select(literal(1)).select_from(elements).group_by(field["api"].astext).having(func.count() > 1).exists()
    required_run = select(literal(1)).select_from(elements).where(
        field["api"].astext == "runId", field["required"] == cast(literal("true"), JSONB)
    ).exists()
    return and_(definition["api"].astext == api, func.jsonb_typeof(fields) == "array",
                ~invalid, ~duplicates, required_run, payload.has_all(array(keys)),
                payload.op("-")(array(keys)) == cast(literal("{}"), JSONB),
                *[func.jsonb_typeof(payload[key]) == ("number" if value == "整数" else "string")
                  for key, value in types.items()])


async def _completion_events(session, user):
    """Set-based counterpart of authorize_completion_view, including original action-row scope."""
    from app.contracts.actions import EVENT_ACTION_EXECUTED, EVENT_ACTION_OUTCOME_UNKNOWN
    from app.modules.action.models import ActionType, ActionTypeVersion
    from app.modules.dynamic.models import ActionRun
    from app.modules.dynamic.row_scope import scoped_instances
    from app.modules.event.models import Event
    from app.modules.event.platform_context import ACTION_FIELDS

    try:
        check_func(user, "action-center", "view")
    except Forbidden:
        return false()
    oid = user.ontology_id
    current_api = select(ActionType.api).where(ActionType.ontology_id == oid,
        ActionType.code == ActionRun.action_type_code, ActionType.version == ActionRun.type_version).scalar_subquery()
    old_definition = cast(select(ActionTypeVersion.definition).join(ActionType).where(
        ActionType.ontology_id == oid, ActionTypeVersion.ontology_id == oid,
        ActionType.code == ActionRun.action_type_code, ActionTypeVersion.ver == ActionRun.type_version
    ).scalar_subquery(), JSONB)
    action_api = func.coalesce(current_api, case(
        (func.jsonb_typeof(old_definition["api"]) == "string", old_definition["api"].astext)))
    actions = await scoped_instances(session, select(ActionRun.code, ActionRun.obj_id, ActionRun.idem_key,
        ActionRun.sys_code, action_api.label("api")).where(ActionRun.ontology_id == oid), user,
        ActionRun.obj_kind, ActionRun.obj_id)
    actions = actions.subquery()
    definition, payload = _json_object(Event.definition_snapshot), _json_object(Event.payload)
    completed = _completion_shape(definition, payload, EVENT_ACTION_EXECUTED,
                                  dict.fromkeys(ACTION_FIELDS, "字符串"))
    unknown = _completion_shape(definition, payload, EVENT_ACTION_OUTCOME_UNKNOWN,
        {"runId": "字符串", "actionType": "字符串", "system": "字符串", "idemKey": "字符串", "waitedMs": "整数"})
    matching_action = select(literal(1)).select_from(actions).where(
        actions.c.code == Event.object_id, actions.c.api.is_not(None), actions.c.api != "",
        payload["actionType"].astext == actions.c.api,
        or_(and_(completed, payload["targetId"].astext == func.coalesce(actions.c.obj_id, "")),
            and_(unknown, payload["waitedMs"].astext.op("~")(r"^(0|[1-9][0-9]*)$"),
                 payload["idemKey"].astext == actions.c.idem_key, payload["system"].astext == actions.c.sys_code))
    ).correlate(Event).exists()
    return and_(Event.is_test.is_(False), Event.source == "dynamic", Event.producer_object_type == "ActionRun",
        or_(Event.obj_kind.is_(None), Event.obj_kind == ""), definition["source"].astext == "动作",
        definition["objectApi"].astext == "ActionRun",
        or_(definition["objKind"].is_(None), definition["objKind"] == cast(literal("null"), JSONB),
            definition["objKind"].astext == ""),
        or_(Event.producer_type == definition["id"].astext, Event.producer_type == definition["api"].astext),
        payload["runId"].astext == Event.object_id, matching_action)


async def _query(session, user, kind):
    """Only project picker fields; every visibility predicate is applied before pagination."""
    oid = require_ontology_id(session)
    if kind == "automation":
        from app.modules.automation.models import AutomationRun as model
        from app.modules.machine.principal import actor_of
        check_func(user, "rules", "view")
        query = select(model.id.label("pk"), model.code.label("run_id"), model.name.label("name"),
                       model.state.label("status"), model.started_at.label("at"))
        if not user.is_ontology_admin:
            query = query.where(model.actor == actor_of(user))
    elif kind == "function":
        from app.modules.functions.invocations import available, unavailable
        from app.modules.functions.models import FnInvocation as model, Function
        check_func(user, "functions", "view")
        if not await available(session):
            raise unavailable()
        name = func.coalesce(func.nullif(Function.title, ""), Function.name, model.function_code)
        query = select(model.id.label("pk"), model.code.label("run_id"), name.label("name"),
                       model.status.label("status"), model.started_at.label("at")).outerjoin(
                           Function, and_(Function.code == model.function_code, Function.ontology_id == oid))
        allowed = await _allowed_codes(session, user, "function")
        if allowed is not None:
            query = query.where(model.function_code.in_(allowed))
    elif kind == "function_job":
        from app.modules.functions.models import FnJob as model, Function
        from app.modules.machine.principal import actor_of

        check_func(user, "functions", "view")
        name = func.coalesce(func.nullif(Function.title, ""), Function.name, model.function_code)
        query = select(model.id.label("pk"), model.code.label("run_id"), name.label("name"),
                       model.state.label("status"), model.created_at.label("at")).outerjoin(
                           Function, and_(Function.code == model.function_code, Function.ontology_id == oid))
        if not user.is_ontology_admin:
            query = query.where(model.actor == actor_of(user))
        allowed = await _allowed_codes(session, user, "function")
        if allowed is not None:
            query = query.where(model.function_code.in_(allowed))
    elif kind == "action":
        from app.modules.dynamic.models import ActionRun as model
        from app.modules.dynamic.row_scope import scoped_instances
        check_func(user, "action-center", "view")
        query = select(model.id.label("pk"), model.code.label("run_id"), model.action_name.label("name"),
                       model.status.label("status"), model.submitted_at.label("at"))
        query = await scoped_instances(session, query, user, model.obj_kind, model.obj_id)
    elif kind == "event":
        from app.modules.event.exceptions import visible_events
        from app.modules.event.models import Event as model, EventType
        from app.modules.governance.dynamic_guard import context, predicate
        check_func(user, "event-types", "view")
        query = select(model.id.label("pk"), model.code.label("run_id"), EventType.name.label("name"),
                       model.outcome.label("status"), model.occurred_at.label("at")).join(
                           EventType, and_(EventType.id == model.event_type_id, EventType.ontology_id == oid))
        query = query.where(model.ingested_at.is_not(None), predicate(model, await context(session, user)),
                            or_(await visible_events(session, user), await _completion_events(session, user)))
    elif kind == "rule":
        from app.modules.dynamic.row_scope import scoped_instances
        from app.modules.dynamic.rules_models import HitResult, RuleHit as model, Rule, RuleScheduleRun
        check_func(user, "rules", "view")
        # Both branches expose strings: an enum result processor must not reinterpret schedule states.
        hit_status = case(*[(model.result == value, value.value) for value in HitResult],
                          else_=cast(model.result, String))
        query = select(model.id.label("pk"), model.code.label("run_id"),
                       func.concat(Rule.name, " · 规则命中").label("name"),
                       hit_status.label("status"), model.at.label("at")).join(
                           Rule, and_(Rule.id == model.rule_id, Rule.ontology_id == oid))
        query = await scoped_instances(session, query, user, model.obj_kind, model.obj_id)
        query = query.where(model.ontology_id == oid, model.is_seed.is_(False))
        scheduled = select(RuleScheduleRun.id.label("pk"),
            (literal("schedule:") + cast(RuleScheduleRun.id, String)).label("run_id"),
            func.concat(Rule.name, " · 定时运行").label("name"), RuleScheduleRun.state.label("status"),
            func.coalesce(RuleScheduleRun.started_at, RuleScheduleRun.scheduled_at).label("at")
        ).join(Rule, and_(Rule.id == RuleScheduleRun.rule_id, Rule.ontology_id == oid)).where(
            RuleScheduleRun.ontology_id == oid, RuleScheduleRun.is_seed.is_(False))
        if not user.is_ontology_admin:
            scheduled = scheduled.where(RuleScheduleRun.created_by == user.id)
        allowed = await _allowed_codes(session, user, "rule")
        if allowed is not None:
            scheduled = scheduled.where(Rule.code.in_(allowed))
        combined = union_all(query, scheduled).subquery()
        return select(combined)
    elif kind == "query":
        from app.modules.qa.models import QaSession, QaTurn as model, TurnKind, TurnStatus
        from app.modules.qa.repo import user_pk
        check_func(user, "qa-workbench", "view")
        query = select(model.id.label("pk"), model.code.label("run_id"),
                       func.left(func.coalesce(model.question, ""), 200).label("name"),
                       model.status.label("status"), model.asked_at.label("at")).join(
                           QaSession, and_(QaSession.id == model.session_id, QaSession.ontology_id == oid)).where(
                               QaSession.owner_id == await user_pk(session, user.id))
        allowed = await _allowed_codes(session, user, "metric")
        if allowed is not None:
            requires_metric = and_(model.metric_code.is_not(None), model.metric_code != "",
                                   model.status == TurnStatus.done, model.kind.in_([TurnKind.answer, TurnKind.empty]))
            query = query.where(or_(~requires_metric, model.metric_code.in_(allowed)))
    else:
        raise AppError("运行类型不可用", code="VALIDATION_FAILED", status_code=422)
    return query.where(model.ontology_id == oid, model.is_seed.is_(False))


async def records(session, user, kind: RuntimeKind, page: PageParams, kw=""):
    if user.api_scopes is not None or getattr(user, "is_service_account", False):
        raise Forbidden("运行记录选择仅供当前已登录用户使用", code="RUNTIME_RECORDS_HUMAN_ONLY")
    if user.ontology_id != require_ontology_id(session):
        raise Forbidden("运行记录不属于当前工作空间", code="ONTOLOGY_SCOPE_CONFLICT")
    if not isinstance(kw, str) or len(kw) > 200 or "\x00" in kw:
        raise AppError("搜索文字无效", code="VALIDATION_FAILED", status_code=422)
    query = await _query(session, user, kind)
    if kw.strip():
        query = query.where(or_(query.selected_columns["run_id"].icontains(kw.strip(), autoescape=True),
                                query.selected_columns["name"].icontains(kw.strip(), autoescape=True)))
    total = int(await session.scalar(select(func.count()).select_from(query.subquery())) or 0)
    actual = page.clamp(total)
    rows = (await session.execute(query.order_by(query.selected_columns["at"].desc(),
                                                query.selected_columns["pk"].desc(),
                                                query.selected_columns["run_id"].desc())
                                  .offset(actual.offset).limit(actual.size))).mappings()
    return {"items": [{"kind": kind, "runId": row["run_id"], "name": (row["name"] or "")[:200],
                       "status": str(getattr(row["status"], "value", row["status"])),
                       "at": _fmt_dt_seconds(row["at"]) if row["at"] else None} for row in rows],
            "total": total, "page": actual.page, "size": actual.size}

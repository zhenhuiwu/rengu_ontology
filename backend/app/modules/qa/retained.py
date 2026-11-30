"""Read owned QA archives and revalidate retained output for live operations separately."""

from app.common.ontology import require_ontology_id
from app.common.sql_guard import (
    _real_tables,
    assert_single_select,
    ensure_governed_tables,
    governed_tables,
    normalize_read_identifiers,
)
from app.core.errors import Forbidden
from app.modules.governance.policy import enforce, access_definition, policy_graph
from app.modules.governance.query_guard import check_sql
from app.modules.qa import service
from app.modules.qa.query_context import runtime_fingerprint
from app.modules.static.lineage import identity
from app.modules.versioning.repo import ReleaseRepo

REASON = "当前权限或来源依据无法确认，历史回答已隐藏，请重新提问"


async def authorize_history(session, user, turn):
    from app.modules.qa.models import QaSession
    from app.modules.qa.repo import user_pk

    ontology_id = require_ontology_id(session)
    if user.ontology_id != ontology_id or turn.ontology_id != ontology_id:
        raise Forbidden("没有该历史会话的查看权限")
    scope = (ontology_id, user.id)
    cached = session.info.get("qa_history_owner")
    if cached is None or cached[0] != scope:
        cached = scope, await user_pk(session, user.id)
        session.info["qa_history_owner"] = cached
    conversation = await session.get(QaSession, turn.session_id)
    if (cached[1] is None or conversation is None or conversation.ontology_id != ontology_id
            or conversation.owner_id != cached[1]):
        raise Forbidden("没有该历史会话的查看权限")


async def authorize_turn(session, user, turn, operation="read"):
    plan = turn.sem_plan if isinstance(turn.sem_plan, dict) else {}
    execution = plan.get("execution")
    scope = (user.ontology_id, user.id, session.info.get("data_purpose"))
    state = session.info.get("qa_retained_state")
    if state is None or state[0] != scope:
        state = scope, await ReleaseRepo(session).latest(), (await policy_graph(session))["metadataWatermark"]
        session.info["qa_retained_state"] = state
    _, release, watermark = state
    from app.modules.qa.models import QaSession

    conversation = await session.get(QaSession, turn.session_id)
    origin = plan.get("conversation") or {}
    if (user.ontology_id != require_ontology_id(session) or turn.ontology_id != user.ontology_id
            or turn.is_seed or getattr(turn.status, "value", turn.status) != "done"
            or conversation is None or conversation.ontology_id != user.ontology_id
            or not isinstance(origin, dict) or origin.get("ontologyId") != user.ontology_id
            or origin.get("ownerId") != conversation.owner_id
            or turn.release_id != (release.id if release else None)
            or turn.answered_ver != (release.ver if release else None)
            or turn.created_at is None or (watermark is not None and turn.created_at <= watermark)):
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    await ensure_governed_tables(session)
    cached = session.info.get("qa_retained_runtime")
    purpose = session.info.get("data_purpose")
    if cached is None or cached[0] is not user or cached[1] != purpose:
        cached = user, purpose, await runtime_fingerprint(session, user)
        session.info["qa_retained_runtime"] = cached
    if plan.get("runtime") != cached[2]:
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    if operation == "lineage":
        return
    if not turn.sql_text:
        await authorize_card(session, user, turn, operation)
        return
    if (not isinstance(execution, dict) or execution.get("kind") != "guarded-sql-v1"
            or execution.get("sql") != turn.sql_text or execution.get("releaseId") != turn.release_id
            or execution.get("releaseVer") != turn.answered_ver or release is None):
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    tree = assert_single_select(turn.sql_text)
    governed = governed_tables(user.ontology_id, session)
    normalize_read_identifiers(tree, governed)
    sources = {table.name for table in _real_tables(tree)}
    if not sources or sources - governed.keys():
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    await authorize_export_objects(session, user, {governed[name].object_type for name in sources}, operation)
    from app.modules.qa.page_execution import public_columns

    public_columns(turn.sql_text, release, session)
    await check_sql(session, user, tree, governed,
                    output_operation=operation if operation != "read" else None)


async def authorize_card(session, user, turn, operation):
    plan = turn.sem_plan or {}
    proof = plan.get("queryExecution")
    if isinstance(proof, dict) and proof.get("kind") == "federated-query-v1":
        await authorize_federated(session, user, turn, proof, operation)
        return
    if isinstance(plan.get("interfaceQuery"), dict):
        await authorize_interface(session, user, turn, plan["interfaceQuery"], operation)
        return
    answer = (turn.snapshot or {}).get("answer") or {}
    if not isinstance(answer, dict):
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    basis = answer.get("basis")
    versions = basis.get("definitionVersions") if isinstance(basis, dict) else None
    if answer.get("metricQuery") and isinstance(versions, list) and versions:
        await authorize_metrics(session, user, turn, versions, operation)
        return
    if not (await access_definition(session, user))["resources"]:
        return
    if getattr(turn.kind, "value", turn.kind) == "denied" or answer.get("card") == "clarify":
        if operation == "read":
            return
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    resources = []
    if answer.get("card") == "action":
        code = (answer.get("action") or {}).get("type")
        if isinstance(code, str) and code:
            resources.append(identity("action", code))
    elif answer.get("card") == "rule":
        code = (answer.get("rule") or {}).get("id")
        if isinstance(code, str) and code:
            resources.append(identity("rule", code))
    elif isinstance(answer.get("definition"), dict):
        kinds = {"object": "object", "action": "action", "metric": "metric",
                 "rules": "rule", "functions": "function", "events": "event"}
        for ref in answer["definition"].get("ids", []):
            kind, separator, code = ref.partition(":") if isinstance(ref, str) else ("", "", "")
            if not separator or kind not in kinds or not code:
                raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
            resources.append(identity(kinds[kind], code))
    if operation == "read" and answer.get("whatIfPreviews") and all(
        r.get("tool") == "simulate_action_what_if" for r in answer.get("evidence", [])
    ):
        for preview in answer["whatIfPreviews"]:
            step = preview.get("step") if isinstance(preview, dict) else None
            if not isinstance(step, dict) or not isinstance(step.get("actionId"), str):
                raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
            resources.append(identity("action", step["actionId"]))
    if not resources:
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    await enforce(session, user, resources, operation, unmasked=True)


def source_objects(turn):
    from app.common.source_read import persisted_sources

    proof = (turn.snapshot or {}).get("sourceRead")
    if not isinstance(proof, dict) or proof.get("schemaVersion") != 1:
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    objects = {source["objectType"] for source in persisted_sources(proof) if source.get("objectType")}
    if not objects:
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    return objects


async def authorize_export_objects(session, user, codes, operation):
    if operation != "export":
        return
    from app.modules.qa.object_source import can_export_object

    for code in codes:
        if not await can_export_object(session, user, code):
            raise Forbidden("没有结果涉及对象的导出权限")


async def authorize_federated(session, user, turn, proof, operation):
    from app.modules.qa.federated_catalog import build_catalog
    from app.modules.qa.federated_continuation import _read
    from app.modules.qa.federated_query import Executor

    sources = source_objects(turn)
    await authorize_export_objects(session, user, sources, operation)
    catalog = await build_catalog(session, user)
    plan = proof.get("plan")
    if not isinstance(plan, dict):
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    commands, steps = plan.get("steps"), proof.get("steps")
    if (proof.get("catalogFingerprint") != catalog["fingerprint"] or proof.get("complete") is not True
            or not isinstance(commands, list) or not commands or len(commands) > 12
            or not isinstance(steps, list) or not isinstance(plan.get("finish"), dict)):
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    evidence = {step["id"]: step for step in steps if isinstance(step, dict) and isinstance(step.get("id"), str)}
    executor = Executor(session, None, user, catalog)
    governed = governed_tables(user.ontology_id, session)
    seen = {}
    for command in commands:
        if not isinstance(command, dict) or not isinstance(command.get("id"), str) or command["id"] in seen:
            raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
        obj = executor._object(command.get("object"))
        step = evidence.get(command["id"], {})
        columns = step.get("columns")
        if (obj["id"] not in sources or step.get("object") != obj["id"] or step.get("complete") is not True
                or not isinstance(columns, list) or not columns or not set(columns) <= obj["fields"].keys()):
            raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
        tree = _read(command, obj)
        normalize_read_identifiers(tree, governed)
        await check_sql(session, user, tree, governed, output_operation=operation if operation != "read" else None)
        resources = [identity("object", obj["id"]),
                     *[identity("property", obj["id"], obj["fields"][column]["api"]) for column in columns]]
        await enforce(session, user, resources, operation, unmasked=True)
        navigation = command.get("navigation")
        if navigation is not None:
            previous = seen.get(navigation.get("fromStep")) if isinstance(navigation, dict) else None
            if previous is None:
                raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
            executor._relation(navigation.get("relationId"), previous, obj["id"])
        seen[command["id"]] = obj["id"]


async def authorize_metrics(session, user, turn, versions, operation):
    from app.modules.static.metric_execution_contract import resolve_metric_revision, validate_execution_contract

    sources = source_objects(turn)
    await authorize_export_objects(session, user, sources, operation)
    for ref in versions:
        if not isinstance(ref, dict) or not isinstance(ref.get("id"), str) or not isinstance(ref.get("version"), str):
            raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
        metric = await resolve_metric_revision(session, user, ref["id"], metric_version=ref["version"],
                                               release_ver=ref.get("releaseVersion", turn.answered_ver))
        if "releaseVersion" in ref and ref.get("executionContractDigest") != metric.get("contractDigest"):
            raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
        await validate_execution_contract(session, user, metric)
        await enforce(session, user, [identity("metric", ref["id"])], operation, unmasked=True)
    await enforce(session, user, [identity("object", code) for code in sources], operation, unmasked=True)


async def authorize_interface(session, user, turn, plan, operation):
    from app.modules.qa.interface_intent import visible_interfaces

    sources = source_objects(turn)
    await authorize_export_objects(session, user, sources, operation)
    interface = next((item for item in await visible_interfaces(session, user)
                      if item["id"] == plan.get("interfaceId")), None)
    if interface is None or interface.get("lockVersion") != plan.get("interfaceVersion"):
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    members = {member["objectType"]: member for member in interface["implementations"]}
    if sources - members.keys():
        raise Forbidden(REASON, code="GOVERNANCE_DYNAMIC_DENIED")
    fields = plan.get("properties") or [field["id"] for field in interface["properties"]]
    for code in sources:
        mapping = members[code]["mapping"]
        resources = [identity("object", code),
                     *[identity("property", code, mapping[field]) for field in fields if field in mapping]]
        await enforce(session, user, resources, operation, unmasked=True)
        filters = [identity("property", code, mapping[condition["propertyId"]])
                   for condition in plan.get("filters", []) if condition.get("propertyId") in mapping]
        if filters:
            await enforce(session, user, filters, "filter", unmasked=True)


async def project_turn(session, user, turn, *, applied=False):
    await authorize_history(session, user, turn)
    return service.turn_out(turn, applied)

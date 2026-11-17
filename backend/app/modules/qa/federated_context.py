"""Restore a trusted multi-source plan, never its previous result rows or lookup keys."""

import json
from copy import deepcopy

from app.modules.qa.query_context import history_turns, neutral_turn


async def catalog_for_history(session, user, scope, request=None):
    from app.core.errors import AppError
    from app.modules.qa.federated_catalog import build_catalog

    if scope is None:
        # Old records signed the whole catalog; only restoring those records uses the old contract.
        return await build_catalog(session, user, request)
    if (not isinstance(scope, dict) or set(scope) != {"objectScope", "metricScope"}
            or any(not isinstance(scope[key], list) or len(scope[key]) > 64
                   or any(not isinstance(code, str) or not 1 <= len(code) <= 64 for code in scope[key])
                   for key in scope) or not scope["objectScope"]):
        raise AppError("原查询的目录范围无效，请重新选择对象", code="QA_CONTEXT_CHANGED", status_code=409)
    return await build_catalog(session, user, request, object_codes=scope["objectScope"],
                               metric_codes=scope["metricScope"])


async def restore(session, user, conversation, release, owner_id):
    for turn in history_turns(conversation, release, user.ontology_id, owner_id):
        if neutral_turn(turn):
            continue
        proof = turn.sem_plan.get("queryExecution") or {}
        pending = turn.sem_plan.get("pending") or {}
        if not isinstance(proof, dict) or not isinstance(pending, dict):
            return None, None
        if proof.get("kind") != "federated-query-v1" and pending.get("sourceKind") != "federated":
            return None, None
        scope = proof.get("catalogScope", turn.sem_plan.get("queryCatalogScope"))
        catalog = await catalog_for_history(session, user, scope)
        return (previous_plan(conversation, release, user.ontology_id, owner_id,
                              catalog_fingerprint=catalog["fingerprint"]),
                pending_clarification(conversation, release, user.ontology_id, owner_id,
                                      catalog_fingerprint=catalog["fingerprint"]))
    return None, None


async def continuation(session, user, previous, catalog, request=None):
    """Revalidate the original scope before extending it; never compare a whole catalog to a subset."""
    from app.core.errors import AppError

    if previous is None:
        return None
    original = await catalog_for_history(session, user, previous.get("catalogScope"), request)
    if original["fingerprint"] != previous.get("catalogFingerprint"):
        raise AppError("原查询的来源、定义或权限已变化，不能沿用旧条件", code="QA_CONTEXT_CHANGED", status_code=409)
    required = {step["object"] for step in previous["plan"]["steps"]}
    if not required <= catalog["objects"].keys():
        raise AppError("续问目录缺少原查询对象，请保留原对象范围", code="QA_CONTEXT_CHANGED", status_code=409)
    return {**previous, "catalogFingerprint": catalog["fingerprint"],
            "sourceCatalogFingerprint": previous["catalogFingerprint"]}


def pending_clarification(conversation, release, ontology_id, owner_id, *, catalog_fingerprint):
    """Restore only a marked task under the same stable catalog and existing history boundaries."""
    if not isinstance(catalog_fingerprint, str) or not catalog_fingerprint:
        return None
    for turn in history_turns(conversation, release, ontology_id, owner_id, runtime=None):
        if neutral_turn(turn):
            continue
        answer = (turn.snapshot or {}).get("answer") or {}
        pending = turn.sem_plan.get("pending") or {}
        if not isinstance(answer, dict) or not isinstance(pending, dict):
            return None
        if (getattr(turn.kind, "value", turn.kind) != "answer" or getattr(turn, "sql_text", None)
                or answer.get("card") != "clarify" or (answer.get("clarify") or {}).get("context") != "query"
                or pending.get("kind") != "query-clarification-v1" or pending.get("scope") != "query"
                or pending.get("sourceKind") != "federated"
                or turn.sem_plan.get("queryCatalogFingerprint") != catalog_fingerprint
                or not isinstance(pending.get("question"), str) or not 0 < len(pending["question"]) <= 1000
                or not isinstance(pending.get("options"), list) or len(pending["options"]) > 6
                or any(not isinstance(option, str) or len(option) > 300 for option in pending["options"])):
            return None
        source = pending.get("sourceTurnId")
        if source is not None:
            if not isinstance(source, str):
                return None
            prior = previous_plan(conversation, release, ontology_id, owner_id,
                                  catalog_fingerprint=catalog_fingerprint)
            if prior is None or prior["sourceTurnId"] != source:
                return None
        return {key: deepcopy(pending.get(key)) for key in
                ("kind", "scope", "sourceKind", "question", "options", "sourceTurnId")}
    return None


def explain_plan(execution, catalog):
    """Show submitted conditions, not full SQL, injected lookup keys or source credentials."""
    from sqlglot import exp
    from app.common.sql_guard import assert_single_select
    from app.core.schema import display_time

    evidence = {step["id"]: step for step in execution.get("steps", [])}
    output = []
    for command in execution.get("plan", {}).get("steps", []):
        obj = catalog["objects"].get(command["object"])
        if obj is None:
            continue
        tree = assert_single_select(command["sql"])
        where = tree.args.get("where")
        condition = None
        if where is not None:
            def label(node):
                if isinstance(node, exp.Column) and node.name in obj["fields"]:
                    return exp.column(obj["fields"][node.name]["name"], quoted=True)
                return node
            condition = where.this.transform(label).sql(dialect="postgres")
        proof = evidence.get(command["id"], {})
        output.append({"id": command["id"], "object": command["object"], "name": obj["name"],
                       "condition": condition, "latest": command.get("latest"),
                       "navigation": command.get("navigation"), "rows": proof.get("rowCount", proof.get("rows")),
                       "readAt": display_time(proof.get("readAt"), "timestamp")})
    return {"steps": output, "filters": execution.get("plan", {}).get("finish", {}).get("filters", []),
            "complete": execution.get("complete", False)}


def previous_plan(conversation, release, ontology_id, owner_id, *, runtime=None, catalog_fingerprint=None):
    # A catalog fingerprint includes current permissions and stable bindings, not mirror scan watermarks.
    history_runtime = None if catalog_fingerprint is not None else runtime
    pending_source = None
    for turn in history_turns(conversation, release, ontology_id, owner_id, runtime=history_runtime):
        if neutral_turn(turn):
            continue
        answer = (turn.snapshot or {}).get("answer") or {}
        if answer.get("card") == "clarify" and not getattr(turn, "sql_text", None):
            pending = turn.sem_plan.get("pending") or {}
            if (pending.get("kind") != "query-clarification-v1" or pending.get("scope") != "query"
                    or not isinstance(pending.get("sourceTurnId"), str)
                    or catalog_fingerprint is not None
                    and turn.sem_plan.get("queryCatalogFingerprint") != catalog_fingerprint):
                return None
            if pending_source is not None and pending["sourceTurnId"] != pending_source:
                return None
            pending_source = pending["sourceTurnId"]
            continue
        if pending_source is not None and getattr(turn, "code", None) != pending_source:
            return None
        proof = turn.sem_plan.get("queryExecution")
        if (getattr(turn.kind, "value", turn.kind) not in ("answer", "empty")
                or getattr(turn, "sql_text", None) or not isinstance(proof, dict)
                or proof.get("kind") != "federated-query-v1"
                or not isinstance(proof.get("catalogFingerprint"), str)
                or not isinstance(proof.get("plan"), dict)
                or not isinstance(turn.question, str)):
            return None
        if catalog_fingerprint is not None and proof["catalogFingerprint"] != catalog_fingerprint:
            return None
        plan = proof["plan"]
        if (set(plan) - {"steps", "finish", "context"}
                or not isinstance(plan.get("steps"), list) or not plan["steps"]
                or not isinstance(plan.get("finish"), dict)
                or len(json.dumps(plan, ensure_ascii=False)) > 50000):
            return None
        previous = {"question": turn.question, "sourceTurnId": turn.code,
                    "catalogFingerprint": proof["catalogFingerprint"], "plan": deepcopy(plan)}
        if "catalogScope" in proof:
            previous["catalogScope"] = deepcopy(proof["catalogScope"])
        semantics = proof.get('semantics')
        if (isinstance(semantics, dict) and semantics.get('version') == 2
                and isinstance(semantics.get('requirements'), list)
                and isinstance(semantics.get('translations'), list)
                and len(json.dumps(semantics, ensure_ascii=False)) <= 50000):
            previous['semantics'] = deepcopy(semantics)
        return previous
    return None

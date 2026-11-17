"""Evaluate published conditions over supplied observations; never obtain or modify business data."""

from app.common.condition_values import combine, compare
from app.modules.semantics.schemas import Condition


def evidence_key(expression):
    import hashlib
    import json

    node = Condition.model_validate(expression)
    if node.kind == "field":
        return node.field
    encoded = json.dumps(
        node.model_dump(mode="json", by_alias=True), sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return node.kind + ":" + hashlib.sha256(encoded.encode()).hexdigest()


def evaluate(expression, facts, definitions=None, *, trail=(), _cache=None):
    node = Condition.model_validate(expression)
    cache = _cache if _cache is not None else {}
    if len(trail) > 8:
        raise ValueError("业务条件依赖超过8层")
    if node.kind in ("all", "any", "not"):
        children = [evaluate(child, facts, definitions, trail=trail, _cache=cache) for child in node.children]
        return {
            "kind": node.kind,
            "truth": combine(node.kind, [c["truth"] for c in children]),
            "children": children,
        }
    if node.kind == "condition":
        key = f"{node.condition}:{node.version}"
        if key in trail or key not in (definitions or {}):
            raise ValueError("业务条件存在循环或缺少固定版本定义")
        if key in cache:
            return {
                "kind": "condition",
                "condition": node.condition,
                "version": node.version,
                "truth": cache[key]["truth"],
                "evidenceRef": key,
            }
        child = evaluate(
            definitions[key]["expression"], facts, definitions, trail=(*trail, key), _cache=cache
        )
        cache[key] = child
        return {
            "kind": "condition",
            "condition": node.condition,
            "version": node.version,
            "truth": child["truth"],
            "children": [child],
        }
    fact_key = evidence_key(node)
    fact = facts.get(fact_key)
    if not fact or fact.get("status") not in ("observed", "derived"):
        return {
            "kind": node.kind,
            "field": node.field,
            "evidenceKey": fact_key,
            "truth": "conflict" if fact and fact.get("status") == "conflict" else "unknown",
            "reason": (fact or {}).get("reason", "缺少可验证的属性事实"),
            "fact": fact,
        }
    try:
        numeric = (
            fact.get("dataType") in ("int", "integer", "float", "decimal", "number", "double")
            and fact["value"] is not None
            and node.value is not None
            and node.op not in ("isNull", "notNull")
        )
        truth = "true" if compare(fact["value"], node.op, node.value, numeric=numeric) else "false"
        reason = None
    except (ValueError, KeyError, TypeError) as error:
        truth, reason = "unknown", str(error)
    return {
        "kind": node.kind,
        "field": node.field,
        "evidenceKey": fact_key,
        "operator": node.op,
        "expected": node.value,
        "truth": truth,
        "reason": reason,
        "fact": fact,
    }


def fields(expression):
    node = Condition.model_validate(expression)
    return {node.field} if node.kind == "field" else set().union(*(fields(c) for c in node.children))


def references(expression):
    node = Condition.model_validate(expression)
    if node.kind == "condition":
        return {(node.condition, node.version)}
    return set().union(*(references(c) for c in node.children))


def resources(expression):
    node = Condition.model_validate(expression)
    if node.kind in ("metric", "relation"):
        return {evidence_key(node): node}
    result = {}
    for child in node.children:
        result.update(resources(child))
    return result

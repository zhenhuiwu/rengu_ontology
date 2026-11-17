"""Dependency matching retains unknown images and explicit collection membership boundaries."""
from hashlib import md5

from app.modules.semantics import engine


def scalar_token(value):
    kind = type(value)
    if kind is str:
        text = "str:" + value
    elif kind is int:
        text = "int:" + str(value)
    elif kind is bool:
        text = "bool:" + str(value).lower()
    else:
        return None
    return md5(text.encode("utf-8"), usedforsecurity=False).hexdigest()


def selector_index(selector):
    if len(selector) != 1:
        return None, None
    field, value = next(iter(selector.items()))
    token = scalar_token(value)
    return (field, token) if token is not None else (None, None)


def matches(dependency, object_id, fields=None, before=None, after=None):
    if object_id is not None and dependency.object_id not in ("*", str(object_id)):
        return False
    watched = set(dependency.fields)
    if fields is not None and not fields:
        return False
    if fields is not None and "*" not in watched and not watched.intersection(fields):
        return False
    selector = dependency.selector
    if not selector or before is None or after is None:
        # Missing images include inserts/deletes; retain the membership dependency conservatively.
        return True
    for image in (before, after):
        if not selector.keys() <= image.keys():
            return True
        if all(type(image[key]) is type(value) and image[key] == value for key, value in selector.items()):
            return True
    return False


def metric_dependencies(query, codes):
    """One equality on a current snapshot becomes a selector. Measure columns stay conservative."""
    from app.modules.qa.metric_query import MetricQueryIn

    selector = {}
    try:
        parsed = MetricQueryIn.model_validate(query or {})
    except (TypeError, ValueError):
        parsed = None
    if parsed is not None:
        filters = parsed.filters or {}
        if parsed.snapshot and parsed.period == "none" and not parsed.group_by and len(filters) == 1:
            field, values = next(iter(filters.items()))
            if len(values) == 1 and type(values[0]) in (str, int, bool):
                selector = {field: values[0]}
    return [
        {"kind": "objects", "code": code, "objectId": "*", "fields": ["*"], "selector": dict(selector)}
        for code in sorted({code for code in codes if isinstance(code, str) and code})
    ]


def dependencies(result, definition, definitions):
    fields = engine.fields(definition["expression"])
    resources = engine.resources(definition["expression"])
    for child in definitions.values():
        fields.update(engine.fields(child["expression"]))
        resources.update(engine.resources(child["expression"]))
    output = [{"kind": "objects", "code": result["objectType"], "objectId": result["objectId"],
               "fields": sorted(fields) if result.get("rowAccess", "all") == "all" else ["*"], "selector": {} }]
    # Root and referenced definitions are versioned separately from data dependencies.
    output += [{"kind": "conditions", "code": row["id"], "objectId": "*", "fields": ["*"], "selector": {}}
               for row in result["definitionVersions"]]
    object_types = {result["objectType"], *result.get("globalDependencyObjectTypes", [])}
    precise_types = set()
    for node in resources.values():
        kind, code = ("metrics", node.metric) if node.kind == "metric" else ("relations", node.relation)
        output.append({"kind": kind, "code": code, "objectId": "*", "fields": ["*"], "selector": {}})
        fact = result["facts"].get(engine.evidence_key(node), {})
        detail = fact.get("maintenanceDependencies", [])
        if detail:
            output.extend(detail)
            precise_types.update(d["code"] for d in detail)
    for code in object_types:
        output.append({"kind": "objectDefinitions", "code": code, "objectId": "*", "fields": ["*"], "selector": {}})
        watched = code in result.get("globalDependencyObjectTypes", []) and code not in precise_types
        if watched:
            output.append({"kind": "objects", "code": code, "objectId": "*", "fields": ["*"], "selector": {}})
    return output

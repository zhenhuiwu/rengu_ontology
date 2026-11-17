"""Intersect discovery with the same purpose grants used at execution time."""

from app.modules.governance.policy import (
    decide,
    policy_states,
    policy_graph,
    load_definition,
    policy_roles,
    operation_policy,
)
from app.modules.static.lineage import identity
from app.common.auth import owns_current_workspace

CATALOG_OPERATIONS = {
    "objects": ("object", "read"), "metrics": ("metric", "aggregate"),
    "functions": ("function", "invoke"), "actions": ("action", "execute"),
    "rules": ("rule", "read"), "events": ("event", "read"),
}


async def visible_roots(session, user, kinds=None):
    if owns_current_workspace(session, user):
        return None
    if kinds is not None and not any(section in CATALOG_OPERATIONS for section in kinds):
        return {}
    definition = await load_definition(session)
    if not definition["resources"]:
        return None
    states = await policy_states(session, definition)
    roles = await policy_roles(session, user)
    by_kind = {kind: (section, operation) for section, (kind, operation) in CATALOG_OPERATIONS.items()
        if kinds is None or section in kinds}
    result = {section: [] for section in CATALOG_OPERATIONS}
    purpose = session.info.get("data_purpose")
    operations = {operation: operation_policy(definition, roles, purpose, operation) for _, operation in by_kind.values()}
    for node in (await policy_graph(session))["nodes"]:
        if node["kind"] in by_kind:
            section, operation = by_kind[node["kind"]]
            decision = decide(operations[operation], states, roles, node["id"], operation, purpose)
            if decision["allowed"]:
                result[section].append(node["code"])
    return result


async def filter_catalog(session, user, catalog):
    if owns_current_workspace(session, user):
        return catalog
    definition = await load_definition(session)
    if not definition["resources"]:
        return catalog
    states = await policy_states(session, definition)
    roles = await policy_roles(session, user)
    purpose = session.info.get("data_purpose")
    operations = {operation: operation_policy(definition, roles, purpose, operation)
        for section, (_, operation) in CATALOG_OPERATIONS.items() if section in catalog}

    def allowed(kind, code, operation="read", *parts):
        return decide(operations[operation], states, roles, identity(kind, code, *parts), operation, purpose)

    result = {**catalog}
    if "objects" in result:
        objects = []
        for obj in catalog["objects"]:
            if not allowed("object", obj["id"])["allowed"]:
                continue
            properties = []
            for prop in obj.get("properties", []):
                decision = allowed("property", obj["id"], "read", prop["api"])
                if decision["allowed"]:
                    properties.append({**prop, "governanceMask": decision["mask"]})
            objects.append({**obj, "properties": properties})
        result["objects"] = objects
    for section, (kind, operation) in CATALOG_OPERATIONS.items():
        if section == "objects":
            continue
        if section in result:
            result[section] = [
                row for row in catalog[section] if allowed(kind, row["id"], operation)["allowed"]
            ]
    return result

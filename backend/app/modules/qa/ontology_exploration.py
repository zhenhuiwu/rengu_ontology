"""Bounded navigation of declared ontology edges, independent of names and domains."""
from pydantic import Field
from sqlalchemy import or_

from app.modules.qa.goal_contracts import Code, Input


class Neighborhood(Input):
    object_type: Code
    kind: str | None = None
    cursor: str | None = Field(default=None, max_length=1024)


def neighbors(object_type):
    from app.modules.action.models import ActionType
    from app.modules.dynamic.rules_models import Rule
    from app.modules.event.models import EventType
    from app.modules.semantics.models import BusinessCondition
    from app.modules.static.models import LinkType

    links = or_(LinkType.from_code == object_type, LinkType.to_code == object_type)
    return {
        "relations": (LinkType, links),
        "actions": (ActionType, ActionType.target_kind == object_type),
        "rules": (Rule, Rule.obj_kind == object_type),
        "events": (EventType, EventType.obj_kind == object_type),
        "conditions": (BusinessCondition, BusinessCondition.object_code == object_type),
    }


async def explore(session, user, arguments, *, request=None):
    from app.modules.qa import resource_catalog

    call = Neighborhood.model_validate(arguments)
    root = await resource_catalog.definition(session, user, "objects", call.object_type, request)
    result = await resource_catalog.search(session, user, kind=call.kind, cursor=call.cursor,
                                           object_type=call.object_type, request=request)
    adjacent = sorted({value for item in result["items"] for key, value in item.get("endpoints", {}).items()
                       if key in ("from", "to") and value != call.object_type})
    return {**result, "root": {"kind": "objects", "id": call.object_type,
                              "name": root["name"], "resourceVersion": root["resourceVersion"]},
            "adjacentObjectTypes": adjacent,
            "edgeMeaning": "declared_definition", "coveredKinds": list(neighbors(call.object_type)),
            "next": "按关系定义遍历真实对象，按条件定义核验状态，按动作定义检查可执行效果"}

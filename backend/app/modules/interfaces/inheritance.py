"""Interface inheritance preserves declared shared-property identities and concrete mappings."""

from sqlalchemy import cast, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.modules.interfaces.models import ObjectInterface


def invalid(message):
    raise AppError(message, code="INTERFACE_INHERITANCE_INVALID", status_code=422)


def slots(code, definitions, trail=()):
    if code in trail or len(trail) >= 8:
        invalid("接口继承不能循环且最多8层")
    definition = definitions.get(code)
    if definition is None:
        invalid(f"父接口 {code} 不在当前本体中")
    parents = definition.get("parents") or []
    if len(parents) != len(set(parents)):
        invalid("父接口不能重复")
    result = {}
    for parent in parents:
        for item in slots(parent, definitions, (*trail, code)):
            previous = result.get(item["propertyId"])
            result[item["propertyId"]] = {
                **item,
                "required": bool(item.get("required") or previous and previous.get("required")),
            }
    own = definition.get("properties") or []
    if len({item["propertyId"] for item in own}) != len(own):
        invalid("接口不能重复使用同一共享属性")
    for item in own:
        inherited = result.get(item["propertyId"])
        if inherited and inherited.get("required") and not item.get("required"):
            invalid("子接口不能取消父接口必需属性")
        result[item["propertyId"]] = item
    if len(result) > 500:
        invalid("继承后的接口最多500个共享属性")
    return list(result.values())


def members(code, definitions):
    fields = {item["propertyId"] for item in slots(code, definitions)}

    def extends(candidate, trail=()):
        if candidate == code:
            return True
        if candidate in trail or len(trail) >= 8:
            invalid("接口继承不能循环且最多8层")
        if candidate not in definitions:
            invalid(f"父接口 {candidate} 不在当前本体中")
        return any(
            extends(parent, (*trail, candidate)) for parent in definitions[candidate].get("parents") or []
        )

    result = {}
    for child, definition in definitions.items():
        if not extends(child):
            continue
        own = definition.get("implementations") or []
        if len({item["objectType"] for item in own}) != len(own):
            invalid("同一接口不能重复声明对象实现")
        for item in own:
            mapping = (
                dict(item["mapping"])
                if child == code
                else {key: value for key, value in item["mapping"].items() if key in fields}
            )
            previous = result.get(item["objectType"])
            if previous and previous["mapping"] != mapping:
                invalid("同一对象在父子接口中的共享属性映射冲突")
            result[item["objectType"]] = {"objectType": item["objectType"], "mapping": mapping}
    return list(result.values())


async def graph(session, row=None, *, root=None, descendants=True):
    statement = select(ObjectInterface).where(ObjectInterface.ontology_id == require_ontology_id(session))
    if root is None:
        rows = list(await session.scalars(statement))
    else:
        rows = list(await session.scalars(statement.where(ObjectInterface.code == root)))
        if row is not None and all(item.code != row.code for item in rows):
            rows.append(row)
        known = {item.code: item for item in rows}
        frontier = {root}
        if descendants:
            for _ in range(8):
                children = list(
                    await session.scalars(
                        statement.where(
                            ObjectInterface.code.not_in(known),
                            or_(
                                *(cast(ObjectInterface.parents, JSONB).contains([code]) for code in frontier)
                            ),
                        )
                    )
                )
                if not children:
                    break
                known.update({item.code: item for item in children})
                frontier = {item.code for item in children}
            else:
                invalid("接口继承最多8层")
        for _ in range(8):
            parents = {code for item in known.values() for code in getattr(item, "parents", None) or []} - known.keys()
            if not parents:
                break
            ancestors = list(await session.scalars(statement.where(ObjectInterface.code.in_(parents))))
            if {item.code for item in ancestors} != parents:
                invalid("父接口不存在")
            known.update({item.code: item for item in ancestors})
        else:
            invalid("接口继承最多8层")
        rows = list(known.values())
    if row is not None and all(item.code != row.code for item in rows):
        rows.append(row)
    return {
        item.code: {
            "parents": getattr(item, "parents", None) or [],
            "properties": item.properties or [],
            "implementations": item.implementations or [],
        }
        for item in rows
    }


async def resolved_slots(session, row):
    from sqlalchemy.ext.asyncio import AsyncSession

    if not isinstance(session, AsyncSession) or not (getattr(row, "parents", None) or []):
        code = getattr(row, "code", "__self__")
        return slots(
            code,
            {
                code: {
                    "parents": [],
                    "properties": list(getattr(row, "properties", None) or []),
                    "implementations": list(getattr(row, "implementations", None) or []),
                }
            },
        )
    return slots(row.code, await graph(session, row, root=row.code, descendants=False))


async def resolved_members(session, row):
    from sqlalchemy.ext.asyncio import AsyncSession

    if not isinstance(session, AsyncSession):
        return [
            {"objectType": item["objectType"], "mapping": dict(item["mapping"])}
            for item in (getattr(row, "implementations", None) or [])
        ]
    return members(row.code, await graph(session, row, root=row.code))

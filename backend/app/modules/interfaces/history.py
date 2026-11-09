"""Read interface definitions entirely from one saved ontology release."""

from copy import deepcopy

from app.core.errors import AppError, NotFound
from app.modules.interfaces.service import canonical_type
from app.modules.versioning.repo import ReleaseRepo


async def load_snapshot(session, ver):
    release = await ReleaseRepo(session).by_ver_or_404(ver)
    return deepcopy(release.snapshot or {})


def section(snapshot, name):
    value = snapshot.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise AppError("历史接口定义快照格式无效", code="INTERFACE_SNAPSHOT_INVALID", status_code=409)
    return value


def definition(snapshot, name, code):
    value = section(snapshot, name).get(code)
    if not isinstance(value, dict):
        raise NotFound("该定义在指定历史版本中不存在", details={"id": code})
    return value


def shared_property_detail(snapshot, code):
    value = definition(snapshot, "sharedProperties", code)
    return {"id": code, "name": value["name"], "type": canonical_type(value["type"]),
            "unit": value.get("unit") or "", "description": value.get("description") or "", "lockVersion": 0}


def interface_detail(snapshot, code):
    value = definition(snapshot, "objectInterfaces", code)
    resolved = []
    from app.modules.interfaces.inheritance import slots, members as inherited_members
    for slot in slots(code, section(snapshot, "objectInterfaces")):
        prop = shared_property_detail(snapshot, slot["propertyId"])
        resolved.append({key: item for key, item in prop.items() if key != "lockVersion"}
                        | {"required": bool(slot.get("required"))})
    objects = section(snapshot, "objectTypes")
    properties = section(snapshot, "properties")
    members = []
    for member in inherited_members(code, section(snapshot, "objectInterfaces")):
        object_code = member["objectType"]
        obj = objects.get(object_code) or {}
        candidates = properties.get(object_code) or {}
        members.append({"objectType": object_code, "mapping": deepcopy(member.get("mapping") or {}),
                        "name": obj.get("name") or object_code,
                        "properties": [{"api": api, "name": prop.get("name") or api,
                                        "type": canonical_type(prop.get("type") or ""), "unit": prop.get("unit") or ""}
                                       for api, prop in candidates.items()
                                       if not prop.get("sensitive") and prop.get("visibility") != "hidden"]})
    return {"id": code, "name": value["name"], "description": value.get("description") or "",
            "parents": value.get("parents") or [], "ownImplementations": deepcopy(value.get("implementations") or []),
            "properties": deepcopy(value.get("properties") or []), "resolvedProperties": resolved,
            "implementations": members, "rules": deepcopy(value.get("rules") or []), "lockVersion": 0}


def list_definitions(snapshot, name, page, kw=""):
    records = section(snapshot, name)
    term = kw.casefold()
    codes = [code for code, value in sorted(records.items())
             if not term or term in code.casefold() or term in value.get("name", "").casefold()]
    total = len(codes)
    params = page.clamp(total)
    detail = shared_property_detail if name == "sharedProperties" else interface_detail
    return {"items": [detail(snapshot, code) for code in codes[params.offset:params.offset + params.size]],
            "total": total, "page": params.page, "size": params.size}


def interface_rules(snapshot, code):
    value = definition(snapshot, "objectInterfaces", code)
    return {"items": deepcopy(value.get("rules") or []), "interfaceLockVersion": 0}

"""Definition validation and atomic working-version publication (never commits)."""

from sqlalchemy import func, inspect, or_, select
from sqlalchemy.orm.exc import StaleDataError

from app.common.auth import check_func
from app.common.ontology import require_ontology_id
from app.core.clock import now
from app.core.errors import AppError, DuplicateKey, Forbidden, NotFound, VersionConflict
from app.db.dialects import get_adapter
from app.modules.interfaces.models import ObjectInterface, SharedProperty
from app.modules.interfaces.schemas import Implementation, InterfaceProperty
from app.modules.static.models import ObjectStatus, ObjectType
from app.modules.static.permissions import direct_publish_enabled
from app.modules.versioning.repo import ReleaseRepo
from app.modules.versioning.service import PUBLISH_LOCK, VersioningService, next_ver


def canonical_type(value: str) -> str:
    """Normalize declared semantic types, retaining unknown types for rejection."""
    value = (value or "").strip().lower()
    aliases = {
        "string": ("string", "text", "long_text", "varchar", "char", "keyword", "字符串", "文本", "枚举", "enum"),
        "number": ("number", "integer", "int", "int32", "int64", "bigint", "smallint", "long", "short", "byte", "float", "float32", "float64", "double", "double precision", "decimal", "numeric", "real", "money", "percent", "整数", "小数", "数值", "数字", "金额", "百分比"),
        "boolean": ("boolean", "bool", "布尔"),
        "date": ("date", "日期"),
        "datetime": ("datetime", "timestamp", "timestamptz", "timestamp with time zone", "timestamp without time zone", "日期时间", "时间戳"),
        "json": ("json", "jsonb", "object", "对象"),
        "array": ("array", "list", "数组", "列表", "枚举列表"),
    }
    if value.endswith("[]"):
        return "array"
    value = value.split("(", 1)[0].strip()
    for canonical, names in aliases.items():
        if value in names:
            return canonical
    return value


def invalid(message: str, **details):
    raise AppError(message, code="INTERFACE_CONTRACT_INVALID", status_code=422, details=details or None)


def shared_property_detail(row: SharedProperty) -> dict:
    return {"id": row.code, "name": row.name, "type": row.type,
            "unit": row.unit or "", "description": row.description or "", "lockVersion": row.lock_version}


async def get_shared_property(session, code: str) -> SharedProperty:
    row = await session.scalar(select(SharedProperty).where(
        SharedProperty.ontology_id == require_ontology_id(session), SharedProperty.code == code))
    if row is None:
        raise NotFound("共享属性不存在")
    return row


async def get_interface(session, code: str) -> ObjectInterface:
    row = await session.scalar(select(ObjectInterface).where(
        ObjectInterface.ontology_id == require_ontology_id(session), ObjectInterface.code == code))
    if row is None:
        raise NotFound("对象接口不存在")
    return row


async def resolve_contract(session, row: ObjectInterface) -> list[dict]:
    """Resolve slots independently of rule validation, avoiding a rules dependency cycle."""
    oid = require_ontology_id(session)
    if row.ontology_id != oid:
        invalid("接口不属于当前本体")
    from app.modules.interfaces.inheritance import resolved_slots
    slots = [InterfaceProperty.model_validate(value) for value in await resolved_slots(session, row)]
    codes = [slot.property_id for slot in slots]
    if len(codes) != len(set(codes)):
        invalid("接口不能重复使用同一共享属性", interface=row.code)
    properties = {prop.code: prop for prop in await session.scalars(select(SharedProperty).where(
        SharedProperty.ontology_id == oid, SharedProperty.code.in_(codes)))} if codes else {}
    result = []
    for slot in slots:
        prop = properties.get(slot.property_id)
        if prop is None:
            invalid("接口引用的共享属性不存在", interface=row.code, propertyId=slot.property_id)
        kind = canonical_type(prop.type)
        if kind not in {"string", "number", "boolean", "date", "datetime", "json", "array"}:
            invalid("共享属性类型不受支持", propertyId=prop.code, type=prop.type)
        result.append({"id": prop.code, "name": prop.name, "type": kind, "unit": prop.unit or "",
                       "description": prop.description or "", "required": slot.required})
    return result


async def validate_interface(session, row: ObjectInterface) -> list[dict]:
    resolved = await resolve_contract(session, row)
    slots = {prop["id"]: prop for prop in resolved}
    from app.modules.interfaces.inheritance import resolved_members
    members = [Implementation.model_validate(value) for value in await resolved_members(session, row)]
    codes = [member.object_type for member in members]
    if len(codes) != len(set(codes)):
        invalid("同一具体对象不能重复实现接口", interface=row.code)
    objects = {obj.code: obj for obj in await session.scalars(select(ObjectType).where(
        ObjectType.ontology_id == require_ontology_id(session), ObjectType.code.in_([row.code, *codes]),
        ObjectType.status == ObjectStatus.published))}
    if row.code in objects:
        invalid("接口编码不能与具体对象编码重复", interface=row.code)
    for member in members:
        obj = objects.get(member.object_type)
        if obj is None:
            invalid("接口成员必须是当前本体已发布的具体对象", interface=row.code, objectType=member.object_type)
        props = {prop.api_name: prop for prop in obj.properties}
        if len(set(member.mapping.values())) != len(member.mapping):
            invalid("一个具体对象属性不能映射多个共享属性", objectType=obj.code)
        for code, slot in slots.items():
            if slot["required"] and code not in member.mapping:
                invalid("缺少必需的共享属性映射", objectType=obj.code, propertyId=code)
        for code, api in member.mapping.items():
            slot, prop = slots.get(code), props.get(api)
            if slot is None:
                invalid("映射包含接口未声明的共享属性", objectType=obj.code, propertyId=code)
            if prop is None or prop.is_sensitive or prop.visibility == "hidden":
                invalid("映射必须引用公开且非敏感的真实属性 API", objectType=obj.code, property=api)
            if canonical_type(prop.data_type) != slot["type"]:
                invalid("映射属性类型与共享属性不兼容", objectType=obj.code, propertyId=code, property=api)
            if (prop.unit or "").strip() != slot["unit"]:
                invalid("映射属性单位与共享属性不一致", objectType=obj.code, propertyId=code, property=api)
    if row.rules:
        from app.modules.interfaces.rules import validate_interface_rules
        await validate_interface_rules(session, row)
    return resolved


async def interface_detail(session, code: str) -> dict:
    row = await get_interface(session, code)
    resolved = await validate_interface(session, row)
    members = []
    from app.modules.interfaces.inheritance import resolved_members
    implementations = await resolved_members(session, row)
    codes = [member["objectType"] for member in implementations]
    objects = {obj.code: obj for obj in await session.scalars(select(ObjectType).where(
        ObjectType.ontology_id == require_ontology_id(session), ObjectType.code.in_(codes)))} if codes else {}
    for member in implementations:
        obj = objects[member["objectType"]]
        members.append({**member, "name": obj.display_name,
                        "properties": [{"api": prop.api_name, "name": prop.display_name,
                                        "type": canonical_type(prop.data_type), "unit": prop.unit or ""}
                                       for prop in obj.properties if not prop.is_sensitive and prop.visibility != "hidden"]})
    return {"id": row.code, "name": row.name, "description": row.description or "",
            "parents": row.parents or [], "ownImplementations": list(row.implementations or []),
            "properties": list(row.properties or []), "resolvedProperties": resolved,
            "implementations": members, "rules": list(row.rules or []), "lockVersion": row.lock_version}


async def acquire_contract_lock(session, user) -> None:
    check_func(user, "object-types", "manage")
    if not direct_publish_enabled(user):
        raise Forbidden("保存接口定义需要本体编辑和直接发布权限")
    require_ontology_id(session)
    await get_adapter(session).xact_lock(session, PUBLISH_LOCK)


def check_lock(row, lock_version: int) -> None:
    if row.lock_version != lock_version:
        raise VersionConflict()


async def publish_contract_change(session, user, note: str) -> str:
    await acquire_contract_lock(session, user)
    try:
        pending = list(session.new) + list(session.dirty)
        changed_interfaces = {row.code for row in pending if isinstance(row, ObjectInterface)
                              and any(inspect(row).attrs[field].history.has_changes()
                                      for field in ("properties", "implementations", "rules", "parents"))}
        changed_properties = {row.code for row in pending if isinstance(row, SharedProperty)
                              and any(inspect(row).attrs[field].history.has_changes() for field in ("type", "unit"))}
        await session.flush()
        from app.modules.interfaces.rules import finish_interface_rule_events, sync_interface_rules
        rows = list(await session.scalars(select(ObjectInterface).where(
            ObjectInterface.ontology_id == require_ontology_id(session)).order_by(ObjectInterface.code)))
        for row in rows:
            await validate_interface(session, row)
            if changed_interfaces or changed_properties:
                await sync_interface_rules(session, row, user)
        await session.flush()
        latest = await ReleaseRepo(session).latest()
        service = VersioningService()
        base = latest.ver if latest else None
        at = now()
        await finish_interface_rule_events(session, user, next_ver(base, at), at)
        snapshot = await service.provider.build_snapshot(session, base, [])
        release = await service._append(session, base, snapshot, [], {"interfaces": True},
            published_by=user.id, note=note, now=at, latest=latest, scope="working")
        return release.ver
    except StaleDataError as exc:
        raise VersionConflict() from exc


async def list_definitions(session, model, page, kw: str) -> dict:
    query = select(model).where(model.ontology_id == require_ontology_id(session))
    if kw:
        term = kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(or_(model.code.ilike(f"%{term}%", escape="\\"), model.name.ilike(f"%{term}%", escape="\\")))
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    params = page.clamp(total)
    rows = list(await session.scalars(query.order_by(model.code).offset(params.offset).limit(params.size)))
    items = [shared_property_detail(row) if model is SharedProperty else await interface_detail(session, row.code) for row in rows]
    return {"items": items, "total": total, "page": params.page, "size": params.size}


async def save_shared_property(session, user, body, code: str | None = None) -> dict:
    await acquire_contract_lock(session, user)
    if code is None:
        code = body.id
        if await session.scalar(select(SharedProperty.id).where(SharedProperty.code == code)):
            raise DuplicateKey("共享属性编码已存在")
        row = SharedProperty(code=code, ontology_id=require_ontology_id(session), created_by=user.id)
        session.add(row)
    else:
        row = await get_shared_property(session, code)
        check_lock(row, body.lock_version)
    kind = canonical_type(body.type)
    if kind not in {"string", "number", "boolean", "date", "datetime", "json", "array"}:
        invalid("共享属性类型不受支持", type=body.type)
    row.name, row.type, row.unit, row.description = body.name, kind, body.unit, body.description
    ver = await publish_contract_change(session, user, f"保存共享属性 {code}")
    return {**shared_property_detail(row), "ver": ver}


async def save_interface(session, user, body, code: str | None = None) -> dict:
    await acquire_contract_lock(session, user)
    creating = code is None
    if code is None:
        code = body.id
        if await session.scalar(select(ObjectInterface.id).where(ObjectInterface.code == code)):
            raise DuplicateKey("接口编码已存在")
        if await session.scalar(select(ObjectType.id).where(ObjectType.code == code)):
            invalid("接口编码不能与具体对象编码重复", id=code)
        row = ObjectInterface(code=code, ontology_id=require_ontology_id(session), created_by=user.id, rules=[])
        session.add(row)
    else:
        row = await get_interface(session, code)
        check_lock(row, body.lock_version)
    if hasattr(body, "name"):
        row.name = body.name
        if creating or "parents" in body.model_fields_set:
            row.parents = body.parents
        if creating or "description" in body.model_fields_set:
            row.description = body.description
        if creating or "properties" in body.model_fields_set:
            row.properties = [prop.model_dump(by_alias=True) for prop in body.properties]
    if creating or "implementations" in body.model_fields_set:
        row.implementations = [member.model_dump(by_alias=True) for member in body.implementations]
    ver = await publish_contract_change(session, user, f"保存对象接口 {code}")
    return {**await interface_detail(session, code), "ver": ver}


async def delete_shared_property(session, user, code, lock_version) -> dict:
    await acquire_contract_lock(session, user)
    row = await get_shared_property(session, code)
    check_lock(row, lock_version)
    for interface in await session.scalars(select(ObjectInterface)):
        if any(slot.get("propertyId") == code for slot in interface.properties or []):
            raise AppError("共享属性被接口引用，不能删除", code="SHARED_PROPERTY_IN_USE", status_code=409,
                           details={"interface": interface.code})
    await session.delete(row)
    return {"ver": await publish_contract_change(session, user, f"删除共享属性 {code}")}


async def delete_interface(session, user, code, lock_version) -> dict:
    await acquire_contract_lock(session, user)
    row = await get_interface(session, code)
    check_lock(row, lock_version)
    for other in await session.scalars(select(ObjectInterface)):
        if code in (other.parents or []):
            raise AppError("接口仍被子接口继承，不能删除", code="INTERFACE_IN_USE", status_code=409, details={"interface": other.code})
    if row.rules:
        raise AppError("请先删除接口公共规则，再删除接口", code="INTERFACE_IN_USE", status_code=409)
    await session.delete(row)
    return {"ver": await publish_contract_change(session, user, f"删除对象接口 {code}")}

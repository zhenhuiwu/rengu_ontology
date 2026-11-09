"""Full definition snapshots; old snapshots without these sections remain untouched."""

from sqlalchemy import select

from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.modules.interfaces.models import ObjectInterface, SharedProperty
from app.modules.interfaces.schemas import ObjectInterfaceCreate, SharedPropertyCreate
from app.modules.interfaces.service import shared_property_detail, validate_interface
from app.modules.versioning.models import OntologyRelease


class SharedPropertiesSection:
    section = "sharedProperties"

    async def build_section(self, session, base, change_order_ids):
        rows = await session.scalars(select(SharedProperty).where(
            SharedProperty.ontology_id == require_ontology_id(session)).order_by(SharedProperty.code))
        return {row.code: {key: value for key, value in shared_property_detail(row).items()
                           if key != "lockVersion"} for row in rows}

    def seed_section(self, ver, ctx):
        return {}

    async def restore_section(self, session, content, *, release_id):
        if not isinstance(content, dict):
            raise AppError("共享属性快照无效", code="INTERFACE_SNAPSHOT_INVALID", status_code=409)
        release = await session.get(OntologyRelease, release_id)
        target_interfaces = release.snapshot.get("objectInterfaces")
        current = {row.code: row for row in await session.scalars(select(SharedProperty))}
        removed = set(current) - set(content)
        references = (target_interfaces.values() if isinstance(target_interfaces, dict) else
                      await session.scalars(select(ObjectInterface)))
        for interface in references:
            slots = interface.get("properties", []) if isinstance(interface, dict) else interface.properties
            if any(slot.get("propertyId") in removed for slot in slots or []):
                raise AppError("恢复快照将删除仍被接口引用的共享属性", code="SHARED_PROPERTY_IN_USE", status_code=409)
        for code, definition in content.items():
            payload = SharedPropertyCreate.model_validate({**definition, "id": code})
            row = current.get(code)
            if row is None:
                row = SharedProperty(code=code, ontology_id=require_ontology_id(session))
                session.add(row)
            for field in ("name", "type", "unit", "description"):
                setattr(row, field, getattr(payload, field))
        for code in removed:
            await session.delete(current[code])
        await session.flush()


class ObjectInterfacesSection:
    section = "objectInterfaces"

    async def build_section(self, session, base, change_order_ids):
        result = {}
        for row in await session.scalars(select(ObjectInterface).where(
                ObjectInterface.ontology_id == require_ontology_id(session)).order_by(ObjectInterface.code)):
            await validate_interface(session, row)
            result[row.code] = {"id": row.code, "name": row.name, "description": row.description or "",
                                "parents": list(row.parents or []),
                                "properties": list(row.properties or []),
                                "implementations": list(row.implementations or []), "rules": list(row.rules or [])}
        return result

    def seed_section(self, ver, ctx):
        return {}

    async def restore_section(self, session, content, *, release_id):
        if not isinstance(content, dict):
            raise AppError("对象接口快照无效", code="INTERFACE_SNAPSHOT_INVALID", status_code=409)
        current = {row.code: row for row in await session.scalars(select(ObjectInterface))}
        for code, definition in content.items():
            fields = {key: value for key, value in definition.items() if key != "rules"}
            payload = ObjectInterfaceCreate.model_validate({**fields, "id": code})
            row = current.get(code)
            if row is None:
                row = ObjectInterface(code=code, ontology_id=require_ontology_id(session))
                session.add(row)
            row.name, row.description = payload.name, payload.description
            row.parents = payload.parents
            row.properties = [slot.model_dump(by_alias=True) for slot in payload.properties]
            row.implementations = [member.model_dump(by_alias=True) for member in payload.implementations]
            row.rules = list(definition.get("rules") or [])
        for code in set(current) - set(content):
            await session.delete(current[code])
        # Static object/property sections restore later; the coordinator validates after all hooks.
        await session.flush()


BUILDERS = [SharedPropertiesSection(), ObjectInterfacesSection()]

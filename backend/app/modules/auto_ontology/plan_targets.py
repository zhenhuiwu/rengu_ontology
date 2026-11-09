"""Additional build-plan targets reuse their normal versioned writers."""
import hashlib
import json
from typing import Literal

from sqlalchemy import select

from app.common.auth import check_func
from app.core.errors import AppError, NotFound, VersionConflict
from app.modules.auto_ontology.assistant_contracts import clean_json

ExtraTarget = Literal["lifecycle", "shared_property", "interface", "collection", "governance", "connection", "read_binding"]
PAGES = {"lifecycle": "object-types", "shared_property": "object-types", "interface": "object-types",
         "collection": "object-types", "governance": "roles", "connection": "connections", "read_binding": "connections"}
FIELDS = {
    "lifecycle": {"objectType": "str", "field": "str", "desc": "str", "states": "rows", "transitions": "rows"},
    "shared_property": {"id": "str", "name": "str", "type": "str", "unit": "str", "description": "str"},
    "interface": {"id": "str", "name": "str", "description": "str", "parents": "strings", "properties": "rows", "implementations": "rows"},
    "collection": {"name": "str", "objectType": "str", "mode": "str", "query": "object", "ids": "strings"},
    "governance": {"classes": "rows", "levels": "rows", "purposes": "rows", "grants": "rows", "resources": "rows", "downgrades": "rows"},
    "connection": {"name": "str", "type": "str", "host": "str", "port": "int", "database": "str", "user": "str", "ssl": "bool",
                   "compatMode": "str", "databaseMode": "str", "erpSystem": "str", "appId": "str", "owner": "str", "mode": "str", "cron": "str"},
    "read_binding": {"objectType": "str", "readColumns": "strings", "writeColumns": "strings", "declaredUniqueKey": "str"},
}


def clean(target, patch):
    clean_json(patch)
    if not isinstance(patch, dict) or set(patch) - FIELDS[target].keys():
        raise ValueError("构建计划包含该模块不支持的字段")
    for key, value in patch.items():
        kind = FIELDS[target][key]
        if value is None and target == "connection" and key in {"compatMode", "databaseMode", "erpSystem", "appId"}:
            continue
        if value is None and target == "read_binding" and key == "declaredUniqueKey":
            continue
        valid = {"str": isinstance(value, str), "int": type(value) is int, "bool": type(value) is bool,
                 "rows": isinstance(value, list) and all(isinstance(v, dict) for v in value),
                 "strings": isinstance(value, list) and all(isinstance(v, str) for v in value), "object": isinstance(value, dict)}[kind]
        if not valid:
            raise ValueError(f"字段 {key} 的类型无效")
    return patch


def fingerprint(target, code, base, version):
    return hashlib.sha256(json.dumps([target, code, base, version], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


async def base(session, user, target, code, *, lock=False):
    check_func(user, PAGES[target], "manage")
    if target == "lifecycle":
        from app.modules.static.models import ObjectType
        from app.modules.dynamic.rules_models import Lifecycle
        from app.modules.dynamic.sections import lifecycle_def
        from app.modules.dynamic.lifecycle_edit import StateIn, TransitionIn
        obj = await session.scalar(select(ObjectType).where(ObjectType.ontology_id == user.ontology_id, ObjectType.code == code))
        if obj is None:
            raise NotFound("生命周期对象不存在")
        row = await session.scalar(select(Lifecycle).where(Lifecycle.object_type_id == obj.id))
        value = await lifecycle_def(session, row) if row else {}
        value = {"objectType": code, "field": value.get("field", ""), "desc": value.get("desc", ""),
                 "states": [StateIn.model_validate(v).model_dump(by_alias=True) for v in value.get("states", [])],
                 "transitions": [TransitionIn.model_validate(v).model_dump(by_alias=True) for v in value.get("transitions", [])]}
        version = row.version if row else 0
    elif target in {"interface", "shared_property"}:
        from app.modules.interfaces import service
        if target == "interface":
            item = await service.interface_detail(session, code)
            value = {key: item[key] for key in FIELDS[target] if key in item}
            value["implementations"] = item["ownImplementations"]
        else:
            item = service.shared_property_detail(await service.get_shared_property(session, code))
            value = {key: item[key] for key in FIELDS[target]}
        version = item["lockVersion"]
    elif target == "collection":
        from app.modules.delivery.models import ObjectCollection
        from app.modules.delivery.service import get_row
        row = await get_row(session, user, ObjectCollection, code, lock)
        value, version = {"name": row.name, "objectType": row.object_type, **row.definition}, row.lock_version
    elif target == "governance":
        if code != "current":
            raise ValueError("治理策略标识使用 current")
        from app.modules.governance.router import read_policy
        item = await read_policy(session, user)
        value, version = item["definition"], item["revision"]
    elif target == "read_binding":
        from app.modules.static.models import ObjectType
        from app.modules.data import governed_router as bindings
        from app.modules.data.models import Datasource
        bindings.authorize(user)
        obj = await session.scalar(select(ObjectType).where(ObjectType.ontology_id == user.ontology_id, ObjectType.code == code))
        if obj is None:
            raise NotFound("请先完成目标对象定义")
        sources = list(await session.scalars(select(Datasource).where(Datasource.ontology_id == user.ontology_id, (Datasource.code == obj.datasource_name) | (Datasource.name == obj.datasource_name))))
        if len(sources) > 1:
            raise ValueError("对象来源连接不唯一，请使用明确的连接编码")
        external = bool(sources and sources[0].type.value in {"达梦 DM8", "MySQL", "Elasticsearch"})
        if lock:
            from app.db.dialects import get_adapter
            adapter = get_adapter(session)
            if external:
                await adapter.xact_lock(session, f"external.mirror.{user.ontology_id}.{code}")
                await adapter.xact_lock(session, f"external.read.binding.{user.ontology_id}.{code}")
            else:
                await adapter.xact_lock(session, f"governed.binding.{user.ontology_id}")
        item = await bindings.external_detail(code, session, user) if external else await bindings.detail(code, session, user)
        value = {"objectType": code, "readColumns": item["readColumns"], "writeColumns": item.get("writeColumns", [])}
        if external:
            value["declaredUniqueKey"] = item.get("declaredUniqueKey")
        version = item["version"] if external else item["bindingVersion"]
    else:
        from app.modules.data.models import Datasource, ExternalCdcSubscription
        from app.modules.data.router import get_datasource
        row = await session.scalar(select(Datasource).where(Datasource.ontology_id == user.ontology_id, Datasource.code == code))
        if row is None:
            raise NotFound("先在数据连接中保存连接和凭据，再将其配置加入计划")
        if lock:
            # Same lock order as DatasourceService.update; never copy credentials into a plan.
            from app.db.dialects import get_adapter
            codes = list(await session.scalars(select(ExternalCdcSubscription.object_code).where(ExternalCdcSubscription.datasource_code == code).order_by(ExternalCdcSubscription.object_code)))
            for object_code in codes:
                await get_adapter(session).xact_lock(session, f"external.mirror.{user.ontology_id}.{object_code}")
            await session.execute(select(ExternalCdcSubscription).where(ExternalCdcSubscription.datasource_code == code).order_by(ExternalCdcSubscription.object_code).with_for_update())
            await session.refresh(row, with_for_update=True)
        item = (await get_datasource(code, session)).model_dump(by_alias=True, mode="json")
        value = {key: item[key] for key in FIELDS[target] if key in item}
        value.update(mode=item["sync"]["mode"], cron=item["sync"]["cron"])
        version = row.lock_version
    clean_json(value)
    return {"targetId": code, "version": str(version), "lockVersion": version,
            "baseDigest": fingerprint(target, code, value, version), "base": value}


async def apply(session, user, target, code, patch, review, request=None):
    check_func(user, PAGES[target], "manage")
    if target == "read_binding":
        code = (review.get("edit") or {}).get("targetId")
        if not code:
            raise ValueError("数据绑定须先读取实际对象与来源合同")
    original = await base(session, user, target, code, lock=True) if code else None
    if original and original["baseDigest"] != (review.get("edit") or {}).get("baseDigest"):
        raise VersionConflict()
    value = {**(original["base"] if original else {}), **clean(target, patch)}
    if original and any(value.get(key) != original["base"].get(key) for key in ("id", "objectType") if key in original["base"]):
        raise ValueError("已有定义的身份或目标对象不能在计划中更换")
    version = original["lockVersion"] if original else 0
    if target == "lifecycle":
        from app.modules.dynamic.lifecycle_edit import LifecycleSaveIn, save_lifecycle
        object_code = value.pop("objectType")
        if not code:
            current = await base(session, user, target, object_code)
            if current["lockVersion"]:
                raise AppError("对象已有生命周期，请以编辑步骤重新读取原定义", code="BUILD_TARGET_EXISTS", status_code=409)
        result = await save_lifecycle(session, user, object_code, LifecycleSaveIn.model_validate({**value, "expectedVersion": version, "releaseLockVersion": review["releaseLockVersion"]}))
        return {**result, "targetId": object_code}
    if target in {"shared_property", "interface"}:
        from app.modules.interfaces import schemas, service
        if code:
            value.pop("id", None)
            value["lockVersion"] = version
        schema = (schemas.ObjectInterfacePut if code else schemas.ObjectInterfaceCreate) if target == "interface" else (schemas.SharedPropertyPut if code else schemas.SharedPropertyCreate)
        writer = service.save_interface if target == "interface" else service.save_shared_property
        return await writer(session, user, schema.model_validate(value), code)
    if target == "collection":
        from app.modules.delivery.router import CollectionIn, CollectionPut, create_collection, update_collection
        return await update_collection(code, CollectionPut.model_validate({**value, "lockVersion": version}), session, user) if code else await create_collection(CollectionIn.model_validate(value), session, user)
    if target == "governance":
        from app.modules.governance.router import save_policy
        from app.modules.governance.schemas import PolicySave
        return {**await save_policy(PolicySave.model_validate({"revision": version, "definition": value}), session, user, request), "targetId": "current"}
    if target == "read_binding":
        from app.modules.data import governed_router as bindings
        if "declaredUniqueKey" in original["base"]:
            if value.get("writeColumns"):
                raise ValueError("外部只读绑定不能赋予源库写权限")
            result = await bindings.external_save(code, bindings.ExternalBindingIn.model_validate({"version": version, "readColumns": value["readColumns"], "declaredUniqueKey": value.get("declaredUniqueKey")}), session, user, request)
        else:
            result = await bindings.save(code, bindings.BindingIn.model_validate({"bindingVersion": version, "readColumns": value["readColumns"], "writeColumns": value.get("writeColumns", [])}), session, user)
        return {**result, "targetId": code}
    if not code:
        raise ValueError("数据连接步骤须选择已在连接页面保存凭据的连接")
    from app.modules.data.schemas import DatasourceUpdate
    from app.modules.data.router import update_datasource
    result = await update_datasource(code, DatasourceUpdate.model_validate(value), session, user)
    return {"targetId": result.id}

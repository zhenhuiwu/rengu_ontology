from copy import deepcopy
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import ConfigDict, Field
from sqlalchemy import func, select

from app.common.auth import CurrentUserDep, check_func
from app.core.errors import AppError
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.auto_ontology.assistant_contracts import clean_draft
from app.modules.delivery import service as svc
from app.modules.delivery.models import DefinitionBranch, ObjectCollection, PackageInstall
from app.modules.qa.explore_api import ExploreIn, _bind, _read_consistency, _read_source_metadata, _safe_item
from app.modules.qa.object_source import check_object_read

router = APIRouter(tags=["delivery"])


class Input(ApiModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class VersionIn(Input):
    lock_version: int = Field(ge=1, strict=True)


class CollectionIn(Input):
    name: str = Field(min_length=1, max_length=120)
    object_type: str = Field(min_length=1, max_length=64)
    mode: Literal["dynamic", "fixed"] = "dynamic"
    query: ExploreIn = Field(default_factory=ExploreIn)
    ids: list[str] = Field(default_factory=list, max_length=5000)


class CollectionPut(CollectionIn):
    lock_version: int = Field(ge=1, strict=True)


def collection_public(row):
    return {"id": row.code, "name": row.name, "objectType": row.object_type,
            "definition": row.definition, "lockVersion": row.lock_version}


async def validate_collection(body, session, user):
    check_func(user, "object-types", "manage")
    check_object_read(user)
    _, binding = await _bind(session, body.object_type, None)
    if binding is None:
        raise AppError("请先完成对象数据绑定", code="COLLECTION_OBJECT_UNBOUND", status_code=422)
    binding.check(body.query.filters, "筛选")
    if body.query.sort:
        binding.check([body.query.sort.removeprefix("-")], "排序")
    for key, value in body.query.filters.items():
        binding.cond(key, value)
    if any(not value or len(value) > 512 or any(ord(c) < 32 for c in value) for value in body.ids):
        raise AppError("集合对象编号无效", code="COLLECTION_ID_INVALID", status_code=422)
    if body.mode == "fixed" and not body.ids:
        raise AppError("固定集合至少选择一个对象", code="COLLECTION_IDS_REQUIRED", status_code=422)
    return {"mode": body.mode, "query": body.query.model_dump(by_alias=True, exclude={"page", "size", "with_facets"}),
            "ids": sorted(set(body.ids)) if body.mode == "fixed" else []}


@router.get("/collections")
async def collections(session: SessionDep, user: CurrentUserDep, page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100),
                      objectType: str | None = None, kw: str = Query("", max_length=120)):
    check_func(user, "object-types", "view")
    statement = select(ObjectCollection).where(ObjectCollection.ontology_id == user.ontology_id)
    if objectType:
        statement = statement.where(ObjectCollection.object_type == objectType)
    if kw:
        statement = statement.where(ObjectCollection.name.contains(kw, autoescape=True) | ObjectCollection.code.contains(kw, autoescape=True))
    total = await session.scalar(select(func.count()).select_from(statement.subquery()))
    rows = await session.scalars(statement.order_by(ObjectCollection.id.desc()).offset((page - 1) * size).limit(size))
    return {"items": [collection_public(row) for row in rows], "total": total, "page": page, "size": size}


@router.get("/collections/{code}", dependencies=[Depends(require_api_scope("objects:read"))])
async def collection_definition(code: str, session: SessionDep, user: CurrentUserDep):
    from app.modules.delivery.collections import definition
    return collection_public(await definition(session, user, code))


@router.post("/collections", status_code=201)
async def create_collection(body: CollectionIn, session: SessionDep, user: CurrentUserDep):
    definition = await validate_collection(body, session, user)
    row = ObjectCollection(code=f"SET-{uuid4().hex}", ontology_id=user.ontology_id, created_by=user.id,
                           name=body.name, object_type=body.object_type, definition=definition)
    session.add(row)
    await session.flush()
    return collection_public(row)


@router.put("/collections/{code}")
async def update_collection(code: str, body: CollectionPut, session: SessionDep, user: CurrentUserDep):
    row = await svc.get_row(session, user, ObjectCollection, code, True)
    svc.version(row, body.lock_version)
    row.definition = await validate_collection(body, session, user)
    row.name, row.object_type = body.name, body.object_type
    await session.flush()
    return collection_public(row)


@router.delete("/collections/{code}")
async def delete_collection(code: str, session: SessionDep, user: CurrentUserDep, lockVersion: int = Query(ge=1)):
    check_func(user, "object-types", "manage")
    row = await svc.get_row(session, user, ObjectCollection, code, True)
    svc.version(row, lockVersion)
    from app.modules.dynamic.rules_models import Rule
    from app.modules.automation.models import Automation
    rule = await session.scalar(select(Rule.code).where(Rule.trigger["collection"]["id"].as_string() == code).limit(1))
    if rule:
        raise AppError(f"规则 {rule} 仍使用该集合，请先修改规则目标", code="COLLECTION_IN_USE", status_code=409)
    for flow in await session.scalars(select(Automation)):
        if any((step.get("collection") or {}).get("id") == code for step in flow.definition.get("steps", [])):
            raise AppError(f"流程 {flow.code} 仍使用该集合，请先修改流程目标", code="COLLECTION_IN_USE", status_code=409)
    await session.delete(row)
    return {"deleted": True}


@router.post("/collections/{code}/query", dependencies=[Depends(require_api_scope("objects:read"))])
async def query_collection(code: str, body: ExploreIn, session: SessionDep, user: CurrentUserDep):
    from app.modules.delivery import collections as collection_service

    row = await collection_service.definition(session, user, code)
    binding, statement = await collection_service.query(session, user, row, body)
    async with binding.read(session) as reader:
        total = (await reader.execute(select(func.count()).select_from(statement.subquery()))).scalar_one()
        page = min(body.page, max(1, -(-total // body.size)))
        rows = (await reader.execute(statement.offset((page - 1) * body.size).limit(body.size))).mappings().all()
    return {"collectionId": row.code, "collectionVersion": row.lock_version, "objectType": row.object_type,
            "items": [await _safe_item(session, user, binding, item) for item in rows], "total": total, "page": page, "size": body.size,
            "dataSource": _read_source_metadata(binding), "consistency": _read_consistency(binding)}


class SelectionIn(Input):
    name: str = Field(min_length=1, max_length=120)
    keys: list[str] = Field(min_length=1, max_length=100)


@router.get("/delivery/catalog")
async def catalog(session: SessionDep, user: CurrentUserDep, application: bool = False):
    svc.access(user)
    return {"items": await (svc.package_catalog(session, user) if application else svc.inventory(session, user))}


@router.get("/delivery/targets/tables/{table_id}")
async def target_table_columns(table_id: int, session: SessionDep, user: CurrentUserDep):
    from app.modules.delivery.object_bindings import table_columns
    svc.access(user, True)
    return await table_columns(session, user, table_id)


@router.get("/delivery/targets")
async def delivery_targets(session: SessionDep, user: CurrentUserDep, application: bool = False):
    svc.access(user)
    systems, functions = [], []
    if user.func.get("external-systems") in {"view", "manage"}:
        from app.modules.integration.adapters import get_adapter
        from app.modules.integration.models import ExtSystem
        from app.modules.integration.service import is_writeback_target

        rows = await session.scalars(select(ExtSystem).where(ExtSystem.ontology_id == user.ontology_id))
        for system in rows:
            if not is_writeback_target(system):
                continue
            channels = []
            if system.idempotent and system.idem_header.lower() == "idempotency-key":
                try:
                    adapter = get_adapter(system, "effect")
                    channels = [{"key": key, "actions": sorted(adapter.config.actions)} for key in adapter.config.effect_paths]
                except AppError:
                    pass
            systems.append({"id": system.code, "name": system.name, "category": system.category,
                            "endpoints": [{k: endpoint.get(k) for k in ("id", "name", "method", "path", "httpMapping")}
                                          for endpoint in system.http_endpoints or [] if endpoint.get("purpose") == "action"],
                            "effectChannels": channels})
    if user.func.get(svc.PAGES["function"]) in {"view", "manage"}:
        from app.modules.functions.remote import targets

        functions = [target.public() for target in targets(user.ontology_id)]
    choices = {"systems": systems, "functions": functions}
    if application:
        from app.modules.delivery import baseline_assets, logic_assets, object_bindings, workshop_assets
        for module in (logic_assets, workshop_assets, object_bindings, baseline_assets):
            choices.update(await module.binding_choices(session, user))
    return choices


@router.get("/delivery/definitions/{target}/{code}")
async def definition(target: str, code: str, session: SessionDep, user: CurrentUserDep):
    svc.access(user)
    return await svc.read_node(session, user, f"{target}/{code}")


@router.get("/delivery/branches")
async def branches(session: SessionDep, user: CurrentUserDep, page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100)):
    svc.access(user)
    statement = select(DefinitionBranch).where(DefinitionBranch.ontology_id == user.ontology_id)
    total = await session.scalar(select(func.count()).select_from(statement.subquery()))
    rows = await session.scalars(statement.order_by(DefinitionBranch.id.desc()).offset((page - 1) * size).limit(size))
    # Do not leak definitions after module permission withdrawal.
    items = [svc.branch_public(row) for row in rows if all(user.func.get(svc.PAGES[key.partition('/')[0]]) == "manage" for key in row.base)]
    return {"items": items, "total": total, "page": page, "size": size}


@router.get("/delivery/branches/{code}")
async def branch(code: str, session: SessionDep, user: CurrentUserDep):
    svc.access(user)
    row = await svc.get_row(session, user, DefinitionBranch, code)
    for key in row.base:
        check_func(user, svc.PAGES[key.partition('/')[0]], "manage")
    return svc.branch_public(row)


@router.post("/delivery/branches", status_code=201)
async def create_branch(body: SelectionIn, session: SessionDep, user: CurrentUserDep):
    return await svc.create_branch(session, user, body.name, body.keys)


class BranchChangeIn(VersionIn):
    key: str = Field(min_length=1, max_length=100)
    patch: dict = Field(min_length=1, max_length=32)


@router.put("/delivery/branches/{code}")
async def change_branch(code: str, body: BranchChangeIn, session: SessionDep, user: CurrentUserDep):
    svc.access(user, True)
    row = await svc.get_row(session, user, DefinitionBranch, code, True)
    for key in row.base:
        check_func(user, svc.PAGES[key.partition('/')[0]], "manage")
    svc.version(row, body.lock_version)
    if row.state != "open" or body.key not in row.base:
        raise AppError("分支已合并或定义不在此分支中", code="BRANCH_NOT_EDITABLE", status_code=409)
    node = row.base[body.key]
    check_func(user, svc.PAGES[node["target"]], "manage")
    value = deepcopy(row.changes)
    current = value.get(body.key, node["draft"])
    patch = {key: new for key, new in body.patch.items() if key not in current or current[key] != new}
    try:
        patch = clean_draft(node["target"], patch)
    except (TypeError, ValueError) as error:
        raise AppError("分支修改的字段值不符合定义合同", code="DEFINITION_EDIT_INVALID", status_code=422) from error
    value[body.key] = {**current, **patch}
    row.changes = value
    await session.flush()
    return svc.branch_public(row)


class MergeIn(VersionIn):
    choices: dict[str, dict[str, Literal["ours", "theirs"]]] = Field(default_factory=dict)
    review_digest: str | None = None


@router.post("/delivery/branches/{code}/compare")
async def compare_branch(code: str, body: MergeIn, session: SessionDep, user: CurrentUserDep):
    row = await svc.get_row(session, user, DefinitionBranch, code)
    svc.version(row, body.lock_version)
    return await svc.branch_preview(session, user, row, body.choices)


@router.post("/delivery/branches/{code}/precheck")
@router.post("/delivery/branches/{code}/precheck/run")
async def branch_precheck(code: str, body: MergeIn, session: SessionDep, user: CurrentUserDep, request: Request):
    svc.access(user, True)
    row = await svc.get_row(session, user, DefinitionBranch, code)
    return await svc.branch_precheck(session, user, row, body, start=request.url.path.endswith("/run"))


@router.post("/delivery/branches/{code}/merge")
async def merge_branch(code: str, body: MergeIn, session: SessionDep, user: CurrentUserDep):
    svc.access(user, True)
    row = await svc.get_row(session, user, DefinitionBranch, code, True)
    for key in row.base:
        check_func(user, svc.PAGES[key.partition('/')[0]], "manage")
    if row.state == "merged":
        return svc.branch_public(row)
    svc.version(row, body.lock_version)
    return await svc.merge_branch(session, user, row, body.choices, body.review_digest)


@router.delete("/delivery/branches/{code}")
async def delete_branch(code: str, session: SessionDep, user: CurrentUserDep, lockVersion: int = Query(ge=1)):
    svc.access(user, True)
    row = await svc.get_row(session, user, DefinitionBranch, code, True)
    for key in row.base:
        check_func(user, svc.PAGES[key.partition('/')[0]], "manage")
    svc.version(row, lockVersion)
    if row.state != "open":
        raise AppError("已合并的分支不可删除", code="BRANCH_NOT_DELETABLE", status_code=409)
    name = row.name
    await session.delete(row)
    await session.flush()
    from app.common.audit import audit

    await audit(session, user, action="删除定义分支", target=f"{name} ({code})")
    return {"deleted": True}


@router.post("/delivery/packages/export")
async def export_package(body: SelectionIn, session: SessionDep, user: CurrentUserDep):
    result = await svc.export_package(session, user, body.name, body.keys)
    from app.common.audit import audit

    await audit(session, user, action="导出依赖包", target=body.name)
    return result


class PackageIn(Input):
    manifest: dict
    mapping: dict = Field(default_factory=dict, max_length=100)
    review_digest: str | None = None


@router.post("/delivery/packages/preflight")
async def preflight(body: PackageIn, session: SessionDep, user: CurrentUserDep):
    return await svc.preflight(session, user, body.manifest, body.mapping)


@router.post("/delivery/packages/install", status_code=201)
async def create_install(body: PackageIn, session: SessionDep, user: CurrentUserDep):
    return await svc.create_install(session, user, body.manifest, body.mapping, body.review_digest)


@router.get("/delivery/packages/installs")
async def installs(session: SessionDep, user: CurrentUserDep, page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100)):
    svc.access(user)
    statement = select(PackageInstall).where(PackageInstall.ontology_id == user.ontology_id, PackageInstall.created_by == user.id)
    total = await session.scalar(select(func.count()).select_from(statement.subquery()))
    rows = await session.scalars(statement.order_by(PackageInstall.id.desc()).offset((page - 1) * size).limit(size))
    return {"items": [svc.install_public(row) for row in rows], "total": total, "page": page, "size": size}


@router.post("/delivery/packages/installs/{code}/advance")
async def advance_install(code: str, body: VersionIn, session: SessionDep, user: CurrentUserDep):
    row = await svc.get_row(session, user, PackageInstall, code, True)
    if row.created_by != user.id:
        raise AppError("只能继续自己创建的迁移", code="FORBIDDEN", status_code=403)
    svc.version(row, body.lock_version)
    return await svc.advance_install(session, user, row)


async def revision_install(code, session, user, *, lock=False):
    svc.access(user, True)
    row = await svc.get_row(session, user, PackageInstall, code, lock)
    if row.created_by != user.id:
        raise AppError("只能修订自己创建的迁移", code="FORBIDDEN", status_code=403)
    for node in row.manifest["nodes"].values():
        check_func(user, svc.package_page(node["target"]), "manage")
    return row


class InstallMappingIn(VersionIn):
    mapping: dict = Field(default_factory=dict, max_length=100)
    review_digest: str | None = None
    reviewed_completed_keys: list[str] = Field(default_factory=list, max_length=100)


@router.get("/delivery/packages/installs/{code}")
async def install_detail(code: str, session: SessionDep, user: CurrentUserDep):
    return svc.install_revision_public(await revision_install(code, session, user))


@router.post("/delivery/packages/installs/{code}/preflight")
async def preflight_install(code: str, body: InstallMappingIn, session: SessionDep, user: CurrentUserDep):
    row = await revision_install(code, session, user, lock=True)
    svc.version(row, body.lock_version)
    return await svc.install_revision_preview(session, user, row, body.mapping)


@router.put("/delivery/packages/installs/{code}/mapping")
async def update_install_mapping(code: str, body: InstallMappingIn, session: SessionDep, user: CurrentUserDep):
    row = await revision_install(code, session, user, lock=True)
    svc.version(row, body.lock_version)
    return await svc.revise_install_mapping(session, user, row, body.mapping, body.review_digest, body.reviewed_completed_keys)


@router.get("/delivery/sdk/typescript", dependencies=[Depends(require_api_scope("meta:read"))])
async def typescript_sdk(session: SessionDep, user: CurrentUserDep, request: Request):
    from app.modules.delivery.sdk import generate
    from app.modules.static.capabilities import capabilities

    if user.api_scopes is None or "meta:read" not in user.api_scopes:
        svc.access(user)
    metadata = await capabilities(session, user, request)
    return Response(generate(metadata), media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="rengu-ontology-sdk.ts"'})


@router.get("/delivery/sdk/python", dependencies=[Depends(require_api_scope("meta:read"))])
async def python_sdk(session: SessionDep, user: CurrentUserDep, request: Request):
    from app.modules.delivery.python_sdk import generate_python
    from app.modules.static.capabilities import capabilities

    if user.api_scopes is None or "meta:read" not in user.api_scopes:
        svc.access(user)
    metadata = await capabilities(session, user, request)
    return Response(generate_python(metadata), media_type="text/x-python; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="rengu_ontology_sdk.py"'})


@router.get("/delivery/openapi.json", dependencies=[Depends(require_api_scope("meta:read"))])
async def openapi_spec(session: SessionDep, user: CurrentUserDep, request: Request):
    from app.common.ontology import require_ontology_id
    from app.modules.delivery.openapi_export import generate_openapi
    from app.modules.static.capabilities import capabilities

    if user.api_scopes is None or "meta:read" not in user.api_scopes:
        svc.access(user)
    metadata = await capabilities(session, user, request)
    return generate_openapi(metadata, ontology_id=require_ontology_id(session))

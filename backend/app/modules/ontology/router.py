import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import ConfigDict, Field, model_validator
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.exc import IntegrityError

from app.common.auth import CurrentUserDep
from app.common.pagination import PageParams
from app.core.errors import AppError, Conflict, DuplicateKey, Forbidden, NotFound
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.admin.models import SysRole, SysUser, UserStatus
from app.modules.ontology.models import OntologyMember, OntologyRoleBinding, OntologyWorkspace

router = APIRouter(tags=["ontology-workspaces"])


class WorkspaceIn(ApiModel):
    code: str = Field(pattern=r"^[a-z][a-z0-9-]{1,62}$")
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    domain: str = Field(default="", max_length=64)


def workspace_item(workspace: OntologyWorkspace, role: str) -> dict:
    return {
        "workersPaused": workspace.workers_paused,
        "id": workspace.id,
        "code": workspace.code,
        "name": workspace.name,
        "description": workspace.description,
        "domain": workspace.domain,
        "isDefault": workspace.is_default,
        "role": role,
        "lockVersion": workspace.lock_version,
    }


async def db_user_id(session, code: str) -> int:
    return await session.scalar(select(SysUser.id).where(SysUser.code == code))


async def workspace_directory(
    session,
    user,
    request: Request,
    page: int | None = None,
    size: int = 10,
) -> dict:
    user_id = await db_user_id(session, user.id)
    query = (
        select(OntologyWorkspace, OntologyMember.role)
        .join(OntologyMember, OntologyMember.ontology_id == OntologyWorkspace.id)
        .where(OntologyMember.user_id == user_id, OntologyWorkspace.deleted_at.is_(None))
        .order_by(OntologyWorkspace.id)
    )
    if page is not None:
        total = int(await session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0)
        params = PageParams(page=page, size=size).clamp(total)
        query = query.offset(params.offset).limit(params.size)
    rows = list(await session.execute(query))
    if page is None:
        total = len(rows)
        params = PageParams(page=1, size=size)
    raw = request.headers.get("x-ontology-id")
    selected = (
        int(raw)
        if raw and raw.isascii() and raw.isdecimal() and len(raw) <= 19 and 0 < int(raw) < 2**63
        else None
    )
    has_selected = await session.scalar(
        select(OntologyMember.id).join(OntologyWorkspace, OntologyWorkspace.id == OntologyMember.ontology_id).where(
            OntologyMember.user_id == user_id,
            OntologyMember.ontology_id == selected,
            OntologyWorkspace.deleted_at.is_(None),
        )
    )
    return {
        "items": [workspace_item(workspace, role) for workspace, role in rows],
        "total": total,
        "page": params.page,
        "size": params.size if page is not None else total,
        "currentOntologyId": selected if has_selected is not None else None,
        "canCreate": user.api_scopes is None and not user.is_service_account,
    }


@router.get("/workspaces")
async def list_workspaces(
    session: SessionDep,
    user: CurrentUserDep,
    request: Request,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=200)] = 10,
) -> dict:
    return await workspace_directory(session, user, request, page, size)


@router.get("/workspaces/catalog")
async def workspace_catalog(session: SessionDep, user: CurrentUserDep, request: Request) -> dict:
    return await workspace_directory(session, user, request)


@router.get("/workspaces/deleted")
async def deleted_workspaces(session: SessionDep, user: CurrentUserDep) -> dict:
    if user.ontology_ids is not None or user.is_service_account:
        raise Forbidden("只有工作空间所有者可以查看可恢复空间")
    rows = await session.execute(select(OntologyWorkspace).join(
        OntologyMember, OntologyMember.ontology_id == OntologyWorkspace.id
    ).where(OntologyMember.user_id == await db_user_id(session, user.id), OntologyMember.role == "owner",
            OntologyWorkspace.deleted_at.is_not(None), OntologyWorkspace.permanently_deleted_at.is_(None)).order_by(OntologyWorkspace.id))
    return {"items": [{**workspace_item(row[0], "owner"), "deletedAt": row[0].deleted_at} for row in rows]}


@router.post("/workspaces", status_code=201)
async def create_workspace(body: WorkspaceIn, session: SessionDep, user: CurrentUserDep) -> dict:
    if user.api_scopes is not None or user.is_service_account:
        raise Forbidden("请登录账号后创建本体")
    if not body.name.strip():
        raise DuplicateKey("工作空间名称不能为空")
    workspace = OntologyWorkspace(**body.model_dump(), created_by=user.id)
    session.add(workspace)
    try:
        await session.flush()
        session.add(
            OntologyMember(ontology_id=workspace.id, user_id=await db_user_id(session, user.id), role="owner")
        )
        await session.flush()
        from app.modules.event.workspace_defaults import initialize_workspace_events

        await initialize_workspace_events(session, workspace.id, user.id)
    except IntegrityError as exc:
        raise DuplicateKey("工作空间编号已存在") from exc
    return workspace_item(workspace, "owner")


@router.get("/workspaces/current", dependencies=[Depends(require_api_scope("meta:read"))])
async def current_workspace(session: SessionDep, user: CurrentUserDep) -> dict:
    from app.modules.static.permissions import direct_publish_enabled

    workspace = await session.get(OntologyWorkspace, user.ontology_id)
    platform = user.platform_func if user.api_scopes is None and user.platform_func is not None else user.func
    return {**workspace_item(workspace, user.ontology_role), "directPublishEnabled": direct_publish_enabled(user),
            "functionPermissions": user.func, "platformPermissions": platform}


class MemberIn(ApiModel):
    user_id: str = Field(min_length=1, max_length=64)
    role: Literal["owner", "editor", "viewer"]


async def require_owner(session, ontology_id: int, user, *, include_deleted: bool = False) -> None:
    if user.api_scopes is not None or user.is_service_account:
        raise Forbidden("请由本体所有者登录后管理")
    workspace = await session.get(OntologyWorkspace, ontology_id)
    if workspace is None or (workspace.deleted_at is not None and not include_deleted):
        raise NotFound("本体工作空间不存在")
    role = await session.scalar(
        select(OntologyMember.role).where(
            OntologyMember.ontology_id == ontology_id,
            OntologyMember.user_id == await db_user_id(session, user.id),
        )
    )
    if role != "owner":
        raise Forbidden("只有本体工作空间所有者可以管理成员和对象权限绑定")


class WorkspaceUpdateIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(max_length=1000)
    domain: str = Field(max_length=64)
    lock_version: int = Field(ge=1, strict=True)

    @model_validator(mode="after")
    def valid_name(self):
        from app.modules.static.schemas import ItemIn

        ItemIn.jsonb_text(self.model_dump())
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("工作空间名称不能为空")
        return self


@router.put("/workspaces/{ontology_id}")
async def update_workspace(
    ontology_id: int, body: WorkspaceUpdateIn, session: SessionDep, user: CurrentUserDep, request: Request
):
    from app.modules.admin.repo import insert_audit

    if user.ontology_ids is not None or user.is_service_account:
        raise Forbidden("工作空间资料由所有者登录后维护")
    workspace = await session.scalar(select(OntologyWorkspace).where(
        OntologyWorkspace.id == ontology_id, OntologyWorkspace.deleted_at.is_(None)
    ).with_for_update().execution_options(populate_existing=True))
    if workspace is None:
        raise NotFound("本体工作空间不存在")
    await require_owner(session, ontology_id, user)
    if workspace.lock_version != body.lock_version:
        raise Conflict("工作空间已在别处修改，请刷新后重新编辑", code="VERSION_CONFLICT")
    workspace.name, workspace.description, workspace.domain = body.name, body.description, body.domain
    await session.flush()
    await insert_audit(session, actor=f"{user.name}（{user.id}）", action="编辑本体资料",
                       target=f"{workspace.code} ({workspace.id})",
                       ip=request.client.host if request.client else "", created_by=user.id)
    return workspace_item(workspace, "owner")


async def _acquire_lifecycle_lock(session, ontology_id: int, *, attempts: int = 10, interval_s: float = 0.15) -> bool:
    key = f"ontology-lifecycle:{ontology_id}"
    for attempt in range(attempts):
        if await session.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}):
            return True
        if attempt + 1 < attempts:
            await asyncio.sleep(interval_s)
    return False


class WorkspacePurgeIn(ApiModel):
    confirm_code: str = Field(min_length=1, max_length=64)


async def change_workspace_deleted(session, user, ontology_id: int, request: Request, *, restore: bool) -> dict:
    from app.common.ontology import set_ontology_scope
    from app.common.sql_guard import _invalidate_bound
    from app.core import clock
    from app.modules.admin.repo import insert_audit

    if user.ontology_ids is not None or user.is_service_account:
        raise Forbidden("只有真实工作空间所有者可以删除或恢复")
    if not await _acquire_lifecycle_lock(session, ontology_id):
        raise Conflict("工作空间有正在执行的任务，请稍后重试", code="WORKSPACE_BUSY")
    workspace = await session.scalar(select(OntologyWorkspace).where(OntologyWorkspace.id == ontology_id).with_for_update())
    if workspace is None:
        raise NotFound("本体工作空间不存在")
    await require_owner(session, ontology_id, user, include_deleted=True)
    if not restore and workspace.is_default:
        raise Forbidden("默认工作空间不可删除", code="DEFAULT_WORKSPACE_PROTECTED")
    if restore and workspace.permanently_deleted_at is not None:
        raise Conflict("工作空间已永久删除，无法恢复", code="WORKSPACE_PERMANENTLY_DELETED")
    if restore == (workspace.deleted_at is None):
        raise Conflict("工作空间状态已变化，请刷新后重试")
    if restore:
        workspace.deleted_at = None
        await session.flush()
        await set_ontology_scope(session, ontology_id)
        await insert_audit(session, actor=f"{user.name}（{user.id}）", action="恢复工作空间",
                           target=f"{workspace.code} ({workspace.id})", ip=request.client.host if request.client else "", created_by=user.id)
        await session.flush()
        return {"id": workspace.id, "code": workspace.code, "name": workspace.name, "deleted": False, "workersPaused": workspace.workers_paused}

    # 安全软删除：保留审计日志与可恢复占位，暂停后台任务并拦截外部运行中 CDC。
    ws_id, ws_code, ws_name = workspace.id, workspace.code, workspace.name
    await set_ontology_scope(session, ontology_id, load_data_bindings=False)
    if await session.scalar(text("SELECT to_regclass('public.external_cdc_subscription') IS NOT NULL")):
        active_cdc = await session.scalar(
            text("SELECT 1 FROM public.external_cdc_subscription WHERE ontology_id = :id AND enabled IS TRUE LIMIT 1"),
            {"id": ontology_id},
        )
        if active_cdc is not None:
            raise Conflict("该本体存在运行中的外部 CDC 订阅，请先停用并卸载源端 CDC 后再删除", code="WORKSPACE_CDC_ACTIVE")
    workspace.deleted_at = clock.now()
    workspace.workers_paused = True
    await session.flush()
    await insert_audit(
        session,
        actor=f"{user.name}（{user.id}）",
        action="软删除工作空间",
        target=f"{ws_code} ({ws_id})",
        ip=request.client.host if request.client else "",
        created_by=user.id,
    )
    _invalidate_bound(session, ontology_id)
    await session.flush()
    return {"id": ws_id, "code": ws_code, "name": ws_name, "deleted": True, "workersPaused": True}


async def purge_deleted_workspace(session, user, ontology_id: int, body: WorkspacePurgeIn, request: Request) -> dict:
    from app.common.auth import check_func
    from app.common.ontology import set_ontology_scope
    from app.common.sql_guard import _invalidate_bound
    from app.modules.admin.repo import insert_audit

    if user.ontology_ids is not None or user.is_service_account:
        raise Forbidden("只有平台管理员且为真实工作空间所有者可执行物理清理")
    check_func(user, "roles", "manage")
    if not await _acquire_lifecycle_lock(session, ontology_id):
        raise Conflict("工作空间有正在执行的任务，请稍后重试", code="WORKSPACE_BUSY")
    workspace = await session.scalar(select(OntologyWorkspace).where(OntologyWorkspace.id == ontology_id).with_for_update())
    if workspace is None:
        raise NotFound("本体工作空间不存在")
    await require_owner(session, ontology_id, user, include_deleted=True)
    if workspace.is_default:
        raise Forbidden("默认工作空间不可永久清理", code="DEFAULT_WORKSPACE_PROTECTED")
    if workspace.deleted_at is None:
        raise Conflict("请先将工作空间移入回收站（软删除），再执行永久清理", code="WORKSPACE_NOT_SOFT_DELETED")
    if body.confirm_code.strip() != workspace.code:
        raise AppError("确认编码与工作空间编码不一致", code="PURGE_CONFIRM_MISMATCH", status_code=422)

    ws_id, ws_code, ws_name = workspace.id, workspace.code, workspace.name
    await insert_audit(
        session,
        actor=f"{user.name}（{user.id}）",
        action="永久清理工作空间",
        target=f"{ws_code} ({ws_id})",
        ip=request.client.host if request.client else "",
        created_by=user.id,
    )
    await set_ontology_scope(session, ontology_id, load_data_bindings=False)
    if not await session.scalar(text("SELECT to_regprocedure('public.rengu_purge_workspace(bigint)') IS NOT NULL")):
        raise AppError(
            "工作空间彻底清理存储过程未安装，请先应用数据库迁移",
            code="MIGRATION_REQUIRED",
            status_code=503,
        )
    await session.flush()
    session.expunge(workspace)
    summary = await session.scalar(text("SELECT public.rengu_purge_workspace(:id)"), {"id": ontology_id})
    _invalidate_bound(session, ontology_id)
    session.info.pop("ontology_id", None)
    return {"id": ws_id, "code": ws_code, "name": ws_name, "deleted": True, "workersPaused": True, "purged": summary}


@router.post("/workspaces/{ontology_id}:delete")
async def delete_workspace(ontology_id: int, session: SessionDep, user: CurrentUserDep, request: Request) -> dict:
    return await change_workspace_deleted(session, user, ontology_id, request, restore=False)


@router.post("/workspaces/{ontology_id}:restore")
async def restore_workspace(ontology_id: int, session: SessionDep, user: CurrentUserDep, request: Request) -> dict:
    return await change_workspace_deleted(session, user, ontology_id, request, restore=True)


@router.post("/workspaces/{ontology_id}:purge")
async def purge_workspace(
    ontology_id: int, body: WorkspacePurgeIn, session: SessionDep, user: CurrentUserDep, request: Request
) -> dict:
    return await purge_deleted_workspace(session, user, ontology_id, body, request)


@router.post("/workspaces/{ontology_id}:resume-workers")
async def resume_workspace_workers(ontology_id: int, session: SessionDep, user: CurrentUserDep, request: Request) -> dict:
    return await set_workspace_workers(session, user, ontology_id, request, paused=False)


@router.post("/workspaces/{ontology_id}:pause-workers")
async def pause_workspace_workers(ontology_id: int, session: SessionDep, user: CurrentUserDep, request: Request) -> dict:
    return await set_workspace_workers(session, user, ontology_id, request, paused=True)


async def set_workspace_workers(session, user, ontology_id, request, *, paused):
    from app.modules.admin.repo import insert_audit
    from app.common.ontology import set_ontology_scope

    if user.ontology_ids is not None or user.is_service_account:
        raise Forbidden("只有真实工作空间所有者可以管理后台任务")
    workspace = await session.scalar(select(OntologyWorkspace).where(OntologyWorkspace.id == ontology_id).with_for_update())
    if workspace is None or workspace.deleted_at is not None:
        raise NotFound("本体工作空间不存在")
    await require_owner(session, ontology_id, user)
    await set_ontology_scope(session, ontology_id, load_data_bindings=False)
    workspace.workers_paused = paused
    await insert_audit(session, actor=f"{user.name}（{user.id}）", action="暂停工作空间后台任务" if paused else "启用工作空间后台任务", target=f"{workspace.code} ({workspace.id})", ip=request.client.host if request.client else "", created_by=user.id)
    await session.flush()
    return {"id": workspace.id, "code": workspace.code, "name": workspace.name, "deleted": False, "workersPaused": paused}


@router.get("/workspaces/{ontology_id}/members")
async def members(
    ontology_id: int,
    session: SessionDep,
    user: CurrentUserDep,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=200)] = 10,
) -> dict:
    await require_owner(session, ontology_id, user)
    query = (
        select(SysUser.code, SysUser.name, OntologyMember.role)
        .join(OntologyMember, OntologyMember.user_id == SysUser.id)
        .where(OntologyMember.ontology_id == ontology_id)
        .order_by(SysUser.code)
    )
    total = int(await session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0)
    params = PageParams(page=page, size=size).clamp(total)
    rows = await session.execute(query.offset(params.offset).limit(params.size))
    return {
        "items": [{"userId": code, "name": name, "role": role} for code, name, role in rows],
        "total": total,
        "page": params.page,
        "size": params.size,
    }


@router.get("/workspaces/{ontology_id}/member-options")
async def member_options(
    ontology_id: int,
    session: SessionDep,
    user: CurrentUserDep,
    kw: Annotated[str, Query(max_length=128)] = "",
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=200)] = 10,
) -> dict:
    await require_owner(session, ontology_id, user)
    query = select(SysUser.code, SysUser.name).where(SysUser.status == UserStatus.active)
    if kw.strip():
        query = query.where(
            or_(func.strpos(SysUser.code, kw.strip()) > 0, func.strpos(SysUser.name, kw.strip()) > 0)
        )
    total = int(await session.scalar(select(func.count()).select_from(query.subquery())) or 0)
    params = PageParams(page=page, size=size).clamp(total)
    rows = await session.execute(query.order_by(SysUser.code).offset(params.offset).limit(params.size))
    return {
        "items": [{"id": code, "name": name} for code, name in rows],
        "total": total,
        "page": params.page,
        "size": params.size,
    }


@router.put("/workspaces/{ontology_id}/members")
async def save_member(ontology_id: int, body: MemberIn, session: SessionDep, user: CurrentUserDep) -> dict:
    await require_owner(session, ontology_id, user)
    target = await session.scalar(
        select(SysUser).where(SysUser.code == body.user_id, SysUser.status == UserStatus.active)
    )
    if target is None:
        raise NotFound("成员用户不存在或已停用")
    # An owner may add another owner but cannot remove the last owner through self-demotion.
    if body.user_id == user.id and body.role != "owner":
        raise Forbidden("所有者不能在此操作中降低自己的权限")
    member = await session.scalar(
        select(OntologyMember).where(
            OntologyMember.ontology_id == ontology_id, OntologyMember.user_id == target.id
        )
    )
    if member is None:
        session.add(OntologyMember(ontology_id=ontology_id, user_id=target.id, role=body.role))
    else:
        member.role = body.role
    await session.flush()
    return {"userId": target.code, "name": target.name, "role": body.role}


class RoleBindingsIn(ApiModel):
    role_codes: list[str] = Field(max_length=200)


class RoleBindingsPatchIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    add: list[str] = Field(default_factory=list, max_length=200)
    remove: list[str] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def disjoint_roles(self):
        if set(self.add) & set(self.remove):
            raise ValueError("同一角色不能同时添加和移除")
        return self


@router.get("/workspaces/{ontology_id}/role-bindings")
async def object_role_bindings(ontology_id: int, session: SessionDep, user: CurrentUserDep) -> dict:
    await require_owner(session, ontology_id, user)
    roles = list(await session.scalars(select(SysRole).order_by(SysRole.code)))
    bound = set(
        await session.scalars(
            select(OntologyRoleBinding.role_id).where(OntologyRoleBinding.ontology_id == ontology_id)
        )
    )
    return {
        "roleCodes": [role.code for role in roles if role.id in bound],
        "items": [{"code": role.code, "name": role.name, "description": role.description} for role in roles],
    }


@router.put("/workspaces/{ontology_id}/role-bindings")
async def bind_object_roles(
    ontology_id: int, body: RoleBindingsIn, session: SessionDep, user: CurrentUserDep
) -> dict:
    await require_owner(session, ontology_id, user)
    await session.scalar(select(OntologyWorkspace.id).where(OntologyWorkspace.id == ontology_id).with_for_update())
    roles = list(await session.scalars(select(SysRole).where(SysRole.code.in_(set(body.role_codes)))))
    if len(roles) != len(set(body.role_codes)):
        raise NotFound("角色不存在")
    await session.execute(delete(OntologyRoleBinding).where(OntologyRoleBinding.ontology_id == ontology_id))
    session.add_all([OntologyRoleBinding(ontology_id=ontology_id, role_id=role.id) for role in roles])
    await session.flush()
    return {"roleCodes": sorted(role.code for role in roles)}


@router.patch("/workspaces/{ontology_id}/role-bindings")
async def patch_object_roles(
    ontology_id: int, body: RoleBindingsPatchIn, session: SessionDep, user: CurrentUserDep
) -> dict:
    await require_owner(session, ontology_id, user)
    # Serialize with replacement PUT; concurrent additions must not erase an unrelated binding.
    await session.scalar(select(OntologyWorkspace.id).where(OntologyWorkspace.id == ontology_id).with_for_update())
    requested = set(body.add) | set(body.remove)
    roles = list(await session.scalars(select(SysRole).where(SysRole.code.in_(requested))))
    if len(roles) != len(requested):
        raise NotFound("角色不存在")
    remove_ids = {role.id for role in roles if role.code in body.remove}
    if remove_ids:
        await session.execute(delete(OntologyRoleBinding).where(
            OntologyRoleBinding.ontology_id == ontology_id, OntologyRoleBinding.role_id.in_(remove_ids)
        ))
    bound = set(await session.scalars(select(OntologyRoleBinding.role_id).where(
        OntologyRoleBinding.ontology_id == ontology_id
    )))
    session.add_all([
        OntologyRoleBinding(ontology_id=ontology_id, role_id=role.id)
        for role in roles if role.code in body.add and role.id not in bound
    ])
    await session.flush()
    codes = await session.scalars(select(SysRole.code).join(
        OntologyRoleBinding, OntologyRoleBinding.role_id == SysRole.id
    ).where(OntologyRoleBinding.ontology_id == ontology_id).order_by(SysRole.code))
    return {"roleCodes": list(codes)}

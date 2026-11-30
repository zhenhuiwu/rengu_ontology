"""MCP 本体构建与工作空间创建工具套件。

面向外部系统及外部 AI Agent（通过 Bearer API Key + `ontology:build` 范围，或具备管理权限的本人会话）：
- 专属工作空间创建与目录发现：`ontology_workspaces_list` / `ontology_workspace_create`
- 直接结构化建模（外部 AI 自主设计）：`ontology_build_schema` / `ontology_build_search` / `ontology_build_read` /
  `ontology_build_inspect` / `ontology_build_plan_create` / `ontology_build_plan_get` / `ontology_build_plan_apply` /
  `ontology_build_plan_revise` / `ontology_build_plan_verify` / `ontology_build_definition_save`
- 委托平台内置 AI 建模：`ontology_build_ai_generate`
- 整版正式发布检查与发布：`ontology_release_precheck` / `ontology_release_publish`
- 标准 MCP Prompts：`create_system_ontology`

所有写操作沿用平台既有写入服务与 RLS 隔离（跨工作空间通过独立 `PolicySession` + `set_ontology_scope` 执行），
不绕过 `ApiKey.ontology_ids`、成员角色或功能权限交集。
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.common.auth import (
    can_author_ontology,
    check_func,
    ontology_permissions,
)
from app.core.errors import AppError, DuplicateKey, Forbidden, NotFound

_STR = {"type": "string"}
_OID_PROP = {
    "type": "integer",
    "minimum": 1,
    "description": "可选：目标本体工作空间 ID（如刚通过 ontology_workspace_create 创建的新工作空间）；省略时使用请求头 X-Ontology-Id 对应工作空间",
}


class ParamError(Exception):
    """JSON-RPC -32602 参数错误。"""


def parse_ontology_id_arg(args: dict[str, Any]) -> int | None:
    if "ontologyId" not in args or args["ontologyId"] is None:
        return None
    val = args["ontologyId"]
    if type(val) is not int or not 0 < val < 2**63:
        raise ParamError("ontologyId 须为正整数")
    return val


@asynccontextmanager
async def open_workspace_session(base_session: Any):
    """为跨工作空间 MCP 工具调用打开独立作用域会话。

    生产环境使用 `get_sessionmaker()()` 独立连接与事务；测试夹具若外层绑定了未提交的
    `AsyncConnection`（SAVEPOINT 事务），则在同一连接上创建独立 `PolicySession` 并在退出时恢复
    `rengu.ontology_id`，避免破坏外层会话作用域且保留测试事务回滚隔离。
    """
    from app.db.session import get_sessionmaker
    from app.modules.governance.query_guard import PolicySession, request_session
    from app.modules.qa.readonly import shared_local_reads

    bind = getattr(base_session, "bind", None)
    if isinstance(bind, AsyncConnection):
        prev_oid = base_session.info.get("ontology_id")
        ws_session = PolicySession(bind=bind, join_transaction_mode="create_savepoint", expire_on_commit=False)
        context = {"session": ws_session, "active": True}
        token = request_session.set(context)
        try:
            async with shared_local_reads(ws_session):
                yield ws_session
            await ws_session.commit()
        except Exception:
            await ws_session.rollback()
            raise
        finally:
            context["active"] = False
            request_session.reset(token)
            await ws_session.close()
            if prev_oid is not None:
                await base_session.execute(
                    text("SELECT set_config('rengu.ontology_id', :oid, true)"),
                    {"oid": str(prev_oid)},
                )
        return

    async with get_sessionmaker()() as ws_session:
        context = {"session": ws_session, "active": True}
        token = request_session.set(context)
        try:
            async with shared_local_reads(ws_session):
                yield ws_session
            await ws_session.commit()
        except Exception:
            await ws_session.rollback()
            raise
        finally:
            context["active"] = False
            request_session.reset(token)


async def run_in_workspace(
    c: Any,
    target_oid: int | None,
    fn: Callable[[Any, Any], Awaitable[Any]],
    *,
    require_write: bool = True,
) -> Any:
    """在指定工作空间（或当前请求工作空间）内按真实身份与 RLS 约束执行工具逻辑。"""
    if target_oid is None or target_oid == c.user.ontology_id:
        if require_write and not can_author_ontology(c.user):
            raise Forbidden("当前本体工作空间缺少构建编辑权限")
        return await fn(c.session, c.user)

    from app.common.ontology import set_ontology_scope
    from app.modules.admin.api_keys import (
        key_permissions,
        key_row_filters,
        key_workspace_role,
        security_now,
    )
    from app.modules.admin.models import ApiKey, SysUser
    from app.modules.admin.permissions import object_row_access
    from app.modules.governance.query_guard import bind_request_context
    from app.modules.ontology.models import OntologyMember, OntologyWorkspace

    async with open_workspace_session(c.session) as ws_session:
        workspace = await ws_session.get(OntologyWorkspace, target_oid)
        if workspace is None or workspace.deleted_at is not None:
            raise NotFound("目标本体工作空间不存在")

        key_ctx = getattr(c.request.state, "api_key", None)
        if key_ctx is not None or c.user.ontology_ids is not None:
            if key_ctx is not None:
                key_row = await ws_session.get(ApiKey, key_ctx.key_id)
                at = security_now()
                if (
                    key_row is None
                    or key_row.revoked_at is not None
                    or (key_row.expires_at is not None and key_row.expires_at <= at)
                ):
                    raise Forbidden("API 密钥已失效")
                allowed_oids = tuple(v for v in (key_row.ontology_ids or ()) if type(v) is int and v > 0)
            else:
                allowed_oids = tuple(c.user.ontology_ids or ())
            if target_oid not in allowed_oids:
                raise Forbidden("API 密钥没有目标本体工作空间的权限", details={"ontologyId": target_oid})
            role = await key_workspace_role(ws_session, c.request, c.user, target_oid)
            if role not in ("owner", "editor", "viewer", "service"):
                raise Forbidden("没有目标本体工作空间的访问权限", details={"ontologyId": target_oid})
            if require_write and (role not in ("owner", "editor") or c.user.is_service_account):
                raise Forbidden("目标本体工作空间为只读权限，无法执行构建操作", details={"ontologyId": target_oid})
            await set_ontology_scope(ws_session, target_oid)
            if "api_caller" in c.session.info:
                ws_session.info["api_caller"] = c.session.info["api_caller"]
            ws_user = replace(
                c.user,
                ontology_id=target_oid,
                ontology_role=role,
                ontology_ids=allowed_oids,
                func=key_permissions(c.request, c.user, role),
                row_filters=await key_row_filters(ws_session, c.request, c.user),
            )
        else:
            membership = (
                await ws_session.execute(
                    select(OntologyMember, SysUser.code)
                    .join(SysUser, SysUser.id == OntologyMember.user_id)
                    .where(OntologyMember.ontology_id == target_oid, SysUser.code == c.user.id)
                )
            ).one_or_none()
            member, user_code = membership if membership is not None else (None, None)
            if member is None or member.role not in ("owner", "editor", "viewer"):
                raise Forbidden("没有目标本体工作空间的访问权限", details={"ontologyId": target_oid})
            if require_write and member.role not in ("owner", "editor"):
                raise Forbidden("目标本体工作空间为只读权限，无法执行构建操作", details={"ontologyId": target_oid})
            await set_ontology_scope(ws_session, target_oid)
            ws_user = replace(
                c.user,
                ontology_id=target_oid,
                ontology_role=member.role,
                row_filters=await object_row_access(
                    ws_session, member.user_id, member=member, user_code=user_code
                ),
            )
            effective = ontology_permissions(ws_user)
            ws_user = replace(ws_user, func=effective, is_ontology_admin=effective.get("releases") == "manage")

        bind_request_context(ws_session, ws_user, c.request)
        if require_write and not can_author_ontology(ws_user):
            raise Forbidden("目标本体工作空间缺少构建编辑权限", details={"ontologyId": target_oid})
        return await fn(ws_session, ws_user)


# ---------------------------------------------------------------- 工作空间工具


async def _ontology_workspaces_list(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.admin.models import ApiKey, SysUser
    from app.modules.ontology.models import OntologyMember, OntologyRoleBinding, OntologyWorkspace
    from app.modules.ontology.router import workspace_item

    if args:
        raise ParamError("ontology_workspaces_list 不接受额外参数")

    key_ctx = getattr(c.request.state, "api_key", None)
    allowed_oids: set[int] | None = None
    if key_ctx is not None:
        key_row = await c.session.get(ApiKey, key_ctx.key_id)
        allowed_oids = {v for v in (key_row.ontology_ids if key_row else ()) if type(v) is int and v > 0}
    elif c.user.ontology_ids is not None:
        allowed_oids = set(c.user.ontology_ids)

    items: list[dict[str, Any]] = []
    if c.user.is_service_account and key_ctx is not None and key_ctx.role_id is not None:
        rows = list(
            await c.session.scalars(
                select(OntologyWorkspace)
                .join(OntologyRoleBinding, OntologyRoleBinding.ontology_id == OntologyWorkspace.id)
                .where(
                    OntologyRoleBinding.role_id == key_ctx.role_id,
                    OntologyWorkspace.deleted_at.is_(None),
                )
                .order_by(OntologyWorkspace.id)
            )
        )
        for ws in rows:
            if allowed_oids is not None and ws.id not in allowed_oids:
                continue
            items.append(workspace_item(ws, "service"))
    else:
        uid = await c.session.scalar(select(SysUser.id).where(SysUser.code == c.user.id))
        if uid is not None:
            rows = list(
                await c.session.execute(
                    select(OntologyWorkspace, OntologyMember.role)
                    .join(OntologyMember, OntologyMember.ontology_id == OntologyWorkspace.id)
                    .where(
                        OntologyMember.user_id == uid,
                        OntologyWorkspace.deleted_at.is_(None),
                    )
                    .order_by(OntologyWorkspace.id)
                )
            )
            for ws, role in rows:
                if allowed_oids is not None and ws.id not in allowed_oids:
                    continue
                items.append(workspace_item(ws, role))

    can_create = (
        not c.user.is_service_account
        and (
            c.user.api_scopes is None
            or ("ontology:build" in c.user.api_scopes and c.user.ontology_role in ("owner", "editor"))
        )
    )
    return {
        "currentOntologyId": c.user.ontology_id,
        "canCreate": can_create,
        "items": items,
    }


async def _ontology_workspace_create(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.admin.api_keys import client_host, security_now
    from app.modules.admin.models import ApiKey
    from app.modules.admin.repo import insert_audit
    from app.modules.event.workspace_defaults import initialize_workspace_events
    from app.modules.ontology.models import OntologyMember, OntologyWorkspace
    from app.modules.ontology.router import WorkspaceIn, db_user_id, workspace_item

    if set(args) - {"code", "name", "description", "domain"}:
        raise ParamError("ontology_workspace_create 仅接受 code / name / description / domain")
    if not can_author_ontology(c.user):
        raise Forbidden("创建本体工作空间需要真实用户身份及 ontology:build 权限")
    try:
        body = WorkspaceIn.model_validate(
            {
                "code": args.get("code"),
                "name": args.get("name"),
                "description": args.get("description") or "",
                "domain": args.get("domain") or "",
            }
        )
    except ValidationError as exc:
        raise ParamError(f"工作空间参数无效：{exc.errors()[0].get('msg', '请检查 code 与 name')}") from None
    name = body.name.strip()
    if not name:
        raise ParamError("工作空间名称不能为空")

    uid = await db_user_id(c.session, c.user.id)
    if uid is None:
        raise Forbidden("当前用户身份无效，无法创建工作空间")

    workspace = OntologyWorkspace(
        code=body.code,
        name=name,
        description=body.description,
        domain=body.domain,
        created_by=c.user.id,
    )
    c.session.add(workspace)
    try:
        await c.session.flush()
        c.session.add(OntologyMember(ontology_id=workspace.id, user_id=uid, role="owner"))
        await c.session.flush()
        await initialize_workspace_events(c.session, workspace.id, c.user.id)
    except IntegrityError as exc:
        raise DuplicateKey("工作空间编号已存在，请更换 code") from exc

    key_bound = False
    key_ctx = getattr(c.request.state, "api_key", None)
    if key_ctx is not None:
        key_row = await c.session.scalar(
            select(ApiKey).where(ApiKey.id == key_ctx.key_id).with_for_update()
        )
        if key_row is not None and key_row.revoked_at is None:
            existing = [v for v in (key_row.ontology_ids or []) if type(v) is int and v > 0]
            if workspace.id not in existing:
                # 赋新列表，确保 SQLAlchemy 检测 JSONB 列变更并落库。
                key_row.ontology_ids = [*existing, workspace.id]
                key_row.updated_at = security_now()
                await c.session.flush()
            key_bound = True

    await insert_audit(
        c.session,
        actor=f"{c.user.name}（{c.user.id}）",
        action="MCP 新建本体工作空间",
        target=f"{workspace.code} ({workspace.id}) · {workspace.name}",
        ip=client_host(c.request),
        created_by=c.user.id,
    )
    return {
        **workspace_item(workspace, "owner"),
        "keyBound": key_bound,
        "nextHint": f"新本体工作空间已创建（ontologyId={workspace.id}）。后续所有构建工具可传入 ontologyId={workspace.id}，或将外部客户端请求头 X-Ontology-Id 设为 {workspace.id}。",
    }


# ---------------------------------------------------------------- 建模规范、检索与诊断


async def _ontology_build_schema(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology import build_plans as plans

    if set(args) - {"ontologyId", "target"}:
        raise ParamError("ontology_build_schema 仅接受可选 ontologyId / target")
    target_oid = parse_ontology_id_arg(args)
    target = args.get("target")
    if target is not None and (not isinstance(target, str) or target not in plans.FIELDS):
        raise ParamError(f"target 须为 {', '.join(sorted(plans.FIELDS))} 之一")

    async def _run(_session: Any, ws_user: Any) -> dict[str, Any]:
        allowed = {t: fields for t, fields in plans.FIELDS.items() if plans.can_author(ws_user, t)}
        if target is not None:
            if target not in allowed:
                raise Forbidden(f"当前身份无权维护 {target} 定义")
            allowed = {target: allowed[target]}
        all_contracts = getattr(plans.plan_targets, "SCHEMAS", {})
        contracts = {k: v for k, v in all_contracts.items() if k in allowed}
        return {
            "ontologyId": ws_user.ontology_id,
            "targets": allowed,
            "contracts": contracts,
            "recommendedOrder": [
                "object",
                "shared_property",
                "interface",
                "read_binding",
                "source_mapping",
                "relation",
                "dimension",
                "dictionary",
                "knowledge",
                "function",
                "metric",
                "lifecycle",
                "action",
                "event",
                "condition",
                "rule",
                "automation",
                "collection",
            ],
            "dependencySyntax": "在后续步骤 patch 中使用 ${前序步骤key} 引用前序步骤保存后的真实 targetId，并在 dependsOn 列出该步骤 key。",
            "managedStorageHint": "外部系统正向建模且暂无外部物理表时，在 object 步骤后追加 target='read_binding' 且 patch={objectType:'${对象步骤key}', managed:true}，平台自动创建隔离托管表并完成读写绑定；再为关键对象规划「新建/修改」动作即可直接读写数据。",
            "rules": plans.build_system(),
        }

    return await run_in_workspace(c, target_oid, _run, require_write=False)


async def _ontology_build_search(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology.build_conversation import SearchIn, search_authoring

    if set(args) - {"ontologyId", "query", "target", "offset", "objectType"}:
        raise ParamError("ontology_build_search 包含未支持的字段")
    target_oid = parse_ontology_id_arg(args)
    payload = {k: v for k, v in args.items() if k != "ontologyId"}
    try:
        parsed = SearchIn.model_validate(payload)
    except ValidationError as exc:
        raise ParamError(f"搜索参数无效：{exc.errors()[0].get('msg', '请检查输入')}") from None

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        result = await search_authoring(ws_session, ws_user, parsed)
        return {"ontologyId": ws_user.ontology_id, **result}

    return await run_in_workspace(c, target_oid, _run, require_write=False)


async def _ontology_build_read(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology import build_plans as plans

    if set(args) - {"ontologyId", "target", "targetId"}:
        raise ParamError("ontology_build_read 仅接受 target / targetId / 可选 ontologyId")
    target_oid = parse_ontology_id_arg(args)
    target = args.get("target")
    target_id = str(args.get("targetId") or "").strip()
    if not isinstance(target, str) or target not in plans.FIELDS:
        raise ParamError("target 必填且须为支持的构建目标类型")
    if not target_id or len(target_id) > 64:
        raise ParamError("targetId 必填（1–64 字符）")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        plans.check_target(ws_user, target)
        out = await plans.original_definition(ws_session, ws_user, target, target_id)
        return {"ontologyId": ws_user.ontology_id, "target": target, **out}

    return await run_in_workspace(c, target_oid, _run, require_write=False)


async def _ontology_build_inspect(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.qa.ontology_readiness import inspect as inspect_readiness

    if set(args) - {"ontologyId", "objectType", "fields"}:
        raise ParamError("ontology_build_inspect 仅接受 objectType / 可选 fields / 可选 ontologyId")
    target_oid = parse_ontology_id_arg(args)
    object_type = str(args.get("objectType") or "").strip()
    if not object_type or len(object_type) > 64:
        raise ParamError("objectType 必填")
    payload: dict[str, Any] = {"objectType": object_type}
    if "fields" in args and args["fields"] is not None:
        if not isinstance(args["fields"], list) or not all(isinstance(f, str) for f in args["fields"]):
            raise ParamError("fields 须为字符串数组")
        payload["fields"] = args["fields"]

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        out = await inspect_readiness(ws_session, ws_user, payload, authoring=True)
        return {"ontologyId": ws_user.ontology_id, **out}

    return await run_in_workspace(c, target_oid, _run, require_write=False)


async def _ontology_build_source_search(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology.build_sources import source_search

    if set(args) - {"ontologyId", "query", "cursor", "limit"}:
        raise ParamError("ontology_build_source_search 仅接受可选 ontologyId / query / cursor / limit")
    target_oid = parse_ontology_id_arg(args)
    query = args.get("query", "")
    if not isinstance(query, str) or len(query) > 200:
        raise ParamError("query 须为 200 字以内字符串")
    cursor = args.get("cursor")
    if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 64):
        raise ParamError("cursor 须为字符串或省略")
    limit = args.get("limit", 10)
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ParamError("limit 须为 1–20 的整数")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        out = await source_search(ws_session, ws_user, query=query, cursor=cursor, limit=limit)
        return {"ontologyId": ws_user.ontology_id, **out}

    return await run_in_workspace(c, target_oid, _run, require_write=False)


async def _ontology_build_source_read(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology.build_sources import source_definition

    if set(args) - {"ontologyId", "datasourceId", "schema", "table", "offset", "limit"}:
        raise ParamError("ontology_build_source_read 包含未支持的字段")
    target_oid = parse_ontology_id_arg(args)
    datasource_id = str(args.get("datasourceId") or "").strip()
    schema = str(args.get("schema") or "").strip()
    table = str(args.get("table") or "").strip()
    if not datasource_id or len(datasource_id) > 64:
        raise ParamError("datasourceId 必填")
    if not schema or len(schema) > 128:
        raise ParamError("schema 必填")
    if not table or len(table) > 128:
        raise ParamError("table 必填")
    offset = args.get("offset", 0)
    if type(offset) is not int or offset < 0:
        raise ParamError("offset 须为非负整数")
    limit = args.get("limit", 50)
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ParamError("limit 须为 1–50 的整数")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        out = await source_definition(ws_session, ws_user, datasource_id, schema, table, offset=offset, limit=limit)
        return {"ontologyId": ws_user.ontology_id, **out}

    return await run_in_workspace(c, target_oid, _run, require_write=False)


# ---------------------------------------------------------------- 多步构建计划与单步定义保存


async def _apply_plan_steps(
    ws_session: Any,
    ws_user: Any,
    request: Any,
    plan_id: str,
    *,
    lock_version: int | None,
    apply_all: bool,
    max_steps: int,
) -> dict[str, Any]:
    from app.modules.auto_ontology import build_plans as plans

    row = await plans.get_plan(ws_session, ws_user, plan_id)
    if row.state == "completed":
        return {**plans.public(row), "ontologyId": ws_user.ontology_id, "appliedCount": 0, "stoppedReason": "completed"}

    current_ver = lock_version if lock_version is not None else row.lock_version
    limit = max_steps if apply_all else 1
    applied_count = 0
    stopped_reason = "step_limit_reached"
    out = plans.public(row)

    for _ in range(limit):
        out = await plans.apply_plan(plan_id, plans.VersionIn(lockVersion=current_ver), ws_session, ws_user, request)
        current_ver = out["lockVersion"]
        if out["state"] == "failed":
            stopped_reason = "step_failed"
            break
        applied_count += 1
        if out["state"] == "completed":
            stopped_reason = "completed"
            break

    return {
        **out,
        "ontologyId": ws_user.ontology_id,
        "appliedCount": applied_count,
        "stoppedReason": stopped_reason,
    }


async def _ontology_build_plan_create(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology import build_plans as plans
    from app.modules.auto_ontology.build_conversation import _normalize_plan_candidate

    if set(args) - {"ontologyId", "title", "steps", "questions"}:
        raise ParamError("ontology_build_plan_create 仅接受 title / steps / 可选 questions / 可选 ontologyId")
    target_oid = parse_ontology_id_arg(args)
    title = str(args.get("title") or "").strip()
    steps = args.get("steps")
    if not title or len(title) > 120:
        raise ParamError("title 必填（1–120 字）")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ParamError("steps 必填，需包含 1–20 个步骤")

    raw_plan: dict[str, Any] = {"title": title, "steps": steps}
    if args.get("questions") is not None:
        raw_plan["questions"] = args["questions"]
    normalized = _normalize_plan_candidate(raw_plan, title, has_previous_plan=False)
    try:
        parsed = plans.PlanIn.model_validate(normalized)
    except (ValidationError, ValueError, TypeError) as exc:
        raise plans.generation_error(exc, "校验") from None

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        out = await plans.persist_plan(parsed, ws_session, ws_user)
        return {"ontologyId": ws_user.ontology_id, **out}

    return await run_in_workspace(c, target_oid, _run, require_write=True)


async def _ontology_build_plan_get(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology import build_jobs, build_plans as plans

    if set(args) - {"ontologyId", "planId"}:
        raise ParamError("ontology_build_plan_get 仅接受 planId / 可选 ontologyId")
    target_oid = parse_ontology_id_arg(args)
    plan_id = str(args.get("planId") or "").strip()
    if not plan_id or len(plan_id) > 64:
        raise ParamError("planId 必填")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        row = await plans.get_plan(ws_session, ws_user, plan_id)
        out = await build_jobs.plan_out(ws_session, ws_user, row)
        return {"ontologyId": ws_user.ontology_id, **out}

    return await run_in_workspace(c, target_oid, _run, require_write=False)


async def _ontology_build_plan_apply(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    if set(args) - {"ontologyId", "planId", "lockVersion", "applyAll", "maxSteps"}:
        raise ParamError("ontology_build_plan_apply 包含未支持的字段")
    target_oid = parse_ontology_id_arg(args)
    plan_id = str(args.get("planId") or "").strip()
    if not plan_id or len(plan_id) > 64:
        raise ParamError("planId 必填")
    lock_version = args.get("lockVersion")
    if lock_version is not None and (type(lock_version) is not int or lock_version < 1):
        raise ParamError("lockVersion 须为正整数")
    apply_all = args.get("applyAll", True)
    if type(apply_all) is not bool:
        raise ParamError("applyAll 须为布尔值")
    max_steps = args.get("maxSteps", 20)
    if type(max_steps) is not int or not 1 <= max_steps <= 20:
        raise ParamError("maxSteps 须为 1–20 的整数")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        return await _apply_plan_steps(
            ws_session,
            ws_user,
            c.request,
            plan_id,
            lock_version=lock_version,
            apply_all=apply_all,
            max_steps=max_steps,
        )

    return await run_in_workspace(c, target_oid, _run, require_write=True)


async def _ontology_build_plan_revise(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology import build_plans as plans

    if set(args) - {"ontologyId", "planId", "stepKey", "patch", "lockVersion"}:
        raise ParamError("ontology_build_plan_revise 包含未支持的字段")
    target_oid = parse_ontology_id_arg(args)
    plan_id = str(args.get("planId") or "").strip()
    step_key = str(args.get("stepKey") or "").strip()
    patch = args.get("patch")
    if not plan_id or len(plan_id) > 64:
        raise ParamError("planId 必填")
    if not step_key or len(step_key) > 40:
        raise ParamError("stepKey 必填")
    if not isinstance(patch, dict) or not 1 <= len(patch) <= 32:
        raise ParamError("patch 须为包含 1–32 个字段的对象")
    lock_version = args.get("lockVersion")
    if lock_version is not None and (type(lock_version) is not int or lock_version < 1):
        raise ParamError("lockVersion 须为正整数")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        ver = lock_version
        if ver is None:
            row = await plans.get_plan(ws_session, ws_user, plan_id)
            ver = row.lock_version
        try:
            body = plans.StepPatchIn(lockVersion=ver, patch=patch)
            out = await plans.revise_step(plan_id, step_key, body, ws_session, ws_user)
        except (ValidationError, ValueError, TypeError) as exc:
            raise plans.generation_error(exc, "修订") from None
        return {"ontologyId": ws_user.ontology_id, **out}

    return await run_in_workspace(c, target_oid, _run, require_write=True)


async def _ontology_build_plan_verify(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology import build_plans as plans

    if set(args) - {"ontologyId", "planId", "readData"}:
        raise ParamError("ontology_build_plan_verify 仅接受 planId / 可选 readData / 可选 ontologyId")
    target_oid = parse_ontology_id_arg(args)
    plan_id = str(args.get("planId") or "").strip()
    if not plan_id or len(plan_id) > 64:
        raise ParamError("planId 必填")
    read_data = args.get("readData", False)
    if type(read_data) is not bool:
        raise ParamError("readData 须为布尔值")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        row = await plans.get_plan(ws_session, ws_user, plan_id)
        out = await plans.verify_saved(ws_session, ws_user, row, read_data=read_data)
        return {"ontologyId": ws_user.ontology_id, "planId": plan_id, **out}

    return await run_in_workspace(c, target_oid, _run, require_write=False)


async def _ontology_build_plan_submit(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology import build_jobs, build_plans as plans

    if set(args) - {"ontologyId", "planId", "lockVersion", "idempotencyKey"}:
        raise ParamError("ontology_build_plan_submit 仅接受 planId / idempotencyKey / 可选 lockVersion / 可选 ontologyId")
    target_oid = parse_ontology_id_arg(args)
    plan_id = str(args.get("planId") or "").strip()
    if not plan_id or len(plan_id) > 64:
        raise ParamError("planId 必填")
    idem_key = args.get("idempotencyKey")
    if not isinstance(idem_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", idem_key):
        raise ParamError("idempotencyKey 必填，须为 1–80 位字母、数字、下划线或连字符")
    lock_version = args.get("lockVersion")
    if lock_version is not None and (type(lock_version) is not int or lock_version < 1):
        raise ParamError("lockVersion 须为正整数")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        ver = lock_version
        if ver is None:
            row = await plans.get_plan(ws_session, ws_user, plan_id)
            ver = row.lock_version
        out = await build_jobs.submit(plan_id, plans.VersionIn(lockVersion=ver), ws_session, ws_user, key=idem_key)
        return {"ontologyId": ws_user.ontology_id, **out}

    return await run_in_workspace(c, target_oid, _run, require_write=True)


async def _ontology_build_job_get(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology import build_jobs

    if set(args) - {"ontologyId", "jobId", "includeEvents", "after"}:
        raise ParamError("ontology_build_job_get 仅接受 jobId / 可选 includeEvents / after / ontologyId")
    target_oid = parse_ontology_id_arg(args)
    job_id = str(args.get("jobId") or "").strip()
    if not job_id or len(job_id) > 64:
        raise ParamError("jobId 必填")
    include_events = args.get("includeEvents", False)
    if type(include_events) is not bool:
        raise ParamError("includeEvents 须为布尔值")
    after = args.get("after", 0)
    if type(after) is not int or after < 0:
        raise ParamError("after 须为非负整数")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        job = await build_jobs.owned(ws_session, ws_user, job_id)
        out: dict[str, Any] = {"ontologyId": ws_user.ontology_id, **(await build_jobs.public(ws_session, job))}
        if include_events:
            out["events"] = await build_jobs.history(job_id, ws_session, ws_user, after=after)
        return out

    return await run_in_workspace(c, target_oid, _run, require_write=False)


async def _ontology_build_definition_save(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology import build_plans as plans, plan_targets
    from app.modules.auto_ontology.definition_edit import EditApplyIn, apply_edit, definition_write_locks
    from app.modules.versioning.repo import ReleaseRepo

    if set(args) - {"ontologyId", "target", "targetId", "patch"}:
        raise ParamError("ontology_build_definition_save 仅接受 target / patch / 可选 targetId / 可选 ontologyId")
    target_oid = parse_ontology_id_arg(args)
    target = args.get("target")
    target_id = args.get("targetId")
    patch = args.get("patch")
    if not isinstance(target, str) or target not in plans.FIELDS:
        raise ParamError(f"target 须为 {', '.join(sorted(plans.FIELDS))} 之一")
    if target_id is not None and (not isinstance(target_id, str) or not 1 <= len(target_id.strip()) <= 64):
        raise ParamError("targetId 须为 1–64 字符的非空字符串或省略")
    target_id = target_id.strip() if isinstance(target_id, str) else None
    if not isinstance(patch, dict) or not 1 <= len(patch) <= 32:
        raise ParamError("patch 须为包含 1–32 个字段的对象")
    if target == "connection" and not target_id:
        raise ParamError("接入配置须选择已保存凭据的数据连接 targetId，不能通过接口生成密码")
    if target == "governance" and target_id != "current":
        raise ParamError("治理配置须传 targetId='current'")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        check_func(ws_user, "releases", "manage")
        plans.check_target(ws_user, target)
        try:
            cleaned = plans.clean_draft(target, patch)
        except (ValidationError, ValueError, TypeError) as exc:
            raise AppError(
                "定义字段未通过保存合同校验",
                code="BUILD_DEFINITION_INVALID",
                status_code=422,
                details={"issues": plans.error_issues(exc)},
            ) from None

        effective_id = target_id or (
            cleaned.get("objectType") if target in {"read_binding", "source_mapping"} else None
        )
        if effective_id:
            original = await plans.original_definition(ws_session, ws_user, target, effective_id)
            base = original.pop("base")
            edit = {k: original[k] for k in ("targetId", "version", "lockVersion", "baseDigest") if k in original}
        else:
            base, edit = {}, None

        release = await ReleaseRepo(ws_session).latest()
        review = {
            "base": base,
            "patch": cleaned,
            "edit": edit,
            "releaseLockVersion": release.id if release else 0,
        }
        try:
            if target != "source_mapping":
                await definition_write_locks(ws_session, target, effective_id)
            if target in plan_targets.FIELDS:
                result = await plan_targets.apply(ws_session, ws_user, target, target_id, cleaned, review, c.request)
            elif target_id:
                result = await apply_edit(
                    EditApplyIn.model_validate({"target": target, "edit": edit, "patch": cleaned}),
                    ws_session,
                    ws_user,
                )
            else:
                result = await plans.apply_new(
                    {"target": target, "targetId": None}, review, cleaned, ws_session, ws_user
                )
        except (ValidationError, ValueError, TypeError) as exc:
            raise AppError(
                "定义保存未通过现有契约校验",
                code="BUILD_DEFINITION_INVALID",
                status_code=422,
                details={"issues": plans.error_issues(exc)},
            ) from None

        saved_id = result.get("targetId") or result.get("id") or effective_id
        return {**result, "target": target, "targetId": saved_id, "ontologyId": ws_user.ontology_id}

    return await run_in_workspace(c, target_oid, _run, require_write=True)


# ---------------------------------------------------------------- 委托平台内置 AI 构建


async def _ontology_build_ai_generate(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.auto_ontology import build_plans as plans
    from app.modules.auto_ontology.build_conversation import ChatIn, converse

    if set(args) - {"ontologyId", "prompt", "planId", "lockVersion", "autoApply", "maxSteps"}:
        raise ParamError("ontology_build_ai_generate 包含未支持的字段")
    target_oid = parse_ontology_id_arg(args)
    prompt = str(args.get("prompt") or "").strip()
    if not prompt or len(prompt) > 4000:
        raise ParamError("prompt 必填（1–4000 字）")
    plan_id = args.get("planId")
    if plan_id is not None and (not isinstance(plan_id, str) or not 1 <= len(plan_id.strip()) <= 64):
        raise ParamError("planId 须为 1–64 字符")
    plan_id = plan_id.strip() if isinstance(plan_id, str) else None
    lock_version = args.get("lockVersion")
    if lock_version is not None and (type(lock_version) is not int or lock_version < 1):
        raise ParamError("lockVersion 须为正整数")
    auto_apply = args.get("autoApply", False)
    if type(auto_apply) is not bool:
        raise ParamError("autoApply 须为布尔值")
    max_steps = args.get("maxSteps", 20)
    if type(max_steps) is not int or not 1 <= max_steps <= 20:
        raise ParamError("maxSteps 须为 1–20 的整数")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        ver = lock_version
        if plan_id is not None and ver is None:
            row = await plans.get_plan(ws_session, ws_user, plan_id)
            ver = row.lock_version
        chat_body = ChatIn.model_validate(
            {
                "prompt": prompt,
                **({"planId": plan_id, "lockVersion": ver} if plan_id is not None else {}),
            }
        )
        reply = await converse(chat_body, ws_session, ws_user, require_plan=True)
        out: dict[str, Any] = {"ontologyId": ws_user.ontology_id, **reply}
        plan = reply.get("plan")
        if auto_apply and isinstance(plan, dict) and plan.get("id"):
            applied = await _apply_plan_steps(
                ws_session,
                ws_user,
                c.request,
                plan["id"],
                lock_version=plan.get("lockVersion"),
                apply_all=True,
                max_steps=max_steps,
            )
            out["plan"] = applied
            out["appliedCount"] = applied["appliedCount"]
            out["stoppedReason"] = applied["stoppedReason"]
        return out

    return await run_in_workspace(c, target_oid, _run, require_write=True)


# ---------------------------------------------------------------- 正式发布检查与发布


async def _ontology_release_precheck(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.versioning.precheck import formal_precheck
    from app.modules.versioning.repo import ReleaseRepo

    if set(args) - {"ontologyId", "lockVersion"}:
        raise ParamError("ontology_release_precheck 仅接受可选 ontologyId / lockVersion")
    target_oid = parse_ontology_id_arg(args)
    lock_version = args.get("lockVersion")
    if lock_version is not None and (type(lock_version) is not int or lock_version < 0):
        raise ParamError("lockVersion 须为非负整数")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        check_func(ws_user, "releases", "manage")
        if not (ws_user.is_ontology_admin or ws_user.ontology_role == "owner"):
            raise Forbidden("正式发布检查需要本体所有者或本体管理员权限")
        repo = ReleaseRepo(ws_session)
        latest = await repo.latest()
        formal = await repo.latest_metadata(formal=True)
        ver_lock = lock_version if lock_version is not None else (latest.id if latest else 0)
        result = await formal_precheck(ws_session, ws_user, ver_lock, start=False)
        return {
            "ontologyId": ws_user.ontology_id,
            "lockVersion": ver_lock,
            "latestVer": latest.ver if latest else None,
            "formalVer": formal["ver"] if formal else None,
            **result,
        }

    return await run_in_workspace(c, target_oid, _run, require_write=False)


async def _ontology_release_publish(c: Any, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.versioning.repo import ReleaseRepo
    from app.modules.versioning.service import VersioningService

    if set(args) - {"ontologyId", "note", "lockVersion"}:
        raise ParamError("ontology_release_publish 仅接受可选 ontologyId / note / lockVersion")
    target_oid = parse_ontology_id_arg(args)
    note = args.get("note", "")
    if not isinstance(note, str) or len(note) > 500:
        raise ParamError("note 须为 500 字以内字符串")
    lock_version = args.get("lockVersion")
    if lock_version is not None and (type(lock_version) is not int or lock_version < 0):
        raise ParamError("lockVersion 须为非负整数")

    async def _run(ws_session: Any, ws_user: Any) -> dict[str, Any]:
        check_func(ws_user, "releases", "manage")
        if not (ws_user.is_ontology_admin or ws_user.ontology_role == "owner"):
            raise Forbidden("正式发布需要本体所有者或本体管理员权限")
        repo = ReleaseRepo(ws_session)
        latest = await repo.latest()
        ver_lock = lock_version if lock_version is not None else (latest.id if latest else 0)
        ver = await VersioningService().create_formal(
            ws_session, user=ws_user, note=note.strip(), lock_version=ver_lock
        )
        rel = await repo.by_ver_or_404(ver)
        return {
            "ontologyId": ws_user.ontology_id,
            "ver": rel.ver,
            "scope": rel.scope,
            "note": rel.note,
            "lockVersion": rel.id,
            "publishedAt": rel.published_at.isoformat() if rel.published_at else None,
        }

    return await run_in_workspace(c, target_oid, _run, require_write=True)


# ---------------------------------------------------------------- MCP Tool 注册


def register_builder_tools(tool_cls: type) -> tuple[Any, ...]:
    """返回全部本体工作空间创建与 AI 构建 MCP 工具列表（供 mcp_tools.py 注册）。"""
    return (
        tool_cls(
            "ontology_workspaces_list",
            "工作空间列表",
            "列出当前身份与 API 密钥有权访问的全部本体工作空间（含 id / code / name / domain / role）。",
            "meta:read",
            {"type": "object", "properties": {}, "additionalProperties": False},
            _ontology_workspaces_list,
            read_only=True,
        ),
        tool_cls(
            "ontology_workspace_create",
            "创建专属本体工作空间",
            "为外部系统创建独立的本体工作空间，将当前身份设为所有者（owner）、初始化默认事件，并自动将该空间绑定到当前 API 密钥授权范围。创建后可用返回的 id 作为 ontologyId 参数继续构建。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "code": {
                        **_STR,
                        "pattern": "^[a-z][a-z0-9-]{1,62}$",
                        "description": "工作空间唯一英文编号（小写字母开头，允许小写字母/数字/连字符，如 erp-oms）",
                    },
                    "name": {**_STR, "minLength": 1, "maxLength": 128, "description": "工作空间中文/显示名称"},
                    "description": {**_STR, "maxLength": 1000, "default": "", "description": "业务背景与覆盖范围说明"},
                    "domain": {**_STR, "maxLength": 64, "default": "", "description": "业务领域标签（如 供应链 / CRM / MES）"},
                },
                "required": ["code", "name"],
                "additionalProperties": False,
            },
            _ontology_workspace_create,
            read_only=False,
        ),
        tool_cls(
            "ontology_build_schema",
            "构建契约与建模规范发现",
            "获取当前工作空间允许维护的全部本体资源类型（object/relation/metric/dimension/dictionary/knowledge/action/event/rule/function/lifecycle/shared_property/interface/collection/read_binding/source_mapping/automation/condition）、字段合同、${步骤key} 依赖引用语法与建模规则。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "target": {**_STR, "description": "可选：仅查看指定资源类型的字段合同"},
                },
                "additionalProperties": False,
            },
            _ontology_build_schema,
            read_only=True,
        ),
        tool_cls(
            "ontology_build_search",
            "构建：检索已有本体定义",
            "检索目标工作空间已存在的本体定义（含草稿与已保存定义）；传 objectType 可沿关系发现相邻对象及关联动作/规则/事件/条件。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "query": {**_STR, "maxLength": 200, "default": "", "description": "关键词，留空浏览"},
                    "target": {**_STR, "description": "可选：按资源类型过滤（如 object/relation/metric/action）"},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "objectType": {**_STR, "description": "可选：按对象编号查找相邻能力"},
                },
                "additionalProperties": False,
            },
            _ontology_build_search,
            read_only=True,
        ),
        tool_cls(
            "ontology_build_read",
            "构建：读取完整定义与版本",
            "按资源类型与真实编号读取完整定义内容、版本号与摘要，用于编辑前核对原定义。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "target": {**_STR, "description": "资源类型（如 object/relation/metric/action/function）"},
                    "targetId": {**_STR, "minLength": 1, "maxLength": 64, "description": "真实定义编号"},
                },
                "required": ["target", "targetId"],
                "additionalProperties": False,
            },
            _ontology_build_read,
            read_only=True,
        ),
        tool_cls(
            "ontology_build_inspect",
            "构建：诊断对象工程就绪度",
            "检查对象主键、发布状态、属性映射与读取绑定是否已满足问数与动作执行要求，返回具体工程缺口。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "objectType": {**_STR, "minLength": 1, "maxLength": 64, "description": "对象类型编号"},
                    "fields": {"type": "array", "items": _STR, "maxItems": 64, "description": "可选：需核查的属性 API 列表"},
                },
                "required": ["objectType"],
                "additionalProperties": False,
            },
            _ontology_build_inspect,
            read_only=True,
        ),
        tool_cls(
            "ontology_build_source_search",
            "构建：搜索已接入数据源的库表目录",
            "按关键词搜索当前或指定工作空间已接入外部数据源中的真实库表清单（不含凭据），用于配置 source_mapping 与对象导入前探查。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "query": {**_STR, "maxLength": 200, "default": "", "description": "表名、说明或数据源关键词，留空浏览"},
                    "cursor": {**_STR, "maxLength": 64, "description": "可选：上一页返回的 nextCursor"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10},
                },
                "additionalProperties": False,
            },
            _ontology_build_source_search,
            manage_pages=("connections", "object-types"),
            read_only=True,
        ),
        tool_cls(
            "ontology_build_source_read",
            "构建：读取源表真实列定义与主键外键",
            "读取已接入数据源指定表的真实列类型、主键、外键与推荐属性映射，不读取源表业务样本行。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "datasourceId": {**_STR, "minLength": 1, "maxLength": 64, "description": "数据连接编号（来自 ontology_build_source_search）"},
                    "schema": {**_STR, "minLength": 1, "maxLength": 128, "description": "模式名（如 public）"},
                    "table": {**_STR, "minLength": 1, "maxLength": 128, "description": "表名或索引名"},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 50},
                },
                "required": ["datasourceId", "schema", "table"],
                "additionalProperties": False,
            },
            _ontology_build_source_read,
            manage_pages=("connections", "object-types"),
            read_only=True,
        ),
        tool_cls(
            "ontology_build_plan_create",
            "构建：创建多步依赖构建计划",
            "提交并持久化按依赖排序的跨资源本体构建计划（最多 20 步，支持 ${步骤key} 引用前序新建对象的真实编号与 read_binding.managed=true 托管表初始化）。先调用 ontology_build_schema 确认字段契约。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "title": {**_STR, "minLength": 1, "maxLength": 120, "description": "本批构建方案标题"},
                    "steps": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 20,
                        "description": "按依赖顺序排列的构建步骤（对象 → 共享属性/接口 → 托管表绑定 → 关系 → 指标/函数 → 动作/事件/规则）",
                        "items": {
                            "type": "object",
                            "properties": {
                                "key": {**_STR, "pattern": "^[a-zA-Z][a-zA-Z0-9_-]{0,39}$"},
                                "target": _STR,
                                "targetId": {"type": ["string", "null"], "default": None},
                                "dependsOn": {"type": "array", "items": _STR, "default": []},
                                "patch": {"type": "object"},
                            },
                            "required": ["key", "target", "patch"],
                        },
                    },
                    "questions": {
                        "type": "array",
                        "maxItems": 50,
                        "description": "可选：业务需求到步骤 key 的覆盖映射；省略时自动生成默认覆盖项",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": _STR,
                                "question": _STR,
                                "steps": {"type": "array", "items": _STR},
                                "deferred": {"type": ["string", "null"]},
                            },
                            "required": ["id", "question"],
                        },
                    },
                },
                "required": ["title", "steps"],
                "additionalProperties": False,
            },
            _ontology_build_plan_create,
            manage_pages=("releases",),
            read_only=False,
        ),
        tool_cls(
            "ontology_build_plan_get",
            "构建：查看计划状态与回执",
            "读取构建计划的当前状态、lockVersion、每步保存回执（含真实 targetId）与失败诊断明细。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "planId": {**_STR, "minLength": 1, "maxLength": 64, "description": "构建计划编号（BUILD-...）"},
                },
                "required": ["planId"],
                "additionalProperties": False,
            },
            _ontology_build_plan_get,
            read_only=True,
        ),
        tool_cls(
            "ontology_build_plan_apply",
            "构建：保存并执行构建计划",
            "按依赖顺序逐项保存构建计划步骤（每次保存以 working 工作副本落库，不污染正式发布列表）。某一步失败时立即停止并保留已保存步骤的回执及精确字段错误，便于通过 ontology_build_plan_revise 修正后续跑。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "planId": {**_STR, "minLength": 1, "maxLength": 64, "description": "构建计划编号（BUILD-...）"},
                    "lockVersion": {"type": "integer", "minimum": 1, "description": "可选：乐观锁版本；省略时自动读取当前版本"},
                    "applyAll": {"type": "boolean", "default": True, "description": "true 连续保存到完成或出错；false 仅推进下一步"},
                    "maxSteps": {"type": "integer", "minimum": 1, "maximum": 20, "default": 20},
                },
                "required": ["planId"],
                "additionalProperties": False,
            },
            _ontology_build_plan_apply,
            manage_pages=("releases",),
            read_only=False,
        ),
        tool_cls(
            "ontology_build_plan_revise",
            "构建：修订待执行或失败步骤",
            "修改构建计划中尚未保存或失败步骤的 patch，保留已保存步骤及其回执，修订后可重新调用 ontology_build_plan_apply 继续保存。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "planId": {**_STR, "minLength": 1, "maxLength": 64},
                    "stepKey": {**_STR, "minLength": 1, "maxLength": 40, "description": "待修订的步骤 key"},
                    "patch": {"type": "object", "description": "修订后的完整步骤 patch"},
                    "lockVersion": {"type": "integer", "minimum": 1, "description": "可选：乐观锁版本；省略时自动读取当前版本"},
                },
                "required": ["planId", "stepKey", "patch"],
                "additionalProperties": False,
            },
            _ontology_build_plan_revise,
            manage_pages=("releases",),
            read_only=False,
        ),
        tool_cls(
            "ontology_build_plan_verify",
            "构建：独立核验已保存定义与就绪度",
            "脱离保存回执重新回读已保存的本体定义，并核查对象工程就绪度与能力配置；传 readData=true 可附带抽样核验数据可读性。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "planId": {**_STR, "minLength": 1, "maxLength": 64},
                    "readData": {"type": "boolean", "default": False, "description": "是否对已配置绑定的对象执行 1 行抽样读取核验"},
                },
                "required": ["planId"],
                "additionalProperties": False,
            },
            _ontology_build_plan_verify,
            read_only=True,
        ),
        tool_cls(
            "ontology_build_plan_submit",
            "构建：提交后台异步构建作业",
            "将多步构建计划幂等提交到平台持久后台队列异步逐项保存，避免大方案单次 HTTP 超时；提交后用 ontology_build_job_get 轮询进度。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "planId": {**_STR, "minLength": 1, "maxLength": 64, "description": "构建计划编号（BUILD-...）"},
                    "idempotencyKey": {**_STR, "pattern": "^[A-Za-z0-9_-]{1,80}$", "description": "必填稳定幂等键"},
                    "lockVersion": {"type": "integer", "minimum": 1, "description": "可选：乐观锁版本；省略时自动读取当前版本"},
                },
                "required": ["planId", "idempotencyKey"],
                "additionalProperties": False,
            },
            _ontology_build_plan_submit,
            manage_pages=("releases",),
            read_only=False,
        ),
        tool_cls(
            "ontology_build_job_get",
            "构建：查询后台构建作业状态与事件",
            "查询通过 ontology_build_plan_submit 提交的后台构建作业当前状态、已完成步数与错误诊断（可选附带事件流）。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "jobId": {**_STR, "minLength": 1, "maxLength": 64, "description": "后台作业编号（BUILDJOB-...）"},
                    "includeEvents": {"type": "boolean", "default": False, "description": "是否附带作业执行事件列表"},
                    "after": {"type": "integer", "minimum": 0, "default": 0, "description": "事件增量游标"},
                },
                "required": ["jobId"],
                "additionalProperties": False,
            },
            _ontology_build_job_get,
            read_only=True,
        ),
        tool_cls(
            "ontology_build_definition_save",
            "构建：单步创建或更新本体定义",
            "直接创建或更新单个本体定义（对象、关系、指标、维度、字典、知识、动作、事件、规则、函数、生命周期、共享属性、接口、集合、托管表/读取绑定、来源映射、业务条件、流程），适合增量补充或快速微调。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "target": {**_STR, "description": "资源类型（来自 ontology_build_schema 的 targets）"},
                    "targetId": {"type": ["string", "null"], "description": "新建时省略或传 null；编辑已有定义时传真实编号"},
                    "patch": {"type": "object", "description": "符合 ontology_build_schema 合同的定义字段"},
                },
                "required": ["target", "patch"],
                "additionalProperties": False,
            },
            _ontology_build_definition_save,
            manage_pages=("releases",),
            read_only=False,
        ),
        tool_cls(
            "ontology_build_ai_generate",
            "构建：委托平台内置 AI 生成本体方案",
            "将外部系统的自然语言需求或表结构说明交给仁谷平台内置构建助手，自动生成通过契约校验的多步构建计划；传 autoApply=true 可直接连续保存并返回每步回执。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "prompt": {**_STR, "minLength": 1, "maxLength": 4000, "description": "外部系统的业务需求、核心实体、关系、指标、动作或数据结构描述"},
                    "planId": {**_STR, "description": "可选：在此前计划基础上继续补充或进入下一阶段"},
                    "lockVersion": {"type": "integer", "minimum": 1, "description": "可选：续建计划的版本号"},
                    "autoApply": {"type": "boolean", "default": False, "description": "true 时生成方案后立即连续保存全部步骤"},
                    "maxSteps": {"type": "integer", "minimum": 1, "maximum": 20, "default": 20},
                },
                "required": ["prompt"],
                "additionalProperties": False,
            },
            _ontology_build_ai_generate,
            manage_pages=("releases",),
            read_only=False,
        ),
        tool_cls(
            "ontology_release_precheck",
            "发布：正式发布前影响与质量检查",
            "检查目标本体工作空间是否满足正式整版发布的破坏性影响与核心评测门槛要求，并返回当前 lockVersion。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "lockVersion": {"type": "integer", "minimum": 0, "description": "可选：当前发布锁版本；省略时自动读取最新"},
                },
                "additionalProperties": False,
            },
            _ontology_release_precheck,
            manage_pages=("releases",),
            read_only=True,
        ),
        tool_cls(
            "ontology_release_publish",
            "发布：正式发布完整本体版本",
            "为目标本体工作空间生成正式完整快照版本（scope=formal，需通过破坏性变更及核心评测门槛；工作副本保存在构建时已立即生效，仅在需要归档正式里程碑版本时调用）。",
            "ontology:build",
            {
                "type": "object",
                "properties": {
                    "ontologyId": _OID_PROP,
                    "note": {**_STR, "maxLength": 500, "default": "", "description": "本次正式发布说明"},
                    "lockVersion": {"type": "integer", "minimum": 0, "description": "可选：乐观锁版本；省略时自动读取最新"},
                },
                "additionalProperties": False,
            },
            _ontology_release_publish,
            manage_pages=("releases",),
            read_only=False,
        ),
    )


# ---------------------------------------------------------------- MCP Prompts


PROMPTS: dict[str, dict[str, Any]] = {
    "create_system_ontology": {
        "name": "create_system_ontology",
        "title": "为外部系统创建并构建专属本体",
        "description": "引导外部 AI Agent 通过 MCP 从零创建外部系统专属本体工作空间、设计对象/关系/托管表/动作/指标/规则、逐步保存并完成就绪核验。",
        "arguments": [
            {"name": "systemName", "description": "外部系统名称（如 ERP 订单系统 / CRM 客户系统 / MES 车间系统）", "required": True},
            {"name": "domain", "description": "业务领域标签（如 供应链 / 零售 / 制造）", "required": False},
            {"name": "requirements", "description": "核心实体、关系、指标或动作需求简述", "required": False},
        ],
    }
}


def list_prompts() -> list[dict[str, Any]]:
    return list(PROMPTS.values())


def get_prompt(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = PROMPTS.get(name)
    if spec is None:
        raise ParamError(f"未知提示模板：{name}")
    args = arguments or {}
    if not isinstance(args, dict):
        raise ParamError("arguments 须为对象")
    system_name = str(args.get("systemName") or "").strip()
    if not system_name:
        raise ParamError("create_system_ontology 需要 systemName 参数")
    domain = str(args.get("domain") or "").strip()
    requirements = str(args.get("requirements") or "").strip()

    extra_lines = []
    if domain:
        extra_lines.append(f"- 业务领域：{domain}")
    if requirements:
        extra_lines.append(f"- 需求说明：{requirements}")
    context_block = ("\n" + "\n".join(extra_lines)) if extra_lines else ""

    prompt_text = (
        f"请为外部系统「{system_name}」在仁谷本体平台创建并构建一套完整、可立即使用的专属本体。{context_block}\n\n"
        "请严格按以下 MCP 工具步骤执行：\n"
        "1. 先调用 `ontology_workspaces_list` 查看现有工作空间，避免编号冲突；再调用 `ontology_workspace_create` 创建专属工作空间，记录返回的 `id`（记为 `ontologyId`）。\n"
        "2. 调用 `ontology_build_schema(ontologyId=...)` 读取平台全部受控资源类型、字段合同与建模规则；若需映射已有外部数据库表，先调用 `ontology_build_source_search` 与 `ontology_build_source_read` 读取真实表列与主键外键。\n"
        "3. 选择构建方式：\n"
        "   - **方式 A（推荐，直接自主设计）**：按依赖顺序（object → shared_property/interface → read_binding(managed=true) 或 source_mapping → relation → dimension/dictionary → function/metric → lifecycle → action/event → condition/rule）调用 `ontology_build_plan_create` 创建计划（≤20 步，后续步骤用 `${前序步骤key}` 引用真实编号并声明 `dependsOn`），再调用 `ontology_build_plan_apply(applyAll=true)` 连续保存（大方案亦可用 `ontology_build_plan_submit` + `ontology_build_job_get` 异步后台保存）。若某步报错，按返回的 `issues` 调用 `ontology_build_plan_revise` 修正并重新 apply；超过 20 步时分批创建下一阶段计划。\n"
        "   - **方式 B（委托平台内置 AI）**：调用 `ontology_build_ai_generate(ontologyId=..., prompt=..., autoApply=true)` 由平台内置构建助手自动规划并保存。\n"
        "4. 若没有外部物理数据库表，务必为每个核心对象追加 `target='read_binding'` 且 `patch={'objectType': '${对象步骤key}', 'managed': true}` 初始化工作空间隔离托管表，并为关键对象规划「新建」与「修改」动作，确保本体立即可写入与查询数据。\n"
        "5. 全部步骤保存后，调用 `ontology_build_plan_verify(ontologyId=..., planId=..., readData=true)` 与 `capabilities_get(ontologyId=...)` 独立核验；也可直接传同一 `ontologyId` 调用 `ontology_action_execute` 录入首条验证数据，再调用 `object_query` / `metric_query` / `qa_ask` 完成端到端闭环验证。\n"
        "6. 如需正式归档版本，调用 `ontology_release_precheck` 检查门槛，通过后再调用 `ontology_release_publish`。"
    )
    return {
        "description": spec["description"],
        "messages": [
            {
                "role": "user",
                "content": {"type": "text", "text": prompt_text},
            }
        ],
    }

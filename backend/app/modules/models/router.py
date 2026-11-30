"""Unified Model Hub service & FastAPI router (`/api/ontology/v1/models`)."""

from __future__ import annotations

import ipaddress
import json
from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import event, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.auth import CurrentUser, CurrentUserDep, check_func, is_ontology_owner, resolve_user
from app.common.context import ViewContextDep, check_writable, readonly_extra
from app.common.ontology import require_ontology_id
from app.core import clock
from app.core.errors import AppError, Conflict, Forbidden, NotFound
from app.core.schema import ApiModel
from app.core.schema_probe import relation_exists
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.admin.model_settings import clear_model_runtime_cache
from app.modules.data.secrets import encrypt_password
from app.modules.models.adapters import (
    invoke_model_endpoint,
    invoke_model_with_fallback,
    resolve_model_chain,
)
from app.modules.models.models import ModelEndpoint, ModelRoute

router = APIRouter(tags=["models"])


def _invalidate_runtime_cache(session: AsyncSession) -> None:
    clear_model_runtime_cache()
    sync_session = getattr(session, "sync_session", None)
    if sync_session is not None:
        event.listen(
            sync_session,
            "after_commit",
            lambda _s: clear_model_runtime_cache(),
            once=True,
        )

ModelKind = Literal["llm", "embedding", "rerank", "ml_sync", "compute_async"]
AdapterType = Literal[
    "openai_chat",
    "anthropic_messages",
    "ollama_chat",
    "openai_embeddings",
    "ollama_embeddings",
    "cohere_rerank",
    "kserve_v2",
    "rest_mapped",
    "rengu_envelope_v1",
    "rengu_job_v1",
]
RouteSlot = Literal["qa", "ontology", "fast", "reasoning", "vision", "embedding", "rerank"]


class ModelEndpointIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    model_key: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]{1,126}$")
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    scope: Literal["platform", "ontology"] = "ontology"
    model_kind: ModelKind
    adapter_type: AdapterType
    provider: str = Field(default="", max_length=64)
    base_url: str = Field(min_length=4, max_length=512)
    model_name: str = Field(default="", max_length=160)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    adapter_config: dict[str, Any] = Field(default_factory=dict)
    auth_type: Literal["none", "bearer", "api_key", "basic", "hmac"] = "none"
    auth_header: str = Field(default="Authorization", max_length=64)
    auth_secret: str | None = Field(default=None, max_length=2048)
    network_allowlist: list[str] = Field(default_factory=list, max_length=32)
    data_boundary: Literal["internal_only", "external_cloud"] = "internal_only"
    fallback_model_key: str | None = Field(default=None, max_length=128)
    status: Literal["active", "disabled"] = "active"

    @field_validator("network_allowlist")
    @classmethod
    def _valid_network_allowlist(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for entry in values:
            if not isinstance(entry, str) or not entry.strip():
                raise ValueError("网段白名单条目不能为空，须为合法 CIDR（如 10.0.0.0/8）")
            cidr = entry.strip()
            try:
                ipaddress.ip_network(cidr, strict=False)
            except ValueError:
                raise ValueError(f"无效的网段白名单 CIDR 格式：{cidr}") from None
            cleaned.append(cidr)
        return cleaned


class ModelTestIn(ApiModel):
    sample_input: dict[str, Any] = Field(default_factory=dict)


class CopyModelIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    source_ontology_id: int = Field(gt=0, strict=True)
    source_version: int = Field(ge=1, strict=True)


def _require_copy_owner(user: CurrentUser) -> None:
    if (not is_ontology_owner(user) or user.api_scopes is not None or user.api_key_prefix
            or (user.platform_func or {}).get("settings") != "manage"):
        raise Forbidden("需要两侧本体所有者及平台设置管理权限")


@router.post("/models/{model_key}:copy-from-workspace", status_code=201, summary="向已指定沙盘复制同地址的问答模型")
async def copy_chat_model(model_key: str, body: CopyModelIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.core.config import get_settings
    from app.jobs.scope import scoped_sessions

    check_writable(ctx.ver, ctx.preview_as)
    dest = require_ontology_id(session)
    _require_copy_owner(user)
    if dest == body.source_ontology_id or (body.source_ontology_id, dest) not in get_settings().model_copy_workspace_pairs:
        raise Forbidden("此来源和目的空间未启用模型复制")
    async with scoped_sessions(body.source_ontology_id, worker=False)() as source:
        actor = await resolve_user(source, user.id, user.tenant_id)
        _require_copy_owner(actor)
        template = await _lookup_model_endpoint(source, body.source_ontology_id, model_key)
        if (template is None or template.ontology_id != body.source_ontology_id or template.scope != "ontology"
                or template.model_key != model_key or template.model_kind != "llm" or template.status != "active"):
            raise NotFound("来源空间没有该已启用问答模型")
        if template.lock_version != body.source_version:
            raise Conflict("来源模型配置已变化，请刷新后再复制", code="VERSION_CONFLICT")
        if template.auth_type != "none" and not template.auth_cipher:
            raise Conflict("来源模型尚未配置凭据")
        # Only the existing endpoint is copied. No caller-controlled URL, header, or secret.
        dto = ModelEndpointIn.model_validate({**_public_endpoint(template), "fallbackModelKey": None})
        saved = await create_model(dto, session, user)
        row = await session.get(ModelEndpoint, saved["id"])
        row.auth_cipher = template.auth_cipher
        await session.flush()
        return {"modelKey": row.model_key, "ontologyId": dest, "hasSecret": bool(row.auth_cipher)}


class ModelRouteIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    slot: RouteSlot
    scope: Literal["ontology", "platform"] = "ontology"
    primary_model_key: str = Field(min_length=1, max_length=128)
    fallback_model_keys: list[str] = Field(default_factory=list, max_length=5)
    policy: dict[str, Any] = Field(default_factory=dict)


class GenerateFunctionIn(ApiModel):
    function_name: str = Field(pattern=r"^[a-z][a-z0-9_]{1,62}$")
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    object_type: str | None = Field(default=None, max_length=64)
    feature_mapping: dict[str, str] = Field(default_factory=dict)


class DerivedRefreshIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    object_id: str | None = Field(default=None, max_length=255)
    object_ids: list[str] | None = Field(default=None, max_length=200)
    limit: int = Field(default=50, ge=1, le=200)
    property_apis: list[str] | None = Field(default=None, max_length=64)


def _check_models_view(user: CurrentUser) -> None:
    if any(
        user.func.get(page, "none") in ("view", "manage")
        for page in ("settings", "functions", "qa-workbench", "ontology-overview", "models")
    ):
        return
    check_func(user, "functions", "view")


async def _lookup_model_endpoint(
    session: AsyncSession, oid: int, key_or_code: str
) -> ModelEndpoint | None:
    """Resolve model endpoint by model_key or code, prioritizing workspace-private override over platform fallback."""
    rows = list(
        await session.scalars(
            select(ModelEndpoint)
            .where(
                or_(ModelEndpoint.model_key == key_or_code, ModelEndpoint.code == key_or_code),
                or_(ModelEndpoint.ontology_id == oid, ModelEndpoint.ontology_id.is_(None)),
            )
            .order_by(ModelEndpoint.ontology_id.desc().nullslast(), ModelEndpoint.id.desc())
        )
    )
    return rows[0] if rows else None


def _public_endpoint(row: ModelEndpoint) -> dict[str, Any]:
    return {
        "id": row.id,
        "code": row.code,
        "modelKey": row.model_key,
        "name": row.name,
        "description": row.description,
        "scope": row.scope,
        "ontologyId": row.ontology_id,
        "modelKind": row.model_kind,
        "adapterType": row.adapter_type,
        "provider": row.provider,
        "baseUrl": row.base_url,
        "modelName": row.model_name,
        "capabilities": row.capabilities_json or {},
        "adapterConfig": row.adapter_config_json or {},
        "authType": row.auth_type,
        "authHeader": row.auth_header,
        "hasSecret": bool(row.auth_cipher),
        "networkAllowlist": row.network_allowlist_json or [],
        "dataBoundary": row.data_boundary,
        "fallbackModelKey": row.fallback_model_key,
        "healthStatus": row.health_status,
        "lastLatencyMs": row.last_latency_ms,
        "lastCheckedAt": row.last_checked_at.isoformat() if row.last_checked_at else None,
        "lastError": row.last_error,
        "status": row.status,
        "lockVersion": row.lock_version,
        "updatedAt": row.updated_at.isoformat() if row.updated_at else None,
    }


def _runtime_dict(row: ModelEndpoint) -> dict[str, Any]:
    return {
        **_public_endpoint(row),
        "authCipher": row.auth_cipher,
    }


async def resolve_model_by_key(session: AsyncSession, ontology_id: int | None, model_key: str) -> ModelEndpoint | None:
    if not await relation_exists(session, "public.ml_model_endpoint"):
        return None
    # Workspace-private endpoint takes precedence over platform-shared endpoint with the same key.
    scope_cond = (
        or_(ModelEndpoint.ontology_id == ontology_id, ModelEndpoint.ontology_id.is_(None))
        if ontology_id is not None
        else ModelEndpoint.ontology_id.is_(None)
    )
    rows = list(
        await session.scalars(
            select(ModelEndpoint)
            .where(
                ModelEndpoint.model_key == model_key,
                ModelEndpoint.status == "active",
                scope_cond,
            )
            .order_by(ModelEndpoint.ontology_id.desc().nullslast())
        )
    )
    return rows[0] if rows else None


async def invoke_registered_model(
    session: AsyncSession,
    ontology_id: int | None,
    model_key: str,
    payload: dict[str, Any],
    *,
    sensitive_fields: set[str] | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """Invoke a registered model with full route + endpoint fallback chain support."""
    chain = await resolve_model_chain(session, ontology_id, model_key)
    if not chain:
        raise NotFound(f"未找到可用模型：{model_key}", details={"modelKey": model_key})
    return await invoke_model_with_fallback(
        chain,
        payload,
        sensitive_fields=sensitive_fields,
        timeout_override_s=timeout_s,
        invoker=invoke_model_endpoint,
    )


@router.get("/models", summary="查询模型中心全部可用模型（平台共享 + 当前本体私有）")
async def list_models(
    session: SessionDep,
    user: CurrentUserDep,
    kind: ModelKind | None = Query(default=None),
    kw: str = Query(default="", max_length=100),
) -> dict[str, Any]:
    _check_models_view(user)
    oid = require_ontology_id(session)
    if not await relation_exists(session, "public.ml_model_endpoint"):
        return {"items": [], "total": 0}
    stmt = (
        select(ModelEndpoint)
        .where(or_(ModelEndpoint.ontology_id == oid, ModelEndpoint.ontology_id.is_(None)))
        .order_by(ModelEndpoint.scope.asc(), ModelEndpoint.id.desc())
    )
    if kind:
        stmt = stmt.where(ModelEndpoint.model_kind == kind)
    rows = list(await session.scalars(stmt))
    term = kw.strip().casefold()
    items = [
        _public_endpoint(r)
        for r in rows
        if not term or term in r.name.casefold() or term in r.model_key.casefold() or term in (r.provider or "").casefold()
    ]
    return {"items": items, "total": len(items)}


@router.post("/models", summary="注册模型端点到模型中心", status_code=201)
async def create_model(body: ModelEndpointIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    oid = require_ontology_id(session)
    if body.scope == "platform":
        check_func(user, "settings", "manage")
        target_oid = None
    else:
        check_func(user, "functions", "manage")
        target_oid = oid

    await get_adapter(session).xact_lock(session, "models.endpoint.code")
    existing = await session.scalar(
        select(ModelEndpoint).where(
            ModelEndpoint.model_key == body.model_key,
            ModelEndpoint.ontology_id.is_(None) if target_oid is None else ModelEndpoint.ontology_id == target_oid,
        )
    )
    if existing is not None:
        raise Conflict("模型标识 modelKey 已存在", code="DUPLICATE_KEY")

    existing_codes = list(await session.scalars(select(ModelEndpoint.code)))
    max_num = max(
        (int(c[4:]) for c in existing_codes if isinstance(c, str) and c.startswith("MDL-") and c[4:].isdigit()),
        default=0,
    )
    now = clock.now()
    row = ModelEndpoint(
        code=f"MDL-{max_num + 1:03d}",
        model_key=body.model_key,
        name=body.name.strip(),
        description=body.description.strip(),
        scope=body.scope,
        ontology_id=target_oid,
        model_kind=body.model_kind,
        adapter_type=body.adapter_type,
        provider=body.provider.strip(),
        base_url=body.base_url.strip(),
        model_name=body.model_name.strip(),
        capabilities_json=body.capabilities,
        adapter_config_json=body.adapter_config,
        auth_type=body.auth_type,
        auth_header=body.auth_header.strip() or "Authorization",
        auth_cipher=encrypt_password(body.auth_secret) if body.auth_secret else None,
        network_allowlist_json=body.network_allowlist,
        data_boundary=body.data_boundary,
        fallback_model_key=body.fallback_model_key,
        status=body.status,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    _invalidate_runtime_cache(session)
    return _public_endpoint(row)


@router.get("/models/routes", summary="读取默认模型路由槽位（qa / ontology / fast / reasoning / vision / embedding / rerank）")
async def list_routes(session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    _check_models_view(user)
    oid = require_ontology_id(session)
    if not await relation_exists(session, "public.ml_model_route"):
        return {"items": []}
    rows = list(
        await session.scalars(
            select(ModelRoute)
            .where(or_(ModelRoute.ontology_id == oid, ModelRoute.ontology_id.is_(None)))
            .order_by(ModelRoute.slot.asc(), ModelRoute.ontology_id.desc().nullslast())
        )
    )
    by_slot: dict[str, dict[str, Any]] = {}
    for r in rows:
        by_slot.setdefault(
            r.slot,
            {
                "slot": r.slot,
                "scope": "ontology" if r.ontology_id else "platform",
                "primaryModelKey": r.primary_model_key,
                "lockVersion": r.lock_version,
                "fallbackModelKeys": r.fallback_model_keys_json or [],
                "policy": r.policy_json or {},
            },
        )
    return {"items": list(by_slot.values())}


@router.put("/models/routes", summary="保存默认模型路由槽位")
async def save_route(body: ModelRouteIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    if body.scope == "platform":
        check_func(user, "settings", "manage")
        target_oid: int | None = None
        if await resolve_model_by_key(session, None, body.primary_model_key) is None:
            raise NotFound("平台级路由主模型须为已启用的平台共享模型", details={"modelKey": body.primary_model_key})
    else:
        if not is_ontology_owner(user) and user.func.get("functions", "none") != "manage":
            check_func(user, "settings", "manage")
        target_oid = require_ontology_id(session)
        if await resolve_model_by_key(session, target_oid, body.primary_model_key) is None:
            raise NotFound("主模型标识不存在或未启用", details={"modelKey": body.primary_model_key})
    scope_cond = (
        ModelRoute.ontology_id.is_(None) if target_oid is None else ModelRoute.ontology_id == target_oid
    )
    existing = await session.scalar(
        select(ModelRoute).where(scope_cond, ModelRoute.slot == body.slot)
    )
    now = clock.now()
    if existing is None:
        existing = ModelRoute(
            ontology_id=target_oid,
            slot=body.slot,
            primary_model_key=body.primary_model_key,
            fallback_model_keys_json=body.fallback_model_keys,
            policy_json=body.policy,
            created_by=user.id,
            created_at=now,
            updated_at=now,
        )
        session.add(existing)
    else:
        existing.primary_model_key = body.primary_model_key
        existing.fallback_model_keys_json = body.fallback_model_keys
        existing.policy_json = body.policy
        existing.lock_version += 1
        existing.updated_at = now
    await session.flush()
    _invalidate_runtime_cache(session)
    return {
        "slot": existing.slot,
        "scope": "ontology" if existing.ontology_id else "platform",
        "primaryModelKey": existing.primary_model_key,
        "lockVersion": existing.lock_version,
        "fallbackModelKeys": existing.fallback_model_keys_json,
        "policy": existing.policy_json,
    }


@router.delete("/models/routes/{slot}", summary="撤下本体路由覆盖，恢复默认模型选择")
async def inherit_route(slot: RouteSlot, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep,
                        lock_version: int = Query(ge=1, alias="lockVersion")):
    check_writable(ctx.ver, ctx.preview_as)
    if not is_ontology_owner(user) and user.func.get("functions") != "manage":
        check_func(user, "settings", "manage")
    row = await session.scalar(select(ModelRoute).where(
        ModelRoute.ontology_id == require_ontology_id(session), ModelRoute.slot == slot).with_for_update())
    if row is not None:
        if row.lock_version != lock_version:
            raise Conflict("模型路由已修改，请刷新后再恢复默认", code="VERSION_CONFLICT")
        await session.delete(row)
        await session.flush()
        _invalidate_runtime_cache(session)
    return {"slot": slot, "inherited": True}


@router.put("/models/{model_key}", summary="更新模型端点配置")
async def update_model(model_key: str, body: ModelEndpointIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    oid = require_ontology_id(session)
    row = await _lookup_model_endpoint(session, oid, model_key)
    if row is None:
        raise NotFound("模型端点不存在")
    if row.scope == "platform" or row.ontology_id is None:
        check_func(user, "settings", "manage")
    else:
        check_func(user, "functions", "manage")

    if row.auth_cipher and body.auth_type != "none" and not body.auth_secret and (
        body.base_url.strip().rstrip("/") != row.base_url.rstrip("/")
        or body.adapter_type != row.adapter_type or body.auth_type != row.auth_type
        or (body.auth_header.strip() or "Authorization") != row.auth_header
        or body.adapter_config != (row.adapter_config_json or {})
    ):
        raise Conflict("修改服务地址、适配器或鉴权映射时请为新配置重新提供凭据", code="MODEL_SECRET_REBIND_REQUIRED")
    row.name = body.name.strip()
    row.description = body.description.strip()
    row.model_kind = body.model_kind
    row.adapter_type = body.adapter_type
    row.provider = body.provider.strip()
    row.base_url = body.base_url.strip()
    row.model_name = body.model_name.strip()
    row.capabilities_json = body.capabilities
    row.adapter_config_json = body.adapter_config
    row.auth_type = body.auth_type
    row.auth_header = body.auth_header.strip() or "Authorization"
    if body.auth_type == "none":
        row.auth_cipher = None
    elif body.auth_secret:
        row.auth_cipher = encrypt_password(body.auth_secret)
    row.network_allowlist_json = body.network_allowlist
    row.data_boundary = body.data_boundary
    row.fallback_model_key = body.fallback_model_key
    row.status = body.status
    row.lock_version += 1
    row.updated_at = clock.now()
    await session.flush()
    _invalidate_runtime_cache(session)
    return _public_endpoint(row)


@router.delete("/models/{model_key}", summary="删除模型端点")
async def delete_model(model_key: str, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    oid = require_ontology_id(session)
    row = await _lookup_model_endpoint(session, oid, model_key)
    if row is None:
        raise NotFound("模型端点不存在")
    if row.scope == "platform" or row.ontology_id is None:
        check_func(user, "settings", "manage")
    else:
        check_func(user, "functions", "manage")
    await session.delete(row)
    await session.flush()
    _invalidate_runtime_cache(session)
    return {"deleted": True, "modelKey": row.model_key}


@router.post("/models/{model_key}:test", summary="测试模型端点连接与适配器映射")
async def test_model(model_key: str, body: ModelTestIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    _check_models_view(user)
    oid = require_ontology_id(session)
    row = await _lookup_model_endpoint(session, oid, model_key)
    if row is None:
        raise NotFound("模型端点不存在")
    if row.scope == "platform" or row.ontology_id is None:
        check_func(user, "settings", "manage")
    else:
        check_func(user, "functions", "manage")
    sample = body.sample_input or (
        {"prompt": "请回复 OK"}
        if row.model_kind == "llm"
        else {"texts": ["ping"]}
        if row.model_kind == "embedding"
        else {"query": "ping", "documents": ["pong"]}
        if row.model_kind == "rerank"
        else {"ping": 1}
    )
    now = clock.now()
    try:
        res = await invoke_model_endpoint(_runtime_dict(row), sample, timeout_override_s=15.0)
        row.health_status = "ok"
        row.last_latency_ms = int(res.get("latencyMs") or 0)
        row.last_checked_at = now
        row.last_error = None
        await session.flush()
        return {"ok": True, "latencyMs": row.last_latency_ms, "output": res.get("output"), "redactedFields": res.get("redactedFields", [])}
    except AppError as err:
        row.health_status = "error"
        row.last_checked_at = now
        row.last_error = err.message[:300]
        await session.flush()
        return {"ok": False, "errorCode": err.code, "errorMessage": err.message}


@router.post("/models/{model_key}:generate-function", summary="一键从已注册模型生成强类型本体函数（支持特征映射）")
async def generate_model_function(
    model_key: str, body: GenerateFunctionIn, session: SessionDep, user: CurrentUserDep
) -> dict[str, Any]:
    """Generate a ready-to-use Python Ontology Function wrapping `ont.call_model(model_key, ...)` with optional object feature extraction."""
    from app.modules.functions import service as fn_service
    from app.modules.functions.schemas import CreateIn

    check_func(user, "functions", "manage")
    oid = require_ontology_id(session)
    row = await resolve_model_by_key(session, oid, model_key)
    if row is None:
        raise NotFound("模型端点不存在或未启用")

    mk_lit = json.dumps(row.model_key, ensure_ascii=False)
    if body.object_type:
        obj_lit = json.dumps(body.object_type, ensure_ascii=False)
        safe_doc_obj = body.object_type.replace('"""', "").replace("\n", " ").replace("\r", " ")
        safe_doc_mk = row.model_key.replace('"""', "").replace("\n", " ").replace("\r", " ")
        fmap_lines = "\n".join(
            f"        {json.dumps(str(feat), ensure_ascii=False)}: obj.get({json.dumps(str(prop), ensure_ascii=False)}),"
            for feat, prop in (body.feature_mapping or {}).items()
        )
        features_expr = f"{{\n{fmap_lines}\n    }}" if fmap_lines else "obj"
        code = (
            f"def {body.function_name}(object_id: str) -> dict[str, Any]:\n"
            f'    """自动生成的模型封装函数：从本体对象 {safe_doc_obj} 装配特征并调用模型 {safe_doc_mk}。"""\n'
            f"    obj = ont.get_object({obj_lit}, object_id)\n"
            f"    if obj is None:\n"
            f'        return {{"found": False, "modelKey": {mk_lit}, "prediction": None}}\n'
            f"    features = {features_expr}\n"
            f"    result = ont.call_model({mk_lit}, features)\n"
            f'    return {{"found": True, "objectId": object_id, "modelKey": {mk_lit}, "prediction": result}}\n'
        )
        sample_in = {"object_id": "SAMPLE-001"}
    else:
        safe_doc_mk = row.model_key.replace('"""', "").replace("\n", " ").replace("\r", " ")
        code = (
            f"def {body.function_name}(payload: dict[str, Any]) -> dict[str, Any]:\n"
            f'    """自动生成的模型封装函数：直连模型中心 {safe_doc_mk}。"""\n'
            f"    result = ont.call_model({mk_lit}, payload)\n"
            f'    return {{"modelKey": {mk_lit}, "output": result}}\n'
        )
        sample_in = {"payload": {}}

    created = await fn_service.save(
        session,
        user,
        CreateIn(
            name=body.function_name,
            title=body.title,
            desc=body.description or f"封装模型 {row.name}（{row.model_key}）",
            timeout_s=30,
            code=code,
            runtime_mode="local",
            bound_object_types=[body.object_type] if body.object_type else [],
            capability_kind="predict" if row.model_kind == "ml_sync" else "compute",
            ai_usage_hint=f"调用模型 {row.name}（{row.model_key}）"[:500],
            sample_in=sample_in,
            change_title=f"生成模型函数：{body.title}"[:40],
        ),
    )
    return {"function": created, "modelKey": row.model_key}


@router.post(
    "/object-types/{code}/derived-properties:refresh",
    summary="重算并缓存对象类型的函数派生属性值（WP-FM4）",
)
async def refresh_derived_properties(
    code: str,
    body: DerivedRefreshIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
) -> dict[str, Any]:
    from app.modules.functions.derived_props import refresh_derived_properties_for_type
    from app.modules.qa import service as qa_svc

    _, _, viewer = await qa_svc.effective_viewer(session, user, ctx)
    target_ids = body.object_ids
    if not target_ids and body.object_id:
        target_ids = [body.object_id]
    had_preview = "preview_as" in session.info
    prev_preview = session.info.get("preview_as")
    if ctx.preview_as:
        session.info["preview_as"] = ctx.preview_as
    try:
        return await refresh_derived_properties_for_type(
            session,
            viewer,
            code,
            object_ids=target_ids,
            limit=body.limit,
            property_apis=body.property_apis,
            persist_cache=not bool(ctx.preview_as),
        )
    finally:
        if had_preview:
            session.info["preview_as"] = prev_preview
        else:
            session.info.pop("preview_as", None)


@router.get(
    "/object-types/{code}/objects/{object_id}/derived-properties",
    summary="读取或按需计算单个对象实例的函数派生属性值（WP-FM4）",
    openapi_extra=readonly_extra("history", "preview"),
)
async def read_object_derived_properties(
    code: str,
    object_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContextDep,
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    from app.modules.functions.derived_props import get_object_derived_properties
    from app.modules.qa import service as qa_svc

    _, _, viewer = await qa_svc.effective_viewer(session, user, ctx)
    had_preview = "preview_as" in session.info
    prev_preview = session.info.get("preview_as")
    if ctx.preview_as:
        session.info["preview_as"] = ctx.preview_as
    try:
        return await get_object_derived_properties(
            session,
            viewer,
            code,
            object_id,
            force_refresh=refresh,
            persist_cache=False,
        )
    finally:
        if had_preview:
            session.info["preview_as"] = prev_preview
        else:
            session.info.pop("preview_as", None)

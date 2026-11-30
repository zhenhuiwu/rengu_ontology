"""WP-FM4: Function-Backed Derived Properties Engine (`object_derived_value` cache & materialization).

Evaluates object properties configured with `Property.derivation_json`:
  {
      "functionCode": "FN-...",       # or "fnCode"
      "inputMapping": {"x": "prop_a"},
      "mode": "on_demand_cached" | "materialized" | "live",
      "ttlSeconds": 300,
      "outputPath": "$.score"         # optional JSONPath extraction from function output
  }

Enforces current-user governance/RLS via `executor.invoke_snapshot(...)`, checks TTL + function version
+ input hash freshness against `public.object_derived_value`, and upserts cache entries inside
isolated savepoints so read paths never fail on cache persistence contention.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.auth import CurrentUser, check_func
from app.common.ontology import require_ontology_id
from app.core import clock
from app.core.errors import AppError, NotFound
from app.core.schema_probe import relation_exists
from app.modules.functions import executor, service as fn_service
from app.modules.functions.models import FnVersion, Function
from app.modules.models.adapters import extract_json_path, render_template
from app.modules.models.models import ObjectDerivedValue
from app.modules.static.models import ObjectType, Property

DEFAULT_TTL_SECONDS = 300
MAX_REFRESH_LIMIT = 200
_DERIVED_ENVELOPE_MARKER = "__derived_v1__"


def parse_derivation_spec(raw: Any) -> dict[str, Any] | None:
    """Normalize a Property.derivation_json payload into a canonical config dict."""
    if not isinstance(raw, dict):
        return None
    if raw.get("enabled") is False:
        return None
    fn_code = str(
        raw.get("functionCode")
        or raw.get("fnCode")
        or raw.get("function_code")
        or raw.get("fn_code")
        or ""
    ).strip()
    if not fn_code:
        return None
    mode = str(raw.get("cacheMode") or raw.get("mode") or raw.get("cache_mode") or "on_demand_cached").strip().lower()
    raw_ttl = raw.get("ttlSeconds")
    if raw_ttl is None:
        raw_ttl = raw.get("ttl_seconds")
    if raw_ttl is None:
        raw_ttl = raw.get("ttlS")
    if raw_ttl is None:
        ttl_seconds = 0 if mode == "live" else DEFAULT_TTL_SECONDS
    else:
        try:
            ttl_seconds = max(0, int(raw_ttl))
        except (TypeError, ValueError):
            ttl_seconds = DEFAULT_TTL_SECONDS
    mapping = raw.get("inputMapping") if isinstance(raw.get("inputMapping"), dict) else raw.get("input_mapping")
    input_mapping = dict(mapping) if isinstance(mapping, dict) else {}
    output_path = raw.get("outputPath") or raw.get("output_path")
    return {
        "functionCode": fn_code,
        "inputMapping": input_mapping,
        "mode": mode,
        "ttlSeconds": ttl_seconds,
        "outputPath": str(output_path).strip() if isinstance(output_path, str) and output_path.strip() else None,
    }


def _extract_row_pk(object_type: ObjectType, row: dict[str, Any]) -> str | None:
    if not isinstance(row, dict):
        return None
    pk_prop = object_type.pk_property or next(
        (p.api_name for p in (object_type.properties or []) if p.is_pk),
        None,
    )
    values_sub = row.get("values") if isinstance(row.get("values"), dict) else {}
    for candidate in (
        row.get("__id__"),
        row.get(pk_prop) if pk_prop else None,
        values_sub.get(pk_prop) if pk_prop else None,
        row.get("id"),
        values_sub.get("id"),
    ):
        if candidate is not None and str(candidate).strip():
            return str(candidate).strip()
    return None


def _row_field(row: dict[str, Any], key: str) -> Any:
    if key in row:
        return row[key]
    values_sub = row.get("values")
    if isinstance(values_sub, dict) and key in values_sub:
        return values_sub[key]
    return None


def _build_function_inputs(
    spec: dict[str, Any],
    snapshot: dict[str, Any],
    row: dict[str, Any],
    object_id: str,
) -> dict[str, Any]:
    values_sub = row.get("values") if isinstance(row.get("values"), dict) else {}
    flat_row = {**values_sub, **{k: v for k, v in row.items() if k != "values"}}
    ctx = {"row": flat_row, "object": flat_row, "id": object_id, **flat_row}

    mapping: dict[str, Any] = spec.get("inputMapping") or {}
    if mapping:
        inputs: dict[str, Any] = {}
        for param_name, source_expr in mapping.items():
            if isinstance(source_expr, str):
                expr = source_expr.strip()
                if expr in ("$id", "__id__", "object_id") and expr not in flat_row:
                    inputs[param_name] = object_id
                elif "{{" in expr:
                    inputs[param_name] = render_template(expr, ctx)
                elif expr.startswith("$."):
                    inputs[param_name] = extract_json_path(ctx, expr)
                elif expr.startswith("const:"):
                    inputs[param_name] = expr[6:]
                elif expr in flat_row:
                    inputs[param_name] = flat_row[expr]
                else:
                    inputs[param_name] = _row_field(row, expr)
            else:
                inputs[param_name] = source_expr
        return inputs

    # Auto-wire inputs from declared function signature when inputMapping is omitted.
    try:
        declared_params, _ = executor.definition_signature(snapshot)
    except Exception:
        declared_params = []
    if not declared_params:
        return {"object_id": object_id}
    auto_inputs: dict[str, Any] = {}
    for param in declared_params:
        pname = str(param.get("name") or "").strip()
        if not pname:
            continue
        if pname in flat_row:
            auto_inputs[pname] = flat_row[pname]
        elif pname in ("object_id", "objectId", "id", "pk"):
            auto_inputs[pname] = object_id
        elif pname in ("row", "object", "record", "payload"):
            auto_inputs[pname] = flat_row
    return auto_inputs


def _compute_input_hash(fn_code: str, fn_version: str, inputs: dict[str, Any]) -> str:
    raw = json.dumps(
        {"fn": fn_code, "ver": fn_version, "inputs": inputs},
        sort_keys=True,
        default=str,
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _normalize_dt(dt: datetime | None, reference: datetime) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None and reference.tzinfo is not None:
        return dt.replace(tzinfo=reference.tzinfo)
    if dt.tzinfo is not None and reference.tzinfo is None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def unpack_cached_value(value_json: Any) -> tuple[Any, str | None]:
    if isinstance(value_json, dict) and value_json.get(_DERIVED_ENVELOPE_MARKER) is True:
        return value_json.get("value"), value_json.get("inputHash")
    return value_json, None


_unpack_cached_value = unpack_cached_value


def _pack_cached_value(value: Any, input_hash: str) -> dict[str, Any]:
    return {_DERIVED_ENVELOPE_MARKER: True, "inputHash": input_hash, "value": value}


def is_shared_cache_eligible(session: AsyncSession, user: CurrentUser) -> bool:
    """Return True only for unrestricted workspace owners (never non-owners, restricted RLS, or previewAs)."""
    from app.common.auth import is_ontology_owner

    if not is_ontology_owner(user):
        return False
    if getattr(user, "is_service_account", False) or getattr(user, "api_scopes", None) is not None:
        return False
    s_info = getattr(session, "info", None) or {}
    if s_info.get("preview_as") or s_info.get("is_preview"):
        return False
    row_filters = getattr(user, "row_filters", None) or {}
    if any(v is not None for v in row_filters.values()):
        return False
    return True


def _check_derived_access(user: CurrentUser) -> None:
    if any(
        user.func.get(page, "none") in ("view", "manage")
        for page in ("object-detail", "qa-workbench", "object-types", "object-search")
    ):
        return
    check_func(user, "object-detail", "view")


async def _resolve_function_bundle(
    session: AsyncSession,
    oid: int,
    fn_refs: set[str],
) -> dict[str, tuple[Function, str, dict[str, Any]]]:
    """Batch-resolve published Functions + latest executable snapshots by code or name."""
    if not fn_refs:
        return {}
    fn_rows = list(
        await session.scalars(
            select(Function).where(
                Function.ontology_id == oid,
                Function.status.in_(("published", "已发布")),
                (Function.code.in_(fn_refs)) | (Function.name.in_(fn_refs)),
            )
        )
    )
    if not fn_rows:
        return {}
    ver_rows = list(
        await session.scalars(
            select(FnVersion)
            .where(FnVersion.function_id.in_([f.id for f in fn_rows]))
            .order_by(*fn_service.version_order())
        )
    )
    latest_by_fn: dict[int, FnVersion] = {}
    for ver in ver_rows:
        latest_by_fn.setdefault(ver.function_id, ver)

    resolved: dict[str, tuple[Function, str, dict[str, Any]]] = {}
    for fn in fn_rows:
        ver_row = latest_by_fn.get(fn.id)
        if ver_row is not None and isinstance(ver_row.snapshot, dict):
            version_str = ver_row.ver
            snapshot = ver_row.snapshot
        else:
            version_str = "draft"
            snapshot = {
                "runtimeMode": "local",
                "name": fn.name,
                "code": fn.code_text,
                "timeoutS": fn.timeout_s,
            }
        bundle = (fn, version_str, snapshot)
        if fn.code in fn_refs:
            resolved[fn.code] = bundle
        if fn.name in fn_refs and fn.name not in resolved:
            resolved[fn.name] = bundle
    return resolved


async def _upsert_cache_row(
    session: AsyncSession,
    *,
    oid: int,
    object_type_code: str,
    object_pk: str,
    property_api: str,
    fn_code: str,
    fn_version: str,
    packed_value: dict[str, Any],
    now: datetime,
    expires_at: datetime | None,
) -> None:
    """Savepoint-wrapped upsert into `public.object_derived_value` so cache writes never poison reads."""
    if not hasattr(session, "begin_nested"):
        return
    try:
        async with session.begin_nested():
            existing = await session.scalar(
                select(ObjectDerivedValue).where(
                    ObjectDerivedValue.ontology_id == oid,
                    ObjectDerivedValue.object_type_code == object_type_code,
                    ObjectDerivedValue.object_pk == object_pk,
                    ObjectDerivedValue.property_api == property_api,
                )
            )
            if existing is None:
                session.add(
                    ObjectDerivedValue(
                        ontology_id=oid,
                        object_type_code=object_type_code,
                        object_pk=object_pk,
                        property_api=property_api,
                        fn_code=fn_code,
                        fn_version=fn_version[:32],
                        value_json=packed_value,
                        computed_at=now,
                        expires_at=expires_at,
                    )
                )
            else:
                existing.fn_code = fn_code
                existing.fn_version = fn_version[:32]
                existing.value_json = packed_value
                existing.computed_at = now
                existing.expires_at = expires_at
            await session.flush()
    except Exception:
        # Read-only DB transactions or transient cache contention must never break derived evaluation.
        return


async def compute_or_load_derived_values(
    session: AsyncSession,
    user: CurrentUser,
    object_type: ObjectType,
    rows: list[dict[str, Any]],
    *,
    force_refresh: bool = False,
    persist_cache: bool = True,
    property_apis: list[str] | None = None,
    errors_out: list[dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Compute or load cached derived property values for `rows` of `object_type`.

    Returns `{object_id: {prop_api: value}}`.
    """
    if not rows:
        return {}

    wanted = {str(p).strip() for p in property_apis if str(p).strip()} if property_apis else None
    derived_specs: list[tuple[Property, dict[str, Any]]] = []
    for prop in object_type.properties or []:
        if wanted is not None and prop.api_name not in wanted:
            continue
        spec = parse_derivation_spec(getattr(prop, "derivation_json", None))
        if spec is not None:
            derived_specs.append((prop, spec))

    if not derived_specs:
        return {}

    oid = require_ontology_id(session)
    indexed_rows: list[tuple[str, dict[str, Any]]] = []
    for row in rows:
        pk = _extract_row_pk(object_type, row)
        if pk is not None:
            indexed_rows.append((pk, row))
    if not indexed_rows:
        return {}

    fn_refs = {spec["functionCode"] for _, spec in derived_specs}
    fn_bundles = await _resolve_function_bundle(session, oid, fn_refs)

    cache_eligible = is_shared_cache_eligible(session, user)
    has_cache_table = False
    if cache_eligible:
        try:
            has_cache_table = await relation_exists(session, "public.object_derived_value")
        except Exception:
            has_cache_table = False

    cached_map: dict[tuple[str, str], ObjectDerivedValue] = {}
    if has_cache_table and cache_eligible and not force_refresh:
        pks = list(dict.fromkeys(pk for pk, _ in indexed_rows))
        prop_names = [prop.api_name for prop, _ in derived_specs]
        existing_rows = list(
            await session.scalars(
                select(ObjectDerivedValue).where(
                    ObjectDerivedValue.ontology_id == oid,
                    ObjectDerivedValue.object_type_code == object_type.code,
                    ObjectDerivedValue.object_pk.in_(pks),
                    ObjectDerivedValue.property_api.in_(prop_names),
                )
            )
        )
        for item in existing_rows:
            cached_map[(item.object_pk, item.property_api)] = item

    now = clock.now()
    results: dict[str, dict[str, Any]] = {pk: {} for pk, _ in indexed_rows}

    for pk, row in indexed_rows:
        for prop, spec in derived_specs:
            bundle = fn_bundles.get(spec["functionCode"])
            if bundle is None:
                if errors_out is not None:
                    errors_out.append({
                        "objectId": pk,
                        "property": prop.api_name,
                        "functionCode": spec["functionCode"],
                        "error": f"未找到已发布的派生函数：{spec['functionCode']}",
                    })
                continue

            fn_obj, fn_version, snapshot = bundle
            fn_inputs = _build_function_inputs(spec, snapshot, row, pk)
            input_hash = _compute_input_hash(fn_obj.code, fn_version, fn_inputs)
            ttl_seconds: int = spec["ttlSeconds"]

            # 1. Check fresh cache hit (only for unrestricted viewers to prevent cross-user RLS cache poisoning)
            if cache_eligible and not force_refresh and ttl_seconds > 0:
                cached_row = cached_map.get((pk, prop.api_name))
                if (
                    cached_row is not None
                    and cached_row.fn_code == fn_obj.code
                    and cached_row.fn_version == fn_version[:32]
                ):
                    computed_dt = _normalize_dt(cached_row.computed_at, now)
                    expires_dt = _normalize_dt(cached_row.expires_at, now)
                    ttl_valid = computed_dt is not None and (computed_dt + timedelta(seconds=ttl_seconds)) > now
                    exp_valid = expires_dt is None or expires_dt > now
                    unpacked_val, cached_hash = unpack_cached_value(cached_row.value_json)
                    hash_valid = cached_hash is None or cached_hash == input_hash
                    if ttl_valid and exp_valid and hash_valid:
                        results[pk][prop.api_name] = unpacked_val
                        continue

            # 2. Cache miss or forced refresh: invoke bound function with current user governance/RLS context
            try:
                raw_out = await executor.invoke_snapshot(
                    snapshot,
                    fn_inputs,
                    ontology_id=oid,
                    code=fn_obj.code,
                    version=fn_version,
                    strict_local=False,
                    session=session,
                    user=user,
                    origin={"kind": "internal", "phase": "derived_property"},
                )
                if isinstance(raw_out, dict) and "output" in raw_out and "agentTrace" in raw_out:
                    raw_out = raw_out["output"]
                if spec["outputPath"]:
                    val = extract_json_path(raw_out, spec["outputPath"])
                else:
                    val = raw_out
                results[pk][prop.api_name] = val

                if (
                    has_cache_table
                    and cache_eligible
                    and persist_cache
                    and (ttl_seconds > 0 or spec["mode"] == "materialized")
                ):
                    expires_at = now + timedelta(seconds=ttl_seconds) if ttl_seconds > 0 else None
                    await _upsert_cache_row(
                        session,
                        oid=oid,
                        object_type_code=object_type.code,
                        object_pk=pk,
                        property_api=prop.api_name,
                        fn_code=fn_obj.code,
                        fn_version=fn_version,
                        packed_value=_pack_cached_value(val, input_hash),
                        now=now,
                        expires_at=expires_at,
                    )
            except Exception as err:
                err_msg = err.message if isinstance(err, AppError) else str(err)
                if errors_out is not None:
                    errors_out.append({
                        "objectId": pk,
                        "property": prop.api_name,
                        "functionCode": fn_obj.code,
                        "error": err_msg[:240],
                    })

    return results


async def _load_object_type(session: AsyncSession, oid: int, obj_code: str) -> ObjectType:
    row = await session.scalar(
        select(ObjectType).where(
            ObjectType.ontology_id == oid,
            (ObjectType.code == obj_code) | (ObjectType.api_name == obj_code),
        )
    )
    if row is None:
        raise NotFound(f"对象类型不存在：{obj_code}")
    return row


async def refresh_derived_properties_for_type(
    session: AsyncSession,
    user: CurrentUser,
    obj_code: str,
    *,
    object_ids: list[str] | None = None,
    limit: int = 50,
    property_apis: list[str] | None = None,
    persist_cache: bool = True,
) -> dict[str, Any]:
    """Recompute and persist cached derived property values for given objectIds or Top-N rows."""
    from app.modules.functions.ontology_sdk import OntologySdk

    _check_derived_access(user)
    oid = require_ontology_id(session)
    obj_type = await _load_object_type(session, oid, obj_code)
    capped = max(1, min(int(limit or 50), MAX_REFRESH_LIMIT))

    sdk = OntologySdk(session, user, max_queries=max(24, capped + 8), max_rows=MAX_REFRESH_LIMIT)
    rows: list[dict[str, Any]] = []
    if object_ids:
        for raw_id in object_ids[:capped]:
            obj_id = str(raw_id or "").strip()
            if not obj_id:
                continue
            item = await sdk.get_object(obj_type.code, obj_id)
            if item is not None:
                rows.append(item)
    else:
        rows = await sdk.query_objects(obj_type.code, limit=capped)

    derived_props = [
        p.api_name
        for p in (obj_type.properties or [])
        if parse_derivation_spec(getattr(p, "derivation_json", None)) is not None
        and (not property_apis or p.api_name in property_apis)
    ]
    errors: list[dict[str, Any]] = []
    values = await compute_or_load_derived_values(
        session,
        user,
        obj_type,
        rows,
        force_refresh=True,
        persist_cache=persist_cache,
        property_apis=property_apis,
        errors_out=errors,
    )
    return {
        "objectType": obj_type.code,
        "derivedProperties": derived_props,
        "processedObjects": len(rows),
        "values": values,
        "errors": errors,
        "refreshedAt": clock.now().isoformat(),
    }


async def get_object_derived_properties(
    session: AsyncSession,
    user: CurrentUser,
    obj_code: str,
    object_id: str,
    *,
    force_refresh: bool = False,
    persist_cache: bool = False,
    property_apis: list[str] | None = None,
) -> dict[str, Any]:
    """Read (or compute on cache miss without DB writes by default) derived property values for a single object instance."""
    from app.modules.functions.ontology_sdk import OntologySdk

    _check_derived_access(user)
    oid = require_ontology_id(session)
    obj_type = await _load_object_type(session, oid, obj_code)
    sdk = OntologySdk(session, user)
    row = await sdk.get_object(obj_type.code, object_id)
    if row is None:
        raise NotFound(f"对象实例不存在：{obj_type.code}/{object_id}")

    derived_props = [
        p.api_name
        for p in (obj_type.properties or [])
        if parse_derivation_spec(getattr(p, "derivation_json", None)) is not None
        and (not property_apis or p.api_name in property_apis)
    ]
    errors: list[dict[str, Any]] = []
    values_map = await compute_or_load_derived_values(
        session,
        user,
        obj_type,
        [row],
        force_refresh=force_refresh,
        persist_cache=persist_cache,
        property_apis=property_apis,
        errors_out=errors,
    )
    pk = _extract_row_pk(obj_type, row) or str(object_id)
    return {
        "objectType": obj_type.code,
        "objectId": pk,
        "derivedProperties": derived_props,
        "values": values_map.get(pk, {}),
        "errors": errors,
    }

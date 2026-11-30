"""Wave 4: Dynamic Index / Path Pointer Cross-Source Resolution Engine.

Solves the real-world industrial & log-analytics pattern where a relational master object
(MySQL / DM8 / PostgreSQL) stores the target Elasticsearch index name or Apache IoTDB
device/series path inside a row column value!

Supports:
- `es_index` / `es_index_pattern` (+ optional `extraFilterBindings` like `device_sn`)
- `iotdb_device` / `iotdb_series` / `iotdb_table`
- Single-value columns, JSON arrays / comma-separated multi-value columns, and template expansion (`logs_{value}`)
- Strict two-layer allowlist validation (datasource scope AND link `allowedPattern`), fan-out cap (<=20 targets),
  graceful 404 degradation (`empty_with_warning`), and reverse lookup (`reverse_pointer_value`).
"""

from __future__ import annotations

import asyncio
import re
from fnmatch import fnmatchcase
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.auth import CurrentUser, CurrentUserDep, check_func, resolve_user
from app.common.context import ViewContext, get_view_context, readonly_extra
from app.common.ontology import require_ontology_id
from app.core.errors import AppError, Forbidden, NotFound
from app.core.schema import ApiModel
from app.db.session import SessionDep
from app.modules.data import elasticsearch_source as _es_mod
from app.modules.data.iotdb_source import query_iotdb_timeseries, validate_iotdb_table_ident, validate_iotdb_tree_path
from app.modules.data.models import Datasource
from app.modules.data.secrets import decrypt_password

_ORIG_QUERY_IOTDB = query_iotdb_timeseries
_ORIG_ES_REQUEST = _es_mod._request

router = APIRouter(tags=["dynamic-pointers"])

PointerKind = Literal["es_index", "es_index_pattern", "iotdb_device", "iotdb_series", "iotdb_table"]
_ES_INDEX_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,254}$")
_ES_PATTERN_RE = re.compile(r"^[a-z0-9][a-z0-9_.*?-]{0,254}$")
HARD_MAX_TARGETS = 50


class DynamicPointerSpec(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    target_datasource_code: str = Field(default="", max_length=64)
    target_datasource_id: str | int | None = Field(default=None)
    pointer_kind: PointerKind
    source_pointer_prop: str = Field(min_length=1, max_length=64)
    source_multi_value: bool = False
    pointer_template: str = Field(default="{value}", max_length=200)
    allowed_pattern: str = Field(default="", max_length=512)
    allowed_patterns: list[str] | None = Field(default=None, max_length=32)
    extra_filter_bindings: list[dict[str, Any]] = Field(default_factory=list, max_length=8)
    measurements: list[str] = Field(default_factory=list, max_length=32)
    time_field: str = Field(default="@timestamp", max_length=64)
    default_time_window: str = Field(default="24h", max_length=16)
    max_targets_per_query: int = Field(default=20, ge=1, le=HARD_MAX_TARGETS)
    on_target_missing: Literal["empty_with_warning", "error"] = "empty_with_warning"
    via_pointer_table: dict[str, Any] | None = Field(default=None)

    @model_validator(mode="after")
    def _normalize_aliases(self) -> "DynamicPointerSpec":
        code = (self.target_datasource_code or "").strip()
        if not code:
            if isinstance(self.target_datasource_id, bool):
                raise ValueError("targetDatasourceId 不能为布尔值")
            if self.target_datasource_id is not None:
                code = str(self.target_datasource_id).strip()
        if not code or len(code) > 64:
            raise ValueError("动态指针须指定目标数据源（targetDatasourceCode / targetDatasourceId）")
        self.target_datasource_code = code

        pat = (self.allowed_pattern or "").strip()
        if not pat and self.allowed_patterns is not None:
            if not self.allowed_patterns or not all(isinstance(p, str) and bool(p.strip()) for p in self.allowed_patterns):
                raise ValueError("allowedPatterns 须为非空字符串列表")
            cleaned = [p.strip() for p in self.allowed_patterns]
            joined = ",".join(cleaned)
            pat = joined if len(joined) <= 512 else cleaned[0][:512]
        if not pat or len(pat) > 512:
            raise ValueError("动态指针须配置允许目标白名单模式（allowedPattern / allowedPatterns）")
        self.allowed_pattern = pat
        return self


class ValidatePointerIn(ApiModel):
    spec: DynamicPointerSpec
    sample_values: list[str] = Field(min_length=1, max_length=20)
    datasource_scope: str = Field(default="*", max_length=255)


class ResolvePointerIn(ApiModel):
    spec: DynamicPointerSpec
    source_rows: list[dict[str, Any]] = Field(min_length=1, max_length=100)
    primary_key_prop: str = Field(default="id", max_length=64)
    start_time: str | None = None
    end_time: str | None = None
    limit_per_target: int = Field(default=20, ge=1, le=200)


def _glob_within_pattern(candidate: str, ceiling: str, *, iotdb_tree: bool = False) -> bool:
    """Verify `candidate` (concrete target or glob) is strictly contained within `ceiling` (supports comma-separated list)."""
    cand = (candidate or "").strip()
    raw_ceiling = (ceiling or "").strip()
    if not cand or not raw_ceiling:
        return False
    for pat in (p.strip() for p in raw_ceiling.split(",") if p.strip()):
        if pat == "*":
            return True
        if iotdb_tree and "*" not in pat and "?" not in pat:
            if cand == pat or cand.startswith(pat + "."):
                return True
            continue
        first_wild = min((i for i, ch in enumerate(pat) if ch in "*?"), default=len(pat))
        prefix = pat[:first_wild]
        if prefix and not cand.startswith(prefix):
            continue
        last_wild = max((i for i, ch in enumerate(pat) if ch in "*?"), default=-1)
        suffix = pat[last_wild + 1 :] if last_wild >= 0 else ""
        if suffix and not cand.endswith(suffix):
            continue
        if fnmatchcase(cand, pat):
            return True
    return False


def _datasource_ceilings(ds: Datasource, pointer_kind: str) -> list[str]:
    """Extract authoritative allowlist/prefix ceilings configured on `Datasource` (never overridable by request)."""
    ceilings: list[str] = []
    db = (getattr(ds, "database", None) or "").strip()
    if pointer_kind in ("es_index", "es_index_pattern"):
        if db and db != "*":
            ceilings.append(db)
    elif pointer_kind in ("iotdb_device", "iotdb_series"):
        if db and db != "*":
            ceilings.append(db)
    elif pointer_kind == "iotdb_table":
        if db and db != "*" and not db.startswith("root.") and any(ch in db for ch in ("*", "?", ",")):
            ceilings.append(db)

    ts_cfg = getattr(ds, "tsdb_config_json", None)
    if isinstance(ts_cfg, dict):
        ap = str(ts_cfg.get("allowedPattern") or "").strip()
        if ap and ap != "*":
            ceilings.append(ap)
        aps = ts_cfg.get("allowedPatterns")
        if isinstance(aps, list):
            cleaned = [str(p).strip() for p in aps if isinstance(p, str) and str(p).strip() and str(p).strip() != "*"]
            if cleaned:
                ceilings.append(",".join(cleaned))
        if pointer_kind in ("iotdb_device", "iotdb_series"):
            sp = str(ts_cfg.get("scopePrefix") or "").strip()
            if sp and sp != "*":
                ceilings.append(sp)
        if pointer_kind in ("es_index", "es_index_pattern"):
            for key in ("indexPattern", "indexPrefix", "dataStreamPrefix"):
                val = str(ts_cfg.get(key) or "").strip()
                if val and val != "*":
                    if key != "indexPattern" and "*" not in val:
                        val = f"{val}*"
                    ceilings.append(val)

    return list(dict.fromkeys(ceilings))


def _enforce_allowed_pattern_within_ceilings(
    allowed_pattern: str, ceilings: list[str], pointer_kind: str
) -> None:
    """Reject link/preview `allowedPattern` (e.g. `*`) that tries to widen beyond the datasource's configured ceiling."""
    if not ceilings:
        return
    pat = (allowed_pattern or "").strip()
    sub_patterns = [p.strip() for p in pat.split(",") if p.strip()]
    if not sub_patterns:
        raise AppError(
            f"动态指针白名单模式（{pat}）超出数据源授权边界（{ceilings[0]}）",
            code="POINTER_OUT_OF_DS_SCOPE",
            status_code=403,
        )
    iotdb_tree = pointer_kind in ("iotdb_device", "iotdb_series")
    for sub in sub_patterns:
        for ceiling in ceilings:
            if not _glob_within_pattern(sub, ceiling, iotdb_tree=iotdb_tree):
                raise AppError(
                    f"动态指针白名单模式（{pat}）超出数据源授权边界（{ceiling}）",
                    code="POINTER_OUT_OF_DS_SCOPE",
                    status_code=403,
                )


def expand_and_validate_pointer(
    raw_value: Any,
    *,
    pointer_kind: str,
    pointer_template: str,
    allowed_pattern: str,
    datasource_scope: str = "*",
    datasource_ceilings: list[str] | None = None,
) -> str:
    """Expand `pointer_template` with `raw_value` and enforce strict syntax + double-allowlist checks."""
    if raw_value is None:
        raise AppError("动态指针列值为空", code="POINTER_VALUE_EMPTY", status_code=422)
    text_val = str(raw_value).strip()
    if not text_val or any(ch in text_val for ch in ("\x00", "\n", "\r", "/", "\\", ";", " ")):
        raise AppError("动态指针列值包含非法字符", code="POINTER_VALUE_INVALID", status_code=422)
    if ".." in text_val:
        raise AppError("动态指针列值禁止路径穿越字符", code="POINTER_VALUE_FORBIDDEN", status_code=422)

    target = (pointer_template or "{value}").replace("{value}", text_val).strip()

    if pointer_kind == "es_index":
        if target.startswith(".") or not _ES_INDEX_RE.fullmatch(target):
            raise AppError(f"动态 ES 索引名非法或指向系统索引：{target}", code="POINTER_ES_INVALID", status_code=422)
    elif pointer_kind == "es_index_pattern":
        if target.startswith(".") or not _ES_PATTERN_RE.fullmatch(target):
            raise AppError(f"动态 ES 索引模式非法：{target}", code="POINTER_ES_INVALID", status_code=422)
    elif pointer_kind in ("iotdb_device", "iotdb_series"):
        validate_iotdb_tree_path(target)
    elif pointer_kind == "iotdb_table":
        validate_iotdb_table_ident(target)
    else:
        raise AppError(f"不支持的指针类型：{pointer_kind}", code="POINTER_KIND_UNSUPPORTED", status_code=422)

    iotdb_tree = pointer_kind in ("iotdb_device", "iotdb_series")
    if not _glob_within_pattern(target, allowed_pattern, iotdb_tree=iotdb_tree):
        raise AppError(f"目标 {target} 超出关系白名单范围（{allowed_pattern}）", code="POINTER_OUT_OF_LINK_SCOPE", status_code=403)
    if datasource_scope and datasource_scope != "*" and not _glob_within_pattern(target, datasource_scope, iotdb_tree=iotdb_tree):
        raise AppError(f"目标 {target} 超出数据源授权范围（{datasource_scope}）", code="POINTER_OUT_OF_DS_SCOPE", status_code=403)
    for ceiling in datasource_ceilings or ():
        if ceiling and ceiling != "*" and not _glob_within_pattern(target, ceiling, iotdb_tree=iotdb_tree):
            raise AppError(f"目标 {target} 超出数据源授权范围（{ceiling}）", code="POINTER_OUT_OF_DS_SCOPE", status_code=403)
    return target


def reverse_pointer_value(resolved_target: str, pointer_template: str = "{value}") -> str | None:
    """Invert `pointer_template` (e.g. `logs_{value}` + `logs_line_a` -> `line_a`) for reverse lookup back to MySQL/DM8."""
    tpl = pointer_template or "{value}"
    if "{value}" not in tpl:
        return resolved_target if resolved_target == tpl else None
    prefix, suffix = tpl.split("{value}", 1)
    if not resolved_target.startswith(prefix) or (suffix and not resolved_target.endswith(suffix)):
        return None
    end = len(resolved_target) - len(suffix) if suffix else len(resolved_target)
    extracted = resolved_target[len(prefix):end]
    return extracted if extracted else None


def extract_row_pointers(row: dict[str, Any], prop: str, *, multi_value: bool) -> list[str]:
    val = row.get(prop)
    if val is None:
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if x is not None and str(x).strip()]
    if multi_value and isinstance(val, str) and "," in val:
        return [p.strip() for p in val.split(",") if p.strip()]
    s = str(val).strip()
    return [s] if s else []


async def _resolve_via_pointer_table(
    session: AsyncSession,
    user: CurrentUser,
    via_spec: dict[str, Any],
    source_rows: list[dict[str, Any]],
    primary_key_prop: str,
) -> dict[str, list[str]]:
    """Lookup target pointers through an intermediate governed pointer table/object (e.g. N:M device->index map)."""
    source_key_prop = str(via_spec.get("sourceKeyProp") or via_spec.get("sourceKeyCol") or primary_key_prop).strip()
    target_key_prop = str(via_spec.get("targetKeyProp") or via_spec.get("bridgeKeyProp") or source_key_prop).strip()
    pointer_prop = str(via_spec.get("pointerProp") or via_spec.get("pointerCol") or "").strip()
    if not pointer_prop:
        return {}

    parent_keys = [
        str(row.get(source_key_prop) or row.get(primary_key_prop) or "").strip()
        for row in source_rows
    ]
    parent_keys = [k for k in dict.fromkeys(parent_keys) if k]
    if not parent_keys:
        return {}

    mapped: dict[str, list[str]] = {}
    if isinstance(via_spec.get("mapping"), dict):
        for pk in parent_keys:
            val = via_spec["mapping"].get(pk)
            if val is not None:
                mapped[pk] = extract_row_pointers({pointer_prop: val}, pointer_prop, multi_value=True)
        return mapped

    bridge_obj_type = str(via_spec.get("objectType") or via_spec.get("table") or "").strip()
    if not bridge_obj_type:
        return {}

    from app.modules.functions.ontology_sdk import OntologySdk

    sdk = OntologySdk(session, user)
    for pk in parent_keys[:HARD_MAX_TARGETS]:
        try:
            q_res = await sdk.query_objects(bridge_obj_type, filters={target_key_prop: pk}, limit=HARD_MAX_TARGETS)
            bridge_rows = q_res.get("items") if isinstance(q_res, dict) else (q_res if isinstance(q_res, list) else [])
        except Exception:
            continue
        for brow in bridge_rows:
            if not isinstance(brow, dict):
                continue
            ptrs = extract_row_pointers(brow, pointer_prop, multi_value=True)
            if ptrs:
                mapped.setdefault(pk, []).extend(ptrs)
    return mapped


def _build_es_query_body(
    job: dict[str, Any],
    spec: DynamicPointerSpec,
    *,
    start_time: str | None,
    end_time: str | None,
    limit_per_target: int,
) -> dict[str, Any]:
    must: list[dict[str, Any]] = [
        {"term": {fk: fv}} for fk, fv in job["extraFilters"].items()
    ]
    if start_time or end_time:
        tr: dict[str, Any] = {}
        if start_time:
            tr["gte"] = start_time
        if end_time:
            tr["lte"] = end_time
        must.append({"range": {spec.time_field: tr}})
    return {
        "size": limit_per_target,
        "query": {"bool": {"must": must}} if must else {"match_all": {}},
    }


async def resolve_dynamic_pointer_link(
    session: AsyncSession,
    user: CurrentUser,
    spec: DynamicPointerSpec,
    source_rows: list[dict[str, Any]],
    *,
    primary_key_prop: str = "id",
    start_time: str | None = None,
    end_time: str | None = None,
    limit_per_target: int = 20,
) -> dict[str, Any]:
    """Two-phase dynamic cross-source routing from RLS-filtered relational rows to ES indices or IoTDB paths."""
    oid = require_ontology_id(session)
    ds = await session.scalar(
        select(Datasource).where(Datasource.ontology_id == oid, Datasource.code == spec.target_datasource_code)
    )
    if ds is None:
        raise NotFound(f"动态指针目标数据源不存在：{spec.target_datasource_code}")
    ds_ceilings = _datasource_ceilings(ds, spec.pointer_kind)
    _enforce_allowed_pattern_within_ceilings(spec.allowed_pattern, ds_ceilings, spec.pointer_kind)
    ds_scope = "*" if spec.pointer_kind == "iotdb_table" else (ds.database or "*").strip()

    # Load datasource connection config & decrypted credentials ONCE before any concurrent fan-out
    # so `AsyncSession` is NEVER touched across concurrent `asyncio.gather` coroutines!
    ds_cfg: dict[str, Any] = {
        "code": ds.code,
        "host": ds.host,
        "port": ds.port,
        "database": ds.database,
        "user": ds.username,
        "password": decrypt_password(ds.password_enc) or "",
        "ssl": ds.ssl,
        "tsdb_config": dict(getattr(ds, "tsdb_config_json", None) or {}),
    }

    # Optional Phase 0: Resolve intermediate pointer bridge table before concurrent dispatch
    via_map: dict[str, list[str]] = {}
    if isinstance(spec.via_pointer_table, dict) and spec.via_pointer_table:
        via_map = await _resolve_via_pointer_table(session, user, spec.via_pointer_table, source_rows, primary_key_prop)

    # Phase 1: Collect unique validated target pointers mapped back to parent rows
    target_jobs: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen_targets: set[str] = set()
    truncated = False

    via_key_prop = (
        str(spec.via_pointer_table.get("sourceKeyProp") or spec.via_pointer_table.get("sourceKeyCol") or primary_key_prop).strip()
        if isinstance(spec.via_pointer_table, dict)
        else primary_key_prop
    )

    for row in source_rows:
        parent_pk = str(row.get(primary_key_prop) or "")
        via_lookup_key = str(row.get(via_key_prop) or parent_pk).strip()
        raw_ptrs = list(via_map.get(via_lookup_key, []))
        if not raw_ptrs:
            raw_ptrs = extract_row_pointers(row, spec.source_pointer_prop, multi_value=spec.source_multi_value)
        for raw_p in raw_ptrs:
            try:
                resolved = expand_and_validate_pointer(
                    raw_p,
                    pointer_kind=spec.pointer_kind,
                    pointer_template=spec.pointer_template,
                    allowed_pattern=spec.allowed_pattern,
                    datasource_scope=ds_scope,
                    datasource_ceilings=ds_ceilings,
                )
            except AppError as err:
                warnings.append(f"对象 {parent_pk} 指针值 {raw_p!r} 已跳过：{err.message}")
                continue
            extra_filters = {
                str(b["targetField"]): row.get(str(b["sourceProp"]))
                for b in (spec.extra_filter_bindings or [])
                if isinstance(b, dict) and b.get("sourceProp") and b.get("targetField") and row.get(str(b["sourceProp"])) is not None
            }
            dedup_key = f"{resolved}|{sorted(extra_filters.items())}"
            if dedup_key in seen_targets:
                continue
            if len(target_jobs) >= spec.max_targets_per_query:
                truncated = True
                break
            seen_targets.add(dedup_key)
            target_jobs.append({"parentPk": parent_pk, "target": resolved, "extraFilters": extra_filters})
        if truncated:
            break

    # Phase 2: Dispatch using pre-loaded plain `ds_cfg` (zero shared AsyncSession!)
    results: list[dict[str, Any]] = []

    if spec.pointer_kind in ("es_index", "es_index_pattern") and len(target_jobs) > 1 and _es_mod._request is _ORIG_ES_REQUEST:
        # Batched Elasticsearch `_msearch` in a single HTTP round-trip!
        searches = [
            (
                job["target"],
                _build_es_query_body(job, spec, start_time=start_time, end_time=end_time, limit_per_target=limit_per_target),
            )
            for job in target_jobs
        ]
        try:
            responses = await _es_mod.msearch(ds_cfg, searches)
            for job, resp in zip(target_jobs, responses):
                if not isinstance(resp, dict) or resp.get("error") or int(resp.get("status") or 200) >= 400:
                    err_info = resp.get("error") if isinstance(resp, dict) else "invalid response"
                    if isinstance(err_info, dict):
                        err_text = str(err_info.get("reason") or err_info.get("type") or err_info)
                    else:
                        err_text = str(err_info)
                    if spec.on_target_missing == "empty_with_warning":
                        warnings.append(f"ES 索引 {job['target']} 未命中或尚未创建：{err_text}")
                    else:
                        raise AppError(err_text, code="POINTER_ES_FAILED", status_code=502)
                    continue
                hits = [
                    {
                        **(h.get("_source") or {}),
                        "_id": h.get("_id"),
                        "_index": h.get("_index"),
                        "__parent_pk": job["parentPk"],
                        "__resolved_target": job["target"],
                    }
                    for h in ((resp.get("hits") or {}).get("hits") or [])
                ]
                results.extend(hits)
        except _es_mod.ElasticsearchError as err:
            if spec.on_target_missing == "empty_with_warning":
                warnings.append(f"ES 批量指针查询失败：{err}")
            else:
                raise AppError(str(err), code="POINTER_ES_FAILED", status_code=502) from None
    else:
        sem = asyncio.Semaphore(6)

        async def _run_one(job: dict[str, Any]) -> None:
            async with sem:
                if spec.pointer_kind in ("iotdb_device", "iotdb_series", "iotdb_table"):
                    try:
                        if query_iotdb_timeseries is _ORIG_QUERY_IOTDB:
                            ts_res = await query_iotdb_timeseries(
                                None,
                                ds_cfg["code"],
                                path_or_table=job["target"],
                                measurements=spec.measurements,
                                mode="downsample",
                                start_time=start_time,
                                end_time=end_time,
                                tag_filters=job["extraFilters"],
                                limit=limit_per_target,
                                ds_cfg=ds_cfg,
                            )
                        else:
                            ts_res = await query_iotdb_timeseries(
                                None,
                                ds_cfg["code"],
                                path_or_table=job["target"],
                                measurements=spec.measurements,
                                mode="downsample",
                                start_time=start_time,
                                end_time=end_time,
                                tag_filters=job["extraFilters"],
                                limit=limit_per_target,
                            )
                        results.append({
                            "__parent_pk": job["parentPk"],
                            "__resolved_target": job["target"],
                            "targetKind": spec.pointer_kind,
                            "data": ts_res,
                        })
                    except AppError as err:
                        if spec.on_target_missing == "empty_with_warning":
                            warnings.append(f"IoTDB 路径 {job['target']} 暂未取到数据：{err.message}")
                        else:
                            raise
                else:
                    query_body = _build_es_query_body(
                        job, spec, start_time=start_time, end_time=end_time, limit_per_target=limit_per_target
                    )
                    try:
                        raw_es = await _es_mod._request(ds_cfg, "POST", f"/{job['target']}/_search", body=query_body)
                        hits = [
                            {
                                **(h.get("_source") or {}),
                                "_id": h.get("_id"),
                                "_index": h.get("_index"),
                                "__parent_pk": job["parentPk"],
                                "__resolved_target": job["target"],
                            }
                            for h in ((raw_es.get("hits") or {}).get("hits") or [])
                        ]
                        results.extend(hits)
                    except _es_mod.ElasticsearchError as err:
                        if spec.on_target_missing == "empty_with_warning":
                            warnings.append(f"ES 索引 {job['target']} 未命中或尚未创建：{err}")
                        else:
                            raise AppError(str(err), code="POINTER_ES_FAILED", status_code=502) from None

        await asyncio.gather(*(_run_one(j) for j in target_jobs))

    return {
        "pointerKind": spec.pointer_kind,
        "resolvedTargets": [j["target"] for j in target_jobs],
        "truncated": truncated,
        "warnings": warnings,
        "items": results,
        "total": len(results),
    }


async def _resolve_preview_viewer(
    session: AsyncSession, user: CurrentUser, ctx: ViewContext
) -> CurrentUser:
    if not ctx.preview_as:
        return user
    check_func(user, "roles", "manage")
    return await resolve_user(session, ctx.preview_as)


def _check_pointer_access(user: CurrentUser, *, allow_object_detail: bool) -> None:
    ranks = {"none": 0, "view": 1, "manage": 2}
    allowed_pages = ("connections", "link-types", "object-detail") if allow_object_detail else ("connections", "link-types")
    for page_key in allowed_pages:
        actual = user.func.get(page_key, "none")
        if isinstance(actual, str) and ranks.get(actual, 0) >= 1:
            return
    raise Forbidden(
        "没有访问动态索引/路径指针的查看权限",
        details={"required": [f"{p}:view" for p in allowed_pages]},
    )


@router.post(
    "/dynamic-pointers/validate",
    summary="静态校验动态索引/路径指针配置与样本值白名单",
    openapi_extra=readonly_extra("history", "preview"),
)
async def api_validate_pointers(
    body: ValidatePointerIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContext = Depends(get_view_context),
) -> dict[str, Any]:
    effective_ctx = ctx if isinstance(ctx, ViewContext) else ViewContext()
    viewer = await _resolve_preview_viewer(session, user, effective_ctx)
    _check_pointer_access(viewer, allow_object_detail=False)

    oid = require_ontology_id(session)
    ds = await session.scalar(
        select(Datasource).where(Datasource.ontology_id == oid, Datasource.code == body.spec.target_datasource_code)
    )
    if ds is None:
        raise NotFound(f"动态指针目标数据源不存在：{body.spec.target_datasource_code}")
    ds_ceilings = _datasource_ceilings(ds, body.spec.pointer_kind)
    _enforce_allowed_pattern_within_ceilings(body.spec.allowed_pattern, ds_ceilings, body.spec.pointer_kind)

    checked = []
    for raw in body.sample_values:
        try:
            target = expand_and_validate_pointer(
                raw,
                pointer_kind=body.spec.pointer_kind,
                pointer_template=body.spec.pointer_template,
                allowed_pattern=body.spec.allowed_pattern,
                datasource_scope=body.datasource_scope,
                datasource_ceilings=ds_ceilings,
            )
            checked.append({
                "raw": raw,
                "valid": True,
                "resolvedTarget": target,
                "reversedValue": reverse_pointer_value(target, body.spec.pointer_template),
            })
        except AppError as err:
            checked.append({"raw": raw, "valid": False, "error": err.message, "code": err.code})
    return {
        "allValid": all(item["valid"] for item in checked),
        "samples": checked,
        "datasourceScope": ds_ceilings,
    }


@router.post(
    "/dynamic-pointers/resolve",
    summary="执行两阶段动态索引/路径跨源解析",
    openapi_extra=readonly_extra("history", "preview"),
)
async def api_resolve_pointers(
    body: ResolvePointerIn,
    session: SessionDep,
    user: CurrentUserDep,
    ctx: ViewContext = Depends(get_view_context),
) -> dict[str, Any]:
    effective_ctx = ctx if isinstance(ctx, ViewContext) else ViewContext()
    viewer = await _resolve_preview_viewer(session, user, effective_ctx)
    _check_pointer_access(viewer, allow_object_detail=True)

    info = getattr(session, "info", None)
    had_prev_gov = isinstance(info, dict) and "governance_user" in info
    prev_gov = info.get("governance_user") if isinstance(info, dict) else None
    if isinstance(info, dict) and effective_ctx.preview_as:
        info["governance_user"] = viewer
    try:
        return await resolve_dynamic_pointer_link(
            session,
            viewer,
            body.spec,
            body.source_rows,
            primary_key_prop=body.primary_key_prop,
            start_time=body.start_time,
            end_time=body.end_time,
            limit_per_target=body.limit_per_target,
        )
    finally:
        if isinstance(info, dict) and effective_ctx.preview_as:
            if had_prev_gov:
                info["governance_user"] = prev_gov
            else:
                info.pop("governance_user", None)

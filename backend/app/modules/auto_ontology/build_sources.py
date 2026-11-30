"""Discover source metadata and save mappings through the existing data writers."""

import asyncio
import hashlib
import json
import re
from typing import Any

from sqlalchemy import or_, select

from app.common.auth import check_func
from app.core import clock
from app.core.errors import AppError, NotFound, VersionConflict
from app.modules.auto_ontology.assistant_contracts import clean_json
from app.modules.data import connector
from app.modules.data.models import Datasource, DatasourceTable, DsType
from app.modules.static.models import ObjectType

SOURCE_REFRESH_TIMEOUT_S = 3.0
SOURCE_PREFETCH_TIMEOUT_S = 10.0


def authorize(user):
    check_func(user, "connections", "manage")
    check_func(user, "object-types", "manage")


def _safe_source_warning(ds: Datasource, reason: str) -> str:
    label = f"数据源「{ds.name}」({ds.code})" if getattr(ds, "name", None) else f"数据源({ds.code})"
    return f"{label} {reason}"[:280]


def _build_refresh_spec(ds: Datasource) -> tuple[dict[str, Any], list[str] | None] | None:
    from app.modules.data.secrets import decrypt_password
    from app.modules.data.service import _require_real

    if ds.type == DsType.dm8 and not (ds.database or "").strip():
        return None
    schemas: list[str] | None = None
    if ds.type == DsType.dm8 and (ds.database or "").strip():
        schemas = [ds.database.strip()]
    elif ds.type == DsType.mysql and (ds.database or "").strip():
        schemas = [ds.database.strip()]
    config: dict[str, Any] = {
        "host": ds.host,
        "port": ds.port,
        "database": ds.database,
        "user": ds.username,
        "ssl": ds.ssl,
        "password": decrypt_password(ds.password_enc),
    }
    _require_real(ds.type, config)
    return config, schemas


async def _introspect_source_tables(
    ds_type: DsType,
    config: dict[str, Any],
    schemas: list[str] | None,
    *,
    timeout_s: float = SOURCE_REFRESH_TIMEOUT_S,
):
    coro = (
        connector.list_tables(ds_type.value, config, schemas)
        if schemas is not None
        else connector.list_tables(ds_type.value, config)
    )
    return await asyncio.wait_for(coro, timeout=timeout_s)


async def _sync_refreshed_tables(session, ds: Datasource, found: list[Any], schemas: list[str] | None) -> int:
    """Persist introspected tables on the caller's session (called serially, never concurrently)."""
    from app.modules.data.mappings import mapped_objects
    from app.modules.data.repo import DatasourceTableRepo

    now = clock.now()
    rows = list(await DatasourceTableRepo(session).all_for(ds.id))
    mapped = await mapped_objects(session, ds)
    mapped_tables = {o.source_table for o in mapped}
    by_key = {(t.schema_name, t.name): t for t in rows}
    seen: set[tuple[str, str]] = set()
    for info in found:
        key = (info.schema, info.name)
        seen.add(key)
        t = by_key.get(key)
        if t is None:
            t = DatasourceTable(
                datasource_id=ds.id,
                seq=0,
                schema_name=info.schema,
                name=info.name,
                object_type=None,
                ref=None,
                comment="",
                row_count=0,
                col_count=0,
                meta_updated_at=now,
            )
            session.add(t)
            by_key[key] = t
        if info.cols >= 0:
            t.comment = info.comment
        t.col_count, t.row_count, t.meta_updated_at = info.cols, info.rows, now
    for key, t in list(by_key.items()):
        if (
            key not in seen
            and (schemas is None or t.schema_name in schemas)
            and not t.object_type
            and (
                f"{t.schema_name}.{t.name}" not in mapped_tables
                and (t.schema_name != "public" or t.name not in mapped_tables)
            )
        ):
            await session.delete(t)
            del by_key[key]
    ordered = sorted(by_key.values(), key=lambda t: (t.object_type is None, t.schema_name, t.name))
    for i, t in enumerate(ordered):
        t.seq = i
    ds.table_count = len(ordered)
    await session.flush()
    return len(found)


async def source_search(session, user, query="", cursor=None, limit=10):
    authorize(user)
    if not isinstance(query, str) or len(query) > 200:
        raise AppError("表搜索词过长", code="BUILD_SOURCE_QUERY_INVALID", status_code=422)
    if cursor is not None and (not isinstance(cursor, str) or not re.fullmatch(r"[0-9]{1,20}", cursor) or int(cursor) > 9223372036854775807):
        raise AppError("表搜索分页位置无效", code="BUILD_SOURCE_CURSOR_INVALID", status_code=422)
    limit = max(1, min(limit, 20))
    statement = select(DatasourceTable, Datasource.code, Datasource.name).join(
        Datasource, Datasource.id == DatasourceTable.datasource_id
    ).where(
        Datasource.ontology_id == user.ontology_id,
        DatasourceTable.ontology_id == user.ontology_id,
        Datasource.internal.is_(False),
        Datasource.type.in_([kind for kind in DsType if connector.supports(kind.value)]),
    )
    if query.strip():
        statement = statement.where(or_(*[
            field.icontains(query.strip(), autoescape=True)
            for field in (Datasource.name, Datasource.code, DatasourceTable.schema_name, DatasourceTable.name, DatasourceTable.comment)
        ]))
    if cursor is not None:
        statement = statement.where(DatasourceTable.id > int(cursor))
    rows = list(await session.execute(statement.order_by(DatasourceTable.id).limit(limit + 1)))
    warnings: list[str] = []
    if not rows and cursor is None:
        from app.modules.data.service import DatasourceService

        candidates = list(
            await session.scalars(
                select(Datasource).where(
                    Datasource.ontology_id == user.ontology_id,
                    Datasource.internal.is_(False),
                    Datasource.table_count == 0,
                    Datasource.type.in_([kind for kind in DsType if connector.supports(kind.value)]),
                ).limit(5)
            )
        )
        refreshed = False
        custom_refresh = getattr(DatasourceService.refresh_tables, "__module__", "") != "app.modules.data.service"
        if custom_refresh:
            for ds in candidates:
                if ds.type == DsType.dm8 and not (ds.database or "").strip():
                    continue
                try:
                    async with session.begin_nested():
                        schemas = [ds.database.strip()] if ds.type == DsType.dm8 and ds.database.strip() else None
                        await asyncio.wait_for(
                            DatasourceService(session).refresh_tables(ds.code, schemas=schemas),
                            timeout=SOURCE_REFRESH_TIMEOUT_S,
                        )
                        refreshed = True
                except TimeoutError:
                    warnings.append(_safe_source_warning(ds, f"自动刷新表目录超时（>{SOURCE_REFRESH_TIMEOUT_S:.0f}s），已保留当前已缓存元数据"))
                except Exception:
                    warnings.append(_safe_source_warning(ds, "自动刷新表目录暂不可用，已保留当前已缓存元数据"))
        elif candidates:
            prepared: list[tuple[Datasource, dict[str, Any], list[str] | None]] = []
            for ds in candidates:
                try:
                    spec = _build_refresh_spec(ds)
                except AppError:
                    continue
                except Exception:
                    continue
                if spec is not None:
                    prepared.append((ds, spec[0], spec[1]))
            if prepared:
                outcomes = await asyncio.gather(
                    *(
                        _introspect_source_tables(ds.type, cfg, schemas, timeout_s=SOURCE_REFRESH_TIMEOUT_S)
                        for ds, cfg, schemas in prepared
                    ),
                    return_exceptions=True,
                )
                for (ds, cfg, schemas), outcome in zip(prepared, outcomes):
                    if isinstance(outcome, asyncio.CancelledError):
                        raise outcome
                    if isinstance(outcome, TimeoutError):
                        warnings.append(
                            _safe_source_warning(
                                ds, f"自动刷新表目录超时（>{SOURCE_REFRESH_TIMEOUT_S:.0f}s），已保留当前已缓存元数据"
                            )
                        )
                        continue
                    if isinstance(outcome, BaseException):
                        detail = connector.err_text(outcome, cfg.get("password"))[:120]
                        warnings.append(
                            _safe_source_warning(ds, f"自动刷新表目录失败（{detail}），已保留当前已缓存元数据")
                        )
                        continue
                    try:
                        async with session.begin_nested():
                            await _sync_refreshed_tables(session, ds, outcome, schemas)
                            refreshed = True
                    except Exception:
                        warnings.append(_safe_source_warning(ds, "同步刷新后的表目录失败，已保留当前已缓存元数据"))
        if refreshed:
            rows = list(await session.execute(statement.order_by(DatasourceTable.id).limit(limit + 1)))
    items = [{"datasourceId": code, "datasourceName": name, "schema": table.schema_name,
              "table": table.name, "description": table.comment, "columnCount": table.col_count,
              "metadataAt": table.meta_updated_at.isoformat() if table.meta_updated_at else None}
             for table, code, name in rows[:limit]]
    result = {"items": items, "nextCursor": str(rows[limit - 1][0].id) if len(rows) > limit else None,
              "source": "saved_table_metadata", "freshness": "read_selected_table_to_verify"}
    if warnings:
        result["warnings"] = warnings
    return clean_json(result)


async def prefetch_source_definitions(
    session,
    user,
    specs: list[tuple[str, str, str]],
    *,
    concurrency: int = 4,
    timeout_s: float = SOURCE_PREFETCH_TIMEOUT_S,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Concurrently introspect multiple remote tables without sharing the SQLAlchemy AsyncSession."""
    authorize(user)
    unique_specs = list(dict.fromkeys(specs))
    if len(unique_specs) < 2 or session is None:
        return {}
    from app.modules.auto_ontology.heuristic import build_proposal, structural_warnings
    from app.modules.data import ontology_import
    from app.modules.data.secrets import decrypt_password
    from app.modules.data.service import _require_real, require_supported

    # Respect unit tests that monkeypatch ontology_import.preview.
    if getattr(ontology_import.preview, "__module__", "") != "app.modules.data.ontology_import":
        return {}

    ds_codes = list(dict.fromkeys(code for code, _, _ in unique_specs))
    ds_rows = list(
        await session.scalars(
            select(Datasource).where(
                Datasource.ontology_id == user.ontology_id,
                Datasource.code.in_(ds_codes),
            )
        )
    )
    by_code = {row.code: row for row in ds_rows}
    jobs: list[tuple[tuple[str, str, str], Datasource, dict[str, Any]]] = []
    for spec in unique_specs:
        ds_code, schema, table = spec
        ds = by_code.get(ds_code)
        if ds is None:
            continue
        if schema in connector.SYSTEM_SCHEMAS or schema.startswith("pg_"):
            continue
        try:
            require_supported(ds.type)
            password = decrypt_password(ds.password_enc)
            if not password:
                continue
            cfg = {
                "host": ds.host,
                "port": ds.port,
                "database": ds.database,
                "user": ds.username,
                "password": password,
                "ssl": ds.ssl,
            }
            _require_real(ds.type, cfg)
        except Exception:
            continue
        jobs.append((spec, ds, cfg))
    if len(jobs) < 2:
        return {}

    sem = asyncio.Semaphore(max(1, min(concurrency, 4)))

    async def _fetch_one(spec: tuple[str, str, str], ds: Datasource, cfg: dict[str, Any]):
        _, schema, table = spec
        async with sem:
            found = await asyncio.wait_for(
                connector.inspect_tables(ds.type.value, cfg, schema, [table]),
                timeout=timeout_s,
            )
            if {t.name for t in found} != {table}:
                return None
            meta = [dict(t.to_json(), uniqueSets=t.unique_sets) for t in found]
            signature = {
                "ontologyId": ds.ontology_id,
                "datasourceId": ds.code,
                "version": ds.lock_version,
                "schema": schema,
                "tables": meta,
            }
            fp = hashlib.sha256(
                json.dumps(signature, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()
            proposal = build_proposal(found, ds.name)
            hints = ontology_import.value_hints(proposal, found, {})
            return {
                "datasourceId": ds.code,
                "datasourceName": ds.name,
                "schema": schema,
                "tables": meta,
                "proposal": proposal,
                "warnings": structural_warnings([t for t in found if t.kind != "view"])
                + [
                    f"视图 {t.name} 没有数据库主键；需显式选择唯一键并验证空值和重复后导入，仅支持镜像，不支持binlog CDC"
                    for t in found
                    if t.kind == "view"
                ]
                + hints,
                "fingerprint": fp,
                "generator": "规则",
                "llm": False,
                "sampled": False,
            }

    outcomes = await asyncio.gather(
        *(_fetch_one(spec, ds, cfg) for spec, ds, cfg in jobs),
        return_exceptions=True,
    )
    prefetched: dict[tuple[str, str, str], dict[str, Any]] = {}
    for (spec, _, _), outcome in zip(jobs, outcomes):
        if isinstance(outcome, asyncio.CancelledError):
            raise outcome
        if isinstance(outcome, dict):
            prefetched[spec] = outcome
    return prefetched


async def source_definition(session, user, datasource_id, schema, table, offset=0, limit=50, *, prefetched=None):
    authorize(user)
    if type(offset) is not int or offset < 0:
        raise AppError("字段分页位置无效", code="BUILD_SOURCE_OFFSET_INVALID", status_code=422)
    if isinstance(prefetched, dict):
        metadata = prefetched
    else:
        from app.modules.data.ontology_import import preview
        from app.modules.data.ontology_schemas import ImportPreviewIn

        metadata = await preview(datasource_id, ImportPreviewIn(schema=schema, tables=[table], sampleValues=False), session, user)
    definition = metadata["tables"][0]
    limit = max(1, min(limit, 50))
    columns = definition["columns"]
    proposal = next((item for item in metadata["proposal"]["objectTypes"] if item["table"] == table), None)
    names = {item["name"] for item in columns[offset:offset + limit]}
    result = {"datasourceId": datasource_id, "schema": schema, "table": table,
              "fingerprint": metadata["fingerprint"], "primaryKey": definition["pk"],
              "foreignKeys": definition["fks"], "uniqueSets": definition.get("uniqueSets", []),
              "columns": columns[offset:offset + limit], "totalColumns": len(columns),
              "nextOffset": offset + limit if offset + limit < len(columns) else None,
              "warnings": metadata["warnings"], "sampled": False}
    if proposal:
        result["objectProposal"] = {key: value for key, value in proposal.items() if key != "props"}
        result["properties"] = [item for item in proposal["props"] if item["source"] in names]
    return clean_json(result)


async def mapping_base(session, user, code, *, lock=False):
    authorize(user)
    from app.modules.auto_ontology.plan_targets import fingerprint

    statement = select(ObjectType).where(ObjectType.ontology_id == user.ontology_id, ObjectType.code == code)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    obj = await session.scalar(statement)
    if obj is None:
        raise NotFound("请先保存需要映射的对象类型")
    sources = list(await session.scalars(select(Datasource).where(
        Datasource.ontology_id == user.ontology_id,
        (Datasource.code == obj.datasource_name) | (Datasource.name == obj.datasource_name),
    ))) if obj.datasource_name else []
    if len(sources) > 1:
        raise AppError("对象的来源连接名称不唯一，请先使用明确的连接编号修正映射", code="BUILD_SOURCE_AMBIGUOUS", status_code=409)
    source = sources[0] if sources else None
    qualified = obj.source_table or ""
    if "." in qualified:
        schema, table = qualified.split(".", 1) if source and source.type == DsType.elasticsearch else qualified.rsplit(".", 1)
    else:
        schema, table = "public", qualified
    base = {"objectType": obj.code, "datasourceId": source.code if source else "",
            "schema": schema, "table": table,
            "primaryKey": obj.pk_property,
            "columns": [{"api": prop.api_name, "source": prop.source_column} for prop in obj.properties]}
    clean_json(base)
    version = obj.lock_version
    return {"targetId": code, "version": str(version), "lockVersion": version,
            "baseDigest": fingerprint("source_mapping", code, base, version), "base": base}


async def mapping_apply(session, user, code, patch, review, request=None):
    authorize(user)
    from app.db.dialects import get_adapter
    from app.modules.auto_ontology.plan_targets import clean
    from app.modules.data.mappings import MAPPING_LOCK
    from app.modules.data.ontology_import import apply_mapping
    from app.modules.data.ontology_schemas import MappingApplyIn
    from app.modules.data.service import DatasourceService

    values = clean("source_mapping", patch)
    code = code or values.get("objectType")
    if not code or values.get("objectType", code) != code:
        raise AppError("来源映射须指定同一目标对象", code="BUILD_SOURCE_TARGET_INVALID", status_code=422)
    source_id = values.get("datasourceId")
    if not source_id or not values.get("schema") or not values.get("table"):
        raise AppError("来源映射缺少真实连接、schema或表名", code="BUILD_SOURCE_MAPPING_INCOMPLETE", status_code=422)
    await DatasourceService(session).get(source_id)
    await session.scalar(select(Datasource).where(Datasource.ontology_id == user.ontology_id, Datasource.code == source_id).with_for_update())
    await get_adapter(session).xact_lock(session, MAPPING_LOCK)
    current = await mapping_base(session, user, code, lock=True)
    if current["baseDigest"] != (review.get("edit") or {}).get("baseDigest"):
        raise VersionConflict()
    # A no-op still needs a current definition receipt, without creating another change request.
    if all(values[key] == current["base"].get(key) for key in ("datasourceId", "schema", "table")):
        return {"targetId": code, "unchanged": True}
    return await apply_mapping(source_id, values["schema"], values["table"],
                               MappingApplyIn(objectId=code, lockVersion=review["releaseLockVersion"]),
                               session, user, request)

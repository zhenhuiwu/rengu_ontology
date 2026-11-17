"""Discover source metadata and save mappings through the existing data writers."""

import re

from sqlalchemy import or_, select

from app.common.auth import check_func
from app.core.errors import AppError, NotFound, VersionConflict
from app.modules.auto_ontology.assistant_contracts import clean_json
from app.modules.data import connector
from app.modules.data.models import Datasource, DatasourceTable, DsType
from app.modules.static.models import ObjectType


def authorize(user):
    check_func(user, "connections", "manage")
    check_func(user, "object-types", "manage")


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
        for ds in candidates:
            if ds.type == DsType.dm8 and not (ds.database or "").strip():
                continue
            try:
                async with session.begin_nested():
                    schemas = [ds.database.strip()] if ds.type == DsType.dm8 and ds.database.strip() else None
                    await DatasourceService(session).refresh_tables(ds.code, schemas=schemas)
                    refreshed = True
            except Exception:
                continue
        if refreshed:
            rows = list(await session.execute(statement.order_by(DatasourceTable.id).limit(limit + 1)))
    items = [{"datasourceId": code, "datasourceName": name, "schema": table.schema_name,
              "table": table.name, "description": table.comment, "columnCount": table.col_count,
              "metadataAt": table.meta_updated_at.isoformat() if table.meta_updated_at else None}
             for table, code, name in rows[:limit]]
    result = {"items": items, "nextCursor": str(rows[limit - 1][0].id) if len(rows) > limit else None,
              "source": "saved_table_metadata", "freshness": "read_selected_table_to_verify"}
    return clean_json(result)


async def source_definition(session, user, datasource_id, schema, table, offset=0, limit=50):
    authorize(user)
    if type(offset) is not int or offset < 0:
        raise AppError("字段分页位置无效", code="BUILD_SOURCE_OFFSET_INVALID", status_code=422)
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

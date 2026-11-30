"""Move logical read projections; resolve every physical source under target authorization."""

from sqlalchemy import select
from sqlalchemy.orm import load_only, undefer

from app.core.errors import AppError
from app.modules.data import governed_router
from app.modules.data.managed_storage import is_external_datasource, is_managed_table_name, provision_managed_object
from app.modules.data.models import Datasource, DatasourceTable, DsType, ExternalReadBinding, GovernedBinding
from app.modules.delivery.contracts import digest
from app.modules.static.models import ObjectType


def invalid(message):
    return AppError(message, code="PACKAGE_OBJECT_BINDING_INVALID", status_code=422)


def _logical_grants(obj, row, *, external=False):
    column = lambda p: p.source_column if external else p.backing_column or p.source_column
    props = {p.api_name: column(p) for p in obj.properties
             if not p.is_sensitive and p.visibility != "hidden" and not p.transform}
    reads = sorted(api for api, col in props.items() if col in row.read_columns)
    writes = [] if external else sorted(api for api in reads if props[api] in row.write_columns)
    return reads, writes


async def _contract(session, user, code):
    from app.modules.qa.object_source import primary_property
    oid = user.ontology_id
    obj = await session.scalar(select(ObjectType).where(ObjectType.ontology_id == oid, ObjectType.code == code))
    if obj is None:
        return None, {}
    primary = primary_property(obj)
    req = {"kind": "dataBinding", "object": code, "mode": "select", "primaryKey": primary.api_name if primary else None,
           "readProperties": [], "writeProperties": []}
    tables = {"objectTable": obj.source_table, "objectSource": obj.datasource_name}
    external = await session.scalar(select(ExternalReadBinding).options(undefer(ExternalReadBinding.supplementary))
        .where(ExternalReadBinding.ontology_id == oid, ExternalReadBinding.object_code == code))
    local = await session.scalar(select(GovernedBinding).options(undefer(GovernedBinding.supplementary))
        .where(GovernedBinding.ontology_id == oid, GovernedBinding.object_code == code))
    row = external if external is not None else local
    if row is not None:
        is_external = external is not None
        req["mode"] = "external" if is_external else "managed" if is_managed_table_name(oid, row.table_name) else "local"
        req["readProperties"], req["writeProperties"] = _logical_grants(obj, row, external=is_external)
        req["table"] = row.table_name
        req["schema"] = row.schema_name if is_external else "public"
        tables["readColumns"] = sorted(row.read_columns)
        if not is_external:
            tables["writeColumns"] = sorted(row.write_columns)
        if is_external:
            from app.modules.data.external_mirror import signature
            ds = await session.scalar(select(Datasource).where(
                Datasource.ontology_id == oid, Datasource.code == row.datasource_code))
            if (not ds or obj.datasource_name not in (ds.code, ds.name)
                    or obj.source_table != f"{row.schema_name}.{row.table_name}"):
                req["bindingIssue"] = "对象来源与外部读取授权不一致"
            elif is_external_datasource(ds):
                tables["sourceSignature"] = signature(row, ds, obj)
            else:
                req["bindingIssue"] = "外部授权指向的连接类型已变化"
            req["uniqueKey"] = row.declared_unique_key
            tables.update(datasource=row.datasource_code, version=row.lock_version)
            if row.binding_mode != "static":
                req.update(reuseOnly=True, bindingMode=row.binding_mode, templateDigest=digest(row.template_spec_json))
        elif obj.source_table not in {row.table_name, "public." + row.table_name}:
            req["bindingIssue"] = "对象来源与本地受控表不一致"
        if row.supplementary:
            from app.modules.data.object_composition import source_specs
            req.update(reuseOnly=True, supplementary=[{
                "key": src.get("mainKey"), "joinKey": src.get("joinKey"),
                "cardinality": src.get("cardinality", "one"), "fields": src.get("fields", {}),
                "objectBacked": bool(src.get("objectType")),
            } for src in source_specs(row.supplementary)])
            tables["supplementary"] = digest(row.supplementary)
        if local is not None and external is not None:
            req["reuseOnly"] = True
    else:
        from app.common.sql_guard import governed_tables
        bound = next((g for g in governed_tables(oid, session).values() if g.object_type == code and not g.inherit), None)
        if bound is not None:
            allowed = set(bound.projection if bound.projection is not None else bound.table.c.keys())
            req.update(mode="local", readProperties=sorted(p.api_name for p in obj.properties
                if not p.is_sensitive and p.visibility != "hidden" and not p.transform
                and (p.backing_column or p.source_column or p.api_name) in allowed))
            tables["builtin"] = bound.name
    return req, tables


async def source_requirement(session, user, node):
    req, _ = await _contract(session, user, node["id"])
    if req is None:
        raise invalid("来源对象已变化，请重新导出")
    return req


async def stamp(session, user, code):
    req, local = await _contract(session, user, code)
    return digest([req, local])


async def reused_binding_status(session, user, code, *, start=False):
    """Inspect committed sync metadata without probing the external source during receipt checks."""
    from app.modules.data.external_mirror import enqueue_delivery_mirror, signature_matches
    from app.modules.data.models import ExternalMirrorRun, ExternalMirrorState
    from app.modules.ontology.models import OntologyWorkspace

    oid = user.ontology_id
    row = await session.scalar(select(ExternalReadBinding).where(
        ExternalReadBinding.ontology_id == oid, ExternalReadBinding.object_code == code))
    if row is None:
        return {"mode": "local", "status": "ready"}
    source = await session.scalar(select(Datasource).where(Datasource.ontology_id == oid, Datasource.code == row.datasource_code))
    if source is None:
        raise invalid("目标读取绑定的连接不存在")
    if source.type == DsType.elasticsearch:
        return {"mode": "native", "status": "ready"}
    if start:
        from app.db.dialects import get_adapter
        await get_adapter(session).xact_lock(session, f"external.mirror.{oid}.{code}")
    obj = await session.scalar(select(ObjectType).where(ObjectType.ontology_id == oid, ObjectType.code == code))
    current = (await session.execute(select(ExternalMirrorState, ExternalMirrorRun.status)
        .outerjoin(ExternalMirrorRun, (ExternalMirrorRun.id == ExternalMirrorState.active_run_id)
                   & (ExternalMirrorRun.object_code == code) & (ExternalMirrorRun.ontology_id == oid))
        .where(ExternalMirrorState.ontology_id == oid, ExternalMirrorState.object_code == code)
        .execution_options(populate_existing=True))).one_or_none()
    if current and obj and signature_matches(current[0].binding_signature, row, source, obj):
        state, run_status = current
        cursor, status = state.cursor_value or {}, state.status
        if cursor.get("restartRequired"):
            status = "restartRequired"
        elif status in {"queued", "running"} and run_status not in {"queued", "running"}:
            status = "interrupted"
        elif status == "succeeded" and (cursor.get("binlogCatchupPending") or cursor.get("viewValidationPending")):
            status = "validating"
        if status in {"queued", "running", "validating"} and await session.scalar(
                select(OntologyWorkspace.workers_paused).where(OntologyWorkspace.id == oid)):
            status = "paused"
        return {"mode": "mirror", "status": status, "processed": state.processed,
                "complete": status == "succeeded" and state.complete, "runId": state.active_run_id}
    if start:
        return {"mode": "mirror", **await enqueue_delivery_mirror(session, user, code)}
    return {"mode": "mirror", "status": "needsSync"}


async def review_reuse(session, user, node, code):
    req = _requirement(node)
    actual, _ = await _contract(session, user, code)
    if not actual or actual["mode"] == "select" or actual["primaryKey"] != req.get("primaryKey"):
        return "复用目标尚无匹配主键的读取绑定，请在目标数据连接配置后重新预检"
    if actual.get("bindingIssue"):
        return actual["bindingIssue"]
    if code in session.info.get("supplementary_invalid", set()):
        return "目标补充来源失效，请先在数据连接核对授权和关联字段"
    if actual["mode"] in {"local", "managed"} and session.info.get("governed_loaded"):
        from app.common.sql_guard import governed_tables
        if not any(table.object_type == code and not table.inherit
                   for table in governed_tables(user.ontology_id, session).values()):
            return "当前本体的受控读取目录无法装载此对象，请核对目标绑定"
    if not set(req.get("readProperties", [])) <= set(actual["readProperties"]):
        return "复用目标的读取授权缺少应用使用的属性，请核对目标投影"
    if req.get("reuseOnly") and any(req.get(k) != actual.get(k) for k in ("supplementary", "bindingMode", "templateDigest")):
        return "请选择具有匹配补充来源、聚合和模板绑定的目标对象"
    if actual["mode"] == "external":
        sync = await reused_binding_status(session, user, code)
        if sync["status"] in {"failed", "cancelled", "interrupted", "restartRequired"}:
            return f"目标对象镜像需恢复，请在数据连接核对同步运行 {sync.get('runId') or '—'}，恢复后重新预检"
        if sync["status"] == "needsSync":
            try:
                governed_router.authorize(user)
            except AppError:
                return "目标已保存读取绑定，首次同步需要目标连接管理员授权"
    return None


def _source_mode(source):
    if is_external_datasource(source):
        return "external"
    if source.type == DsType.postgresql:
        return "local"
    return None


async def binding_choices(session, user):
    result = {"sourceTables": []}
    if user.func.get("connections") != "manage":
        return result
    stmt = (select(Datasource, DatasourceTable.id, DatasourceTable.schema_name, DatasourceTable.name)
            .join_from(Datasource, DatasourceTable, Datasource.id == DatasourceTable.datasource_id)
            .options(load_only(Datasource.code, Datasource.name, Datasource.type, Datasource.host,
                               Datasource.port, Datasource.database))
            .where(Datasource.ontology_id == user.ontology_id, DatasourceTable.ontology_id == user.ontology_id)
            .order_by(Datasource.code, DatasourceTable.schema_name, DatasourceTable.name))
    for source, pk, schema, table in await session.execute(stmt):
        mode = _source_mode(source)
        if mode and not (mode == "local" and (schema != "public" or table.startswith("ont_m_"))):
            result["sourceTables"].append({"value": str(pk), "label": f"{source.name} · {schema}.{table}", "mode": mode})
    return result


async def _table(session, user, table_id, *, lock=False):
    from app.modules.auto_ontology.introspect import column_kind
    from app.modules.data.governed_binding import inspect_table, load_guard_cache
    from app.modules.data.ontology_import import inspect_source
    from app.modules.data.ontology_schemas import ImportPreviewIn

    governed_router.authorize(user)
    if not str(table_id).isdigit() or not 0 < int(table_id) < 2**63:
        raise invalid("请选择目标连接目录中的表")
    stmt = (select(Datasource, DatasourceTable.schema_name, DatasourceTable.name)
        .join(DatasourceTable, Datasource.id == DatasourceTable.datasource_id)
        .where(Datasource.ontology_id == user.ontology_id, DatasourceTable.ontology_id == user.ontology_id,
               DatasourceTable.id == int(table_id)))
    entry = (await session.execute(stmt.with_for_update(of=Datasource).execution_options(populate_existing=True)
                                   if lock else stmt)).one_or_none()
    if not entry:
        raise invalid("目标库表已不可见，请刷新目标连接的库表目录")
    ds, schema, table = entry
    mode = _source_mode(ds)
    if mode == "external":
        _, found, _ = await inspect_source(session, ds.code, ImportPreviewIn(schema=schema, tables=[table]))
        meta = found[0]
        return ds, {"mode": mode, "schema": schema, "table": table, "kind": meta.kind, "primaryKey": meta.pk,
                    "columns": [{"name": c.name, "type": c.kind, "nullable": c.nullable} for c in meta.columns]}
    if mode != "local" or schema != "public" or table.startswith("ont_m_"):
        raise invalid("请选择已登记的外部只读表或同库 public 受控业务表；现有托管表通过原对象复用")
    guards = await load_guard_cache(session, user.ontology_id, [table])
    metadata, updatable = await inspect_table(session, table, guards=guards)
    unique = sorted(guards["indexes"].get(table, []))
    grants = guards.get("grants", {}).get(table, set())
    return ds, {"mode": mode, "schema": schema, "table": table, "kind": "table",
                "primaryKey": [c.name for c in metadata.primary_key], "uniqueSets": unique,
                "columns": [{"name": c.name, "type": column_kind(c.type), "nullable": c.nullable,
                             "readable": c.name in grants, "writable": c.name in updatable} for c in metadata.c]}


async def table_columns(session, user, table_id):
    _, meta = await _table(session, user, table_id)
    return meta


def _projection(node, req, explicit, current):
    props = {p["api"]: p for p in node["draft"]["properties"]}
    primary = node["draft"].get("pk")
    if primary not in props:
        raise invalid("对象主键须对应已发布属性")
    allowed = {api for api, p in props.items() if not p.get("sensitive") and p.get("visibility") != "hidden"}
    if req.get("mode") != "select":
        allowed &= set(req["readProperties"])
    if current and current["mode"] != "select":
        allowed &= set(current["readProperties"])
    reads = explicit.get("readProperties", sorted(allowed) if req.get("mode") != "select" else [])
    writes_allowed = allowed.intersection(req.get("writeProperties", [])) - {primary}
    if current and current["mode"] != "select":
        writes_allowed &= set(current["writeProperties"])
    writes = explicit.get("writeProperties", sorted(writes_allowed.intersection(reads)) if isinstance(reads, list)
                          and all(isinstance(r, str) for r in reads) else [])
    for selected, limit in ((reads, allowed), (writes, writes_allowed)):
        if (not isinstance(selected, list) or not all(isinstance(api, str) for api in selected)
                or len(selected) != len(set(selected)) or not set(selected) <= limit):
            raise invalid("目标读写属性须处于来源合同和目标既有授权的交集中")
    if primary not in reads or not set(writes) <= set(reads):
        raise invalid("请明确勾选可读主键，写入属性须包含在读取投影中")
    return sorted(reads), sorted(writes)


def _mapped_columns(node, explicit, meta, reads):
    props = node["draft"]["properties"]
    custom = explicit.get("columns", {})
    if not isinstance(custom, dict) or set(custom) - {p["api"] for p in props}:
        raise invalid("目标列映射须使用对象属性 API")
    columns = {p["api"]: custom.get(p["api"], p.get("source") or p["api"]) for p in props}
    actual = {c["name"]: c["type"] for c in meta["columns"]}
    aliases = {"int": "integer", "bool": "boolean", "text": "string", "long_text": "string", "number": "decimal",
               "float": "decimal", "datetime": "timestamp", "str": "string", "enum": "string"}
    for p in props:
        api, col = p["api"], columns[p["api"]]
        if not isinstance(col, str) or col not in actual:
            raise invalid(f"请为属性 {api} 选择目标表中存在的列")
        want, got = aliases.get(p["type"], p["type"]), aliases.get(actual[col], actual[col])
        if api in reads and want != got and not (want == "decimal" and got == "integer"):
            raise invalid(f"目标列 {col} 的类型与对象属性 {api} 不一致")
    if len(columns) != len(set(columns.values())):
        raise invalid("不同对象属性不能通过重复列映射绕过目标投影")
    primary = columns[node["draft"]["pk"]]
    declared = explicit.get("declaredUniqueKey")
    if meta["kind"] == "view":
        if declared != primary:
            raise invalid("请为目标视图声明与对象主键一致的唯一列")
    elif declared or not (meta["primaryKey"] == [primary] or (meta["mode"] == "local" and
            any(set(group) in ({primary}, {primary, "ontology_id"}) for group in meta.get("uniqueSets", [])))):
        raise invalid("对象主键必须映射真实单列主键或本地工作空间唯一键")
    if actual[primary] not in {"integer", "string", "enum"}:
        raise invalid("主键列须为整数或文本")
    if meta["mode"] == "local" and any(c["name"] == primary and c["nullable"] for c in meta["columns"]):
        raise invalid("本地对象唯一键须为非空列")
    return columns


def _requirement(node):
    reqs = [r for r in node["requirements"] if r.get("kind") == "dataBinding"]
    if len(reqs) != 1 or reqs[0].get("object") != node["id"]:
        raise invalid("应用包中每个对象须声明对应的目标读取绑定")
    req = reqs[0]
    properties = node.get("draft", {}).get("properties")
    if (not isinstance(properties, list) or not properties or
            any(not isinstance(p, dict) or not isinstance(p.get("api"), str) or not isinstance(p.get("type"), str)
                for p in properties)):
        raise invalid("包内对象缺少已发布的属性编号或类型定义")
    props = {p["api"] for p in properties}
    for key in ("readProperties", "writeProperties"):
        values = req.get(key)
        if (not isinstance(values, list) or not all(isinstance(v, str) for v in values)
                or len(set(values)) != len(values) or not set(values) <= props):
            raise invalid("包内对象缺少可核对的读写属性范围，请从来源空间重新导出")
    if (req.get("mode") not in ("managed", "select", "external", "local")
            or req.get("primaryKey") != node["draft"].get("pk")
            or req.get("mode") in ("select", "external") and req["writeProperties"]
            or not set(req["writeProperties"]) <= set(req["readProperties"])):
        raise invalid("来源的主键或读写范围与对象定义不一致")
    return req


async def review_binding(session, user, node, option):
    governed_router.authorize(user)
    req = _requirement(node)
    if req.get("reuseOnly"):
        raise invalid("补充来源或模板绑定需选择已配置对应读取合同的目标对象进行复用")
    explicit = option.get("objectBinding", {})
    if set(explicit) - {"mode", "tableId", "columns", "readProperties", "writeProperties", "declaredUniqueKey"}:
        raise invalid("目标绑定字段无效")
    mode = explicit.get("mode", "managed" if req.get("mode") == "managed" else None)
    current, current_source = (await _contract(session, user, option.get("targetId") or node["id"])
                               if option.get("mode") == "update" else (None, {}))
    if current and current.get("reuseOnly"):
        raise invalid("更新目标已使用组合或模板绑定，请选择复用原对象，保留目标读取合同")
    reads, writes = _projection(node, req, explicit, current)
    binding = {"mode": mode, "readProperties": reads, "writeProperties": writes}
    if mode == "managed":
        if set(explicit) - {"mode", "readProperties", "writeProperties"}:
            raise invalid("新建托管表不需要外部表及列配置")
        if current and current["mode"] not in {"select", "managed"}:
            raise invalid("目标已有物理读绑定，请复用原对象或选择新对象建立托管表")
        return binding, {**binding, "previous": current_source}
    if mode not in {"external", "local"}:
        raise invalid("请选择目标空间的数据表，或显式选择新的空托管表")
    ds, meta = await _table(session, user, explicit.get("tableId"), lock="bindingDigest" in option)
    mode = meta["mode"]
    columns = _mapped_columns(node, explicit, meta, reads)
    if (current and current["mode"] == mode and current.get("table") == meta["table"]
            and current.get("schema") == meta["schema"] and current_source.get("objectSource") in (ds.code, ds.name)):
        if not {columns[a] for a in reads} <= set(current_source.get("readColumns", [])):
            raise invalid("目标已批准的物理投影不包含所映射的读取列，请先在绑定页核对")
        if mode == "local" and not {columns[a] for a in writes} <= set(current_source.get("writeColumns", [])):
            raise invalid("目标已批准的写入列不包含所选物理映射")
    if mode == "local":
        readable = {c["name"] for c in meta["columns"] if c["readable"]}
        writable = {c["name"] for c in meta["columns"] if c["writable"]}
        if not ({"id", "ontology_id"} | {columns[a] for a in reads}) <= readable:
            raise invalid("本机只读连接尚未获准读取选定的目标列")
        if writes and not ({"updated_at", "lock_version"} | {columns[a] for a in writes}) <= writable:
            raise invalid("同库业务表缺少所选写入列或版本列的更新权限")
    if mode == "external":
        if explicit.get("writeProperties"):
            raise invalid("外部表绑定只支持读取，请清空写入字段")
        writes = []
    if current and current["mode"] not in {"select", mode}:
        raise invalid("目标已有其他类型的物理绑定，请复用原对象或显式选择新的目标编号")
    binding.update(mode=mode, datasourceId=ds.code, schema=meta["schema"], table=meta["table"],
                   columns=columns, writeProperties=writes, declaredUniqueKey=explicit.get("declaredUniqueKey"))
    return binding, {**binding, "connectionVersion": ds.lock_version, "metadata": meta, "previous": current_source}


async def apply_binding(session, user, code, binding):
    governed_router.authorize(user)
    mode = binding["mode"]
    if mode == "managed":
        result = await provision_managed_object(session, user, code, read_properties=binding["readProperties"],
                                                write_properties=binding["writeProperties"])
        return {"mode": mode, "status": "ready", "table": result["table"]}
    from app.db.dialects import get_adapter
    from app.modules.data.ontology_import import fields, save_verified_mapping
    from app.modules.static.schemas import TargetIn
    from app.modules.versioning.repo import ReleaseRepo
    await get_adapter(session).xact_lock(session, "governed.binding." + str(user.ontology_id))
    obj = await session.scalar(select(ObjectType).where(ObjectType.ontology_id == user.ontology_id, ObjectType.code == code)
                               .with_for_update().execution_options(populate_existing=True))
    expected = {p.api_name: p.source_column or p.api_name for p in obj.properties}
    if expected != binding["columns"]:
        raise invalid("目标对象保存后的属性映射已变化，请重新预检")
    rows = fields({"source": binding["datasourceId"], "table": f"{binding['schema']}.{binding['table']}"},
                  {"source": obj.datasource_name, "table": obj.source_table})
    if rows:
        head = await ReleaseRepo(session).latest()
        await save_verified_mapping(session, user, None, TargetIn(kind="object", id=code, name=obj.display_name),
                                    rows, head.id if head else 0)
        await session.refresh(obj, attribute_names=["datasource_name", "source_table"])
    reads = [expected[api] for api in binding["readProperties"]]
    if mode == "local":
        await governed_router.save(code, governed_router.BindingIn(readColumns=reads,
            writeColumns=[expected[api] for api in binding["writeProperties"]]), session, user)
        return {"mode": mode, "status": "ready"}
    existing = await session.scalar(select(ExternalReadBinding).where(
        ExternalReadBinding.ontology_id == user.ontology_id, ExternalReadBinding.object_code == code))
    await governed_router.external_save(code, governed_router.ExternalBindingIn(
        version=existing.lock_version if existing else 0, readColumns=reads,
        declaredUniqueKey=binding.get("declaredUniqueKey")), session, user, None)
    ds = await session.scalar(select(Datasource).where(Datasource.ontology_id == user.ontology_id,
                                                       Datasource.code == binding["datasourceId"]))
    if ds.type == DsType.elasticsearch:
        return {"mode": "native", "status": "ready"}
    return await reused_binding_status(session, user, code, start=True)

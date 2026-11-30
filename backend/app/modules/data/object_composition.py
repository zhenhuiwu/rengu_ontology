"""Persistent, cardinality-safe composition of workspace-isolated local mirror tables."""

import hashlib
import json
import re

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    false,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    and_,
    func,
    null,
    select,
    text,
)
from sqlalchemy.dialects import postgresql

from app.modules.data.governed_binding import inspect_table, invalid


def composition(spec):
    return isinstance(spec, dict) and spec.get("version") == 2


def source_specs(spec):
    return spec.get("sources", []) if composition(spec) else [spec] if spec else []


async def mirror_candidates(session, oid):
    from app.modules.data.external_mirror import governed_mirrors

    mirrors, _ = await governed_mirrors(session, oid, taken_names=set(), taken_objects=set())
    return {g.object_type: g for g in mirrors.values()}


async def composition_candidates(session, oid, *, local_sources=None):
    """Use the original approved projections so a source never borrows computed columns."""
    if local_sources is None:
        from app.modules.data.governed_binding import load_bindings

        local, _ = await load_bindings(session, oid, include_supplementary=False)
        local_sources = {binding.object_type: binding for binding in local.values()}
    return {**await mirror_candidates(session, oid), **local_sources}


async def enforce_sources(session, user, codes):
    """Make sure derived output was compiled for this caller's governing scope."""
    from app.common.auth import row_filter
    from app.core.errors import Forbidden

    for code in set(codes):
        spec = session.info.get("object_compositions", {}).get(code)
        if not spec:
            continue
        template = session.info.get("composition_templates", {}).get(code)
        if template is None:
            raise Forbidden("组合来源已不可用", code="COMPOSITION_SOURCE_DENIED")
        signatures = session.info.get("composition_source_scopes", {}).get(code, {})
        if signatures.get(None) != reader_signature(session, user):
            raise Forbidden("组合来源的调用者范围已变化，请按当前身份重新读取", code="COMPOSITION_SOURCE_SCOPE_REQUIRED")
        master = template[1]
        if (hasattr(master, "storage_kind")
                and scope_signature(await row_filter(user, code), user.attrs) != signatures.get(code)):
            raise Forbidden("组合主来源的调用者范围已变化", code="COMPOSITION_SOURCE_SCOPE_REQUIRED")
        for source in spec["sources"]:
            origin = source.get("objectType")
            if not origin:
                continue
            signature = scope_signature(await row_filter(user, origin), user.attrs)
            if signature != signatures.get(origin):
                raise Forbidden(
                    "组合来源的调用者范围已变化，请按当前身份重新读取",
                    code="COMPOSITION_SOURCE_SCOPE_REQUIRED",
                )


def scope_signature(expression, attributes):
    return hashlib.sha256(
        json.dumps([expression, attributes], sort_keys=True, default=str).encode()
    ).hexdigest()


def reader_signature(session, user):
    return scope_signature(
        [user.ontology_id, user.id, sorted(getattr(user, "roles", ())), getattr(user, "ontology_role", None),
         getattr(user, "is_service_account", False), sorted(getattr(user, "api_scopes", None) or ()),
         session.info.get("data_purpose")],
        user.attrs,
    )


async def readable_source_fields(session, user, source, loaded, obj):
    from app.core.errors import Forbidden
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    if obj is None:
        return set()
    origin = loaded.object_type
    resources = {}
    for prop in obj.properties:
        column = column_of(prop, loaded)
        if column in loaded.projection:
            resources.setdefault(column, []).append(identity("property", origin, prop.api_name))
    mode = "aggregate" if source["cardinality"] == "many" else "read"
    join_fields = resources.get(source["joinKey"])
    if not join_fields:
        return set()
    try:
        await enforce(session, user, identity("object", origin), mode, unmasked=True)
        await enforce(session, user, join_fields, "filter", unmasked=True)
    except Forbidden as exc:
        if exc.code != "GOVERNANCE_DENIED":
            raise
        return set()
    selected = {field["column"] for field in source["fields"].values()} & resources.keys()
    try:
        await enforce(session, user, [resource for column in selected for resource in resources[column]],
                      mode, unmasked=True)
    except Forbidden as exc:
        if exc.code != "GOVERNANCE_DENIED":
            raise
    else:
        return selected
    visible = set()
    for column in selected:
        try:
            await enforce(session, user, resources[column], mode, unmasked=True)
            visible.add(column)
        except Forbidden as exc:
            if exc.code != "GOVERNANCE_DENIED":
                raise
    return visible


async def main_key_readable(session, user, obj, main, key):
    from app.core.errors import Forbidden
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity

    fields = [identity("property", obj.code, prop.api_name)
              for prop in obj.properties if column_of(prop, main) == key]
    try:
        await enforce(session, user, fields, "read", unmasked=True)
        await enforce(session, user, fields, "filter", unmasked=True)
    except Forbidden as exc:
        if exc.code != "GOVERNANCE_DENIED":
            raise
        return False
    return bool(fields)


async def scope_compositions(session, user):
    """Apply each child's own field and row grants before its rows reach the main object."""
    from dataclasses import replace

    from app.common.auth import row_filter

    if user is None:
        return
    from app.modules.static.models import ObjectStatus, ObjectType

    changed = False
    source_objects = {}
    for code, (obj, main, reads, writes, spec, tables) in session.info.get(
        "composition_templates", {}
    ).items():
        scopes, signatures = {}, {None: reader_signature(session, user)}
        if hasattr(main, "storage_kind"):
            expression = await row_filter(user, main.object_type)
            scopes["main"] = (expression, user.attrs)
            signatures[main.object_type] = scope_signature(expression, user.attrs)
        for index, loaded in enumerate(tables):
            if not hasattr(loaded, "scope_column"):
                continue
            expression = await row_filter(user, loaded.object_type)
            scopes[index] = (expression, user.attrs)
            signatures[loaded.object_type] = scope_signature(expression, user.attrs)
        if session.info.setdefault("composition_source_scopes", {}).get(code) == signatures:
            continue
        visible = {}
        keys = {}
        for index, (source, loaded) in enumerate(zip(spec["sources"], tables, strict=True)):
            key = source["mainKey"]
            if key not in keys:
                keys[key] = await main_key_readable(session, user, obj, main, key)
            if not keys[key]:
                visible[index] = set()
                continue
            if not hasattr(loaded, "scope_column"):
                continue
            origin = loaded.object_type
            if origin not in source_objects:
                source_objects[origin] = await session.scalar(select(ObjectType).where(
                    ObjectType.ontology_id == user.ontology_id, ObjectType.code == origin,
                    ObjectType.status == ObjectStatus.published,
                ))
            visible[index] = await readable_source_fields(session, user, source, loaded, source_objects[origin])
        binding = compose_binding(obj, main, reads, spec, tables, scopes=scopes, visible=visible)
        if hasattr(main, "storage_kind"):
            binding.source_metadata["compositionVersion"] = session.info.get("composition_versions", {}).get(
                code
            )
        session.info["governed_dynamic"][main.name] = replace(binding, write_columns=frozenset(writes))
        session.info["composition_source_scopes"][code] = signatures
        session.info.pop("governance_relations", None)
        changed = True
    if changed and session.info.get("governed_loaded"):
        from app.common.relation_resolver import attach_relations

        await attach_relations(session, user.ontology_id)


def column_of(prop, main=None):
    return (
        (prop.source_column or prop.api_name)
        if getattr(main, "storage_kind", "local") == "mirror"
        else prop.backing_column or prop.source_column
    )


async def require_unique(session, table, key, guards=None):
    """A declared 1:1 is a database invariant, not an optimistic sample."""
    if guards is None:
        indexes = (
            (
                await session.execute(
                    text("""
        SELECT array_agg(a.attname ORDER BY k.ord)
        FROM pg_index i JOIN pg_class t ON t.oid=i.indrelid JOIN pg_namespace n ON n.oid=t.relnamespace
        CROSS JOIN LATERAL unnest(i.indkey::smallint[]) WITH ORDINALITY AS k(attnum, ord)
        JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=k.attnum
        WHERE n.nspname='public' AND t.relname=:name AND i.indisunique AND i.indisvalid
          AND i.indisready AND i.indimmediate AND i.indpred IS NULL AND i.indexprs IS NULL
          AND k.ord <= i.indnkeyatts GROUP BY i.indexrelid
    """),
                    {"name": table.name},
                )
            )
            .scalars()
            .all()
        )
    else:
        indexes = guards["indexes"].get(table.name, [])
    if not any(
        set(index) in ({key}, {"ontology_id", key}) and len(index) == len(set(index)) for index in indexes
    ):
        raise invalid(f"{table.name}.{key} 缺少数据库唯一约束，不能保证对象身份或一对一基数")


def compatible(prop, expression):
    kind, dtype = prop.data_type, expression.type
    return (
        (kind in {"integer", "int"} and isinstance(dtype, Integer))
        or (kind == "decimal" and isinstance(dtype, Numeric | Integer))
        or (kind in {"string", "enum"} and isinstance(dtype, String))
        or (kind == "boolean" and isinstance(dtype, Boolean))
        or (kind == "timestamp" and isinstance(dtype, DateTime))
        or (kind == "date" and isinstance(dtype, Date) and not isinstance(dtype, DateTime))
    )


def aggregate(column, operation):
    if operation == "countDistinct":
        return func.count(column.distinct())
    if operation == "avg":
        return func.avg(column, type_=Numeric())
    return {"sum": func.sum, "avg": func.avg, "min": func.min, "max": func.max, "count": func.count}[
        operation
    ](column)


async def validate_composition(session, obj, main, reads, writes, spec, *, inspector=None, guards=None,
                               local_sources=None):
    if not isinstance(spec, dict) or set(spec) != {"version", "sources"} or spec["version"] != 2:
        raise invalid("对象组合配置版本无效")
    sources = spec["sources"]
    if not isinstance(sources, list) or not 1 <= len(sources) <= 8:
        raise invalid("对象组合需要 1 至 8 个补充来源")
    from app.modules.qa.object_source import primary_property

    primary = primary_property(obj)
    master = main if hasattr(main, "storage_kind") else None
    main = master.table if master else main
    if primary is None or column_of(primary, master) not in reads:
        raise invalid("组合主对象须授权真实主键")
    if not master and main.c[column_of(primary)].nullable:
        raise invalid("组合主对象业务主键须具备 NOT NULL 约束")
    if not master:
        await session.execute(select(main.c[column_of(primary)]).limit(0))
        await require_unique(session, main, column_of(primary), guards)
    props = {p.api_name: p for p in obj.properties}
    seen, tables = set(), []
    candidates = (
        await composition_candidates(session, obj.ontology_id, local_sources=local_sources)
        if any(isinstance(s, dict) and s.get("objectType") for s in sources)
        else {}
    )
    for source in sources:
        if not isinstance(source, dict) or set(source) not in (
            {"table", "mainKey", "joinKey", "cardinality", "fields"},
            {"table", "objectType", "mainKey", "joinKey", "cardinality", "fields"},
        ):
            raise invalid("补充来源须明确表、关联键、基数及字段映射")
        name, main_key, join_key = (source[k] for k in ("table", "mainKey", "joinKey"))
        if "objectType" in source and (not isinstance(source["objectType"], str) or not source["objectType"]):
            raise invalid("来源对象标识无效")
        bound = candidates.get(source.get("objectType"))
        if source.get("objectType") and (
            bound is None or bound.object_type == obj.code or bound.name != name
        ):
            raise invalid(f"补充对象「{source['objectType']}」未进入当前受控目录、来源表已变化或引用了主对象自身")
        if not all(isinstance(v, str) and re.fullmatch(r"\w{1,128}", v) for v in (name, main_key, join_key)):
            raise invalid("来源表及关联字段名称无效")
        if name == main.name or main_key not in reads or main_key not in main.c:
            raise invalid("来源表须不同于主表，主表关联键须已授权读取")
        if not isinstance(source["cardinality"], str) or source["cardinality"] not in {"one", "many"}:
            raise invalid("来源基数只能是一对一或一对多")
        is_mirror = bound is not None and bound.storage_kind == "mirror"
        if bound:
            table = bound.table
            if join_key not in bound.projection:
                raise invalid("补充对象关联字段未授权读取")
        else:
            if master:
                from app.common.sql_guard import _GOVERNED
                from app.modules.data.models import GovernedBinding

                if name in _GOVERNED or await session.scalar(
                    select(GovernedBinding.id).where(
                        GovernedBinding.ontology_id == obj.ontology_id,
                        GovernedBinding.table_name == name,
                    )
                ):
                    raise invalid("补充本地表已有对象绑定，须使用其受控对象来源以继承治理")
            table, _ = await inspect_table(session, name, inspector=inspector, guards=guards)
        if (
            join_key not in table.c
            or main.c[main_key].type._type_affinity is not table.c[join_key].type._type_affinity
        ):
            raise invalid("关联字段不存在或类型不一致")
        if not is_mirror:
            await session.execute(select(table.c[join_key]).limit(0))
        if source["cardinality"] == "one" and is_mirror:
            from app.modules.static.models import ObjectType

            source_obj = await session.scalar(
                select(ObjectType).where(
                    ObjectType.code == bound.object_type, ObjectType.ontology_id == obj.ontology_id
                )
            )
            source_pk = primary_property(source_obj)
            if source_pk is None or source_pk.source_column != join_key:
                raise invalid("一对一镜像来源必须通过已验证唯一的业务主键关联")
        elif source["cardinality"] == "one":
            await require_unique(session, table, join_key, guards)
        fields = source["fields"]
        if not isinstance(fields, dict) or not fields or len(fields) > 100:
            raise invalid("每个补充来源须配置 1 至 100 个字段")
        for api, field in fields.items():
            prop = props.get(api)
            if (
                not prop
                or prop.is_pk
                or api == obj.pk_property
                or prop.is_sensitive
                or prop.visibility == "hidden"
                or prop.transform
                or api in seen
            ):
                raise invalid("目标属性须公开且已发布，主键不可覆盖，同一属性只能指定一个补充来源")
            if not isinstance(field, dict) or set(field) != {"column", "aggregate", "conflict"}:
                raise invalid("字段映射须显式设置来源列、聚合及冲突策略")
            col, operation, conflict = (field[k] for k in ("column", "aggregate", "conflict"))
            if (
                not isinstance(col, str)
                or col not in table.c
                or (bound and col not in bound.projection)
                or (not bound and col in {"id", "ontology_id"})
            ):
                raise invalid("来源字段不存在或属于内部身份字段")
            if not isinstance(conflict, str) or conflict not in {
                "reject",
                "preferMain",
                "preferSource",
                "coalesce",
            }:
                raise invalid("必须明确同名字段冲突策略")
            target = column_of(prop, master)
            if not isinstance(target, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", target):
                raise invalid("目标属性须有有效的物理输出列映射")
            if (
                target in {"id", "ontology_id", "lock_version", "updated_at", "created_by"}
                or target in writes
                or target
                in {getattr(master, "row_identity", "id"), getattr(master, "scope_column", "ontology_id")}
            ):
                raise invalid("不能用补充字段覆盖身份、系统字段或已授权写入字段")
            if target in reads and conflict == "reject":
                raise invalid(f"属性 {api} 同时来自主表与补充来源，请选择冲突策略")
            if any(p.api_name != api and column_of(p, master) == target for p in obj.properties):
                raise invalid("不同属性不能映射到相同组合输出列，请先明确属性字段归属")
            if source["cardinality"] == "many":
                if not isinstance(operation, str) or operation not in {
                    "sum",
                    "avg",
                    "min",
                    "max",
                    "count",
                    "countDistinct",
                }:
                    raise invalid("一对多字段必须先聚合，不能直接展开明细")
                if operation in {"sum", "avg"} and not isinstance(table.c[col].type, Numeric | Integer):
                    raise invalid("求和和平均只接受数值来源字段")
                if operation in {"min", "max"} and isinstance(table.c[col].type, Boolean):
                    raise invalid("布尔字段不支持最小值或最大值")
                expression = aggregate(table.c[col], operation)
            else:
                if operation is not None:
                    raise invalid("一对一字段不设置聚合")
                expression = table.c[col]
            if not compatible(prop, expression):
                raise invalid(f"属性 {api} 类型与来源字段或聚合结果不一致")
            seen.add(api)
        from app.core.errors import AppError
        from app.db.session import get_qa_readonly_engine
        from app.modules.qa.readonly import scope_readonly_conn

        from app.common.object_identity import row_source

        readable = row_source(bound) if is_mirror else table
        scope_column = bound.scope_column if bound else "ontology_id"
        needed = {join_key, scope_column, *[f["column"] for f in fields.values()]}
        granted = set((guards or {}).get("grants", {}).get(table.name, ()))
        cached = guards is not None and guards.get("grants_loaded") and not is_mirror and needed <= granted
        if not cached:
            try:
                async with get_qa_readonly_engine().connect() as conn, conn.begin():
                    await scope_readonly_conn(conn, obj.ontology_id)
                    await conn.execute(
                        select(
                            readable.c[join_key],
                            readable.c[scope_column],
                            *[readable.c[f["column"]] for f in fields.values()],
                        ).limit(0)
                    )
            except AppError:
                raise
            except Exception:
                raise invalid("只读账号缺少补充来源字段读取权限") from None
        tables.append(bound or table)
    return tables


def compose_binding(obj, main, reads, spec, tables, *, scopes=None, visible=None):
    """One derived row per original main row; no raw 1:N joins escape this compiler."""
    from app.common.object_identity import row_source
    from app.common.sql_guard import GovernedTable
    from app.modules.data.external_mirror import read_consistency

    master = main if hasattr(main, "storage_kind") else None
    logical_name = main.name
    main_scope = master.scope_column if master else "ontology_id"
    main = (
        row_source(master).alias("composition_main")
        if master
        else main.to_metadata(MetaData(), schema="public")
    )
    props = {p.api_name: p for p in obj.properties}
    outputs = {c.name: c for c in main.c}
    frm = main
    lineage = {}
    source_states = [dict(master.source_metadata)] if master and master.source_metadata else [{
        "objectType": obj.code, "table": logical_name, "sourceType": "PostgreSQL", "readMode": "sql",
    }]
    for index, (source, loaded) in enumerate(zip(spec["sources"], tables, strict=True)):
        is_governed = hasattr(loaded, "scope_column")
        table = loaded.table if is_governed else loaded
        if is_governed and loaded.source_metadata:
            source_states.append(dict(loaded.source_metadata))
        else:
            source_states.append({"objectType": loaded.object_type if is_governed else obj.code, "table": table.name,
                                  "sourceType": "PostgreSQL", "readMode": "sql", "kind": "composition_source"})
        scope_column = loaded.scope_column if is_governed else "ontology_id"
        raw = (row_source(loaded) if is_governed and loaded.source_sql else
               table.to_metadata(MetaData(), schema="public")).alias(
            f"composition_raw_{index}"
        )
        fields = source["fields"]
        allowed = (visible or {}).get(index)
        projections = [raw.c[scope_column].label("ontology_id"), raw.c[source["joinKey"]].label("__join_key")]
        for pos, field in enumerate(fields.values()):
            value = raw.c[field["column"]]
            if source["cardinality"] == "many":
                value = aggregate(value, field["aggregate"])
            if allowed is not None and field["column"] not in allowed:
                value = null().cast(value.type)
            projections.append(value.label(f"__field_{pos}"))
        query = select(*projections).where(raw.c[scope_column] == obj.ontology_id)
        if allowed is not None and not allowed:
            query = query.where(false())
        elif is_governed:
            from app.core.errors import AppError
            from app.common.row_filter import to_sql

            expression, attributes = (scopes or {}).get(index, ({"deny": True}, {}))
            try:
                predicate = to_sql(
                    expression,
                    {name: raw.c[col.name] for name, col in loaded.columns.items()},
                    attributes,
                    loaded.links,
                )
            except AppError as exc:
                if exc.code != "BAD_ROW_FILTER":
                    raise
                predicate = to_sql({"deny": True}, {}, {})
            query = query.where(predicate)
        if source["cardinality"] == "many":
            query = query.group_by(raw.c[scope_column], raw.c[source["joinKey"]])
        child = query.subquery(f"composition_source_{index}")
        frm = frm.outerjoin(
            child,
            and_(main.c[source["mainKey"]] == child.c.__join_key, main.c[main_scope] == child.c.ontology_id),
        )
        for pos, (api, field) in enumerate(fields.items()):
            target = column_of(props[api], master)
            value = child.c[f"__field_{pos}"]
            if target in reads:
                if field["conflict"] == "preferMain":
                    value = main.c[target]
                elif field["conflict"] == "coalesce":
                    value = func.coalesce(main.c[target], value)
            outputs[target] = value
            lineage[api] = {
                **field,
                "outputColumn": target,
                "table": table.name,
                "cardinality": source["cardinality"],
                **({"objectType": loaded.object_type} if is_governed else {}),
            }
    projected = set(reads) | {
        column_of(props[api], master) for source in spec["sources"] for api in source["fields"]
    }
    # Mirror readers use source_column; preserve both names for existing backing-column mappings.
    for prop in props.values():
        target = column_of(prop, master)
        if target in projected and prop.source_column and prop.source_column != target:
            if prop.source_column in outputs and prop.source_column != target:
                raise invalid("来源列别名与其他组合字段冲突，请统一属性的源列和绑定列")
            outputs[prop.source_column] = outputs[target]
            projected.add(prop.source_column)
    query = (
        select(*[value.label(name) for name, value in outputs.items()])
        .select_from(frm)
        .where(main.c[main_scope] == obj.ontology_id)
    )
    if master:
        from app.common.row_filter import to_sql

        expression, attributes = (scopes or {}).get("main", ({"deny": True}, {}))
        query = query.where(
            to_sql(
                expression,
                {name: main.c[col.name] for name, col in master.columns.items()},
                attributes,
                master.links,
            )
        )
    sql = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    table = Table(
        logical_name,
        MetaData(),
        *[
            Column(
                name,
                value.type,
                comment=next(
                    (
                        p.display_name
                        for p in props.values()
                        if name in (column_of(p, master), p.source_column)
                    ),
                    None,
                ),
            )
            for name, value in outputs.items()
        ],
    )
    return GovernedTable(
        table,
        obj.code,
        {name: table.c[name] for name in projected},
        field_of_prop={
            p.display_name: p.source_column or column_of(p, master)
            for p in props.values()
            if column_of(p, master) in projected
        },
        ontology_id=obj.ontology_id,
        write_columns=frozenset(),
        projection=frozenset(projected),
        source_sql=sql,
        aliases=master.aliases if master else (),
        row_identity=master.row_identity if master else "id",
        scope_column=main_scope,
        storage_kind=master.storage_kind if master else "local",
        source_metadata={
            **(master.source_metadata or {} if master else {}),
            "mainKind": master.storage_kind if master else "local",
            "kind": "composition",
            "objectType": obj.code,
            "fields": lineage,
            "sources": spec["sources"],
            "mirrorCompleteness": "partial"
            if any(s.get("mirrorCompleteness") == "partial" for s in source_states)
            else "full",
            "dataSources": source_states,
            "consistency": read_consistency(source_states),
        },
    )


async def external_composition_available(session):
    return bool(
        await session.scalar(
            text("""
        SELECT count(*)=2 FROM pg_attribute
        WHERE attrelid=to_regclass('public.external_read_binding')
          AND attname IN ('supplementary','composition_version') AND NOT attisdropped
    """)
        )
    )


def composition_stamp(spec, version=0):
    """Hash a non-empty supplementary contract. Empty means the composed read is unchanged."""
    if not spec:
        return "0"
    payload = {"version": int(version or 0), "supplementary": spec}
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


async def composition_stamps(session, codes):
    """Batch stamps for the codes being defined. External composition overrides a local spec."""
    from app.modules.data.models import ExternalReadBinding, GovernedBinding

    wanted = [code for code in dict.fromkeys(codes) if isinstance(code, str) and code]
    stamps = {code: "0" for code in wanted}
    if not wanted:
        return stamps
    oid = session.info.get("ontology_id")
    if type(oid) is not int or oid <= 0:
        return stamps
    governed = await session.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('public.governed_binding') "
            "AND attname='supplementary' AND NOT attisdropped)"
        )
    )
    if governed:
        rows = (
            await session.execute(
                select(GovernedBinding.object_code, GovernedBinding.supplementary).where(
                    GovernedBinding.ontology_id == oid,
                    GovernedBinding.object_code.in_(wanted),
                )
            )
        ).all()
        for code, spec in rows:
            if spec:
                stamps[code] = composition_stamp(spec, 0)
    if await external_composition_available(session):
        rows = (
            await session.execute(
                select(
                    ExternalReadBinding.object_code,
                    ExternalReadBinding.supplementary,
                    ExternalReadBinding.composition_version,
                ).where(
                    ExternalReadBinding.ontology_id == oid,
                    ExternalReadBinding.object_code.in_(wanted),
                )
            )
        ).all()
        for code, spec, version in rows:
            if spec is not None:
                stamps[code] = composition_stamp(spec, version)
    return stamps


async def withdraw_composition_facts(session, object_code):
    """Same-transaction withdraw. Missing fact tables leave the binding save intact."""
    from app.modules.semantics.service import invalidate

    await invalidate(session, object_code, None)


async def external_composition(session, code):
    from app.common.ontology import require_ontology_id
    from app.modules.data.models import ExternalReadBinding

    if not await external_composition_available(session):
        return None, 0
    row = (
        await session.execute(
            select(
                ExternalReadBinding.supplementary,
                ExternalReadBinding.composition_version,
            ).where(
                ExternalReadBinding.ontology_id == require_ontology_id(session),
                ExternalReadBinding.object_code == code,
            )
        )
    ).one_or_none()
    return (row[0], row[1]) if row else (None, 0)


async def composed_readonly_columns(session, obj):
    """Read the stored contract even if its projection has become unavailable; fail closed on writes."""
    spec, _ = await external_composition(session, obj.code)
    if not spec:
        return set()
    if (
        not composition(spec)
        or not isinstance(spec.get("sources"), list)
        or any(
            not isinstance(source, dict) or not isinstance(source.get("fields"), dict)
            for source in spec["sources"]
        )
    ):
        raise invalid("组合配置不可验证，不能写入原生源属性")
    apis = {api for source in spec.get("sources", []) for api in source.get("fields", {})}
    return {p.source_column for p in obj.properties if p.api_name in apis}


async def source_write_columns(session, obj):
    from app.modules.integration.models import SourceWriteBinding

    grants = await session.scalars(
        select(SourceWriteBinding).where(
            SourceWriteBinding.ontology_id == obj.ontology_id,
            SourceWriteBinding.object_code == obj.code,
        )
    )
    return {column for grant in grants for column in (grant.write_columns or [])}


async def load_mirror_compositions(session, oid, mirrors):
    """Overlay only verified native mirror masters; never register a fictitious physical table."""
    from app.core.errors import AppError
    from app.modules.data.models import ExternalReadBinding
    from app.modules.static.models import ObjectType

    blocked = set()
    problems = session.info["mirror_composition_issues"] = {}
    if not await external_composition_available(session):
        return mirrors, blocked
    rows = (
        await session.execute(
            select(
                ExternalReadBinding.object_code,
                ExternalReadBinding.supplementary,
                ExternalReadBinding.composition_version,
            ).where(ExternalReadBinding.ontology_id == oid)
        )
    ).all()
    raw = dict(mirrors)
    by_code = {g.object_type: g for g in raw.values()}
    for code, spec, version in rows:
        if not spec:
            continue
        blocked.add(code)
        main = by_code.get(code)
        if main is None:
            continue
        mirrors.pop(main.name, None)
        try:
            obj = await session.scalar(
                select(ObjectType).where(ObjectType.ontology_id == oid, ObjectType.code == code)
            )
            if not composition(spec):
                raise invalid("镜像主对象只支持多来源版本2配置")
            tables = await validate_composition(
                session, obj, main, list(main.projection), await source_write_columns(session, obj), spec,
                local_sources=session.info.get("composition_local_sources"),
            )
            binding = compose_binding(obj, main, list(main.projection), spec, tables)
            binding.source_metadata["compositionVersion"] = version
            mirrors[main.name] = binding
            session.info["object_compositions"][code] = spec
            session.info["composition_templates"][code] = (obj, main, list(main.projection), [], spec, tables)
            session.info.setdefault("composition_versions", {})[code] = version
        except (AppError, ValueError, TypeError, KeyError) as exc:
            session.info.setdefault("supplementary_invalid", set()).add(code)
            problems[code] = exc.message if isinstance(exc, AppError) else "补充来源配置与当前字段定义不匹配"
    return mirrors, blocked

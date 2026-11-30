"""Explicit local database bindings, validated every time they are loaded."""
import re

from sqlalchemy import Integer, MetaData, String, Table, inspect, select, text
from sqlalchemy.engine import make_url
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.base import Base
from app.modules.data.models import Datasource, DsType, GovernedBinding
from app.modules.static.models import ObjectStatus, ObjectType


def invalid(message):
    return AppError(message, code="BINDING_UNAVAILABLE", status_code=422)


def policy_safe(value):
    if not isinstance(value, str):
        return False
    compact = re.sub(r"[\s()]|::text", "", value.lower())
    return compact == "ontology_id=nullifcurrent_setting'rengu.ontology_id',true,''::bigint"


async def load_guard_cache(session, oid, names):
    """One RLS, policy, unique-index and grant read for a binding load."""
    names = sorted({name for name in names if isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,62}", name)})
    cache = {"status": {}, "policies": {}, "indexes": {}, "grants": {}, "grants_loaded": False}
    if not names:
        cache["grants_loaded"] = True
        return cache
    rows = (await session.execute(text("""
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, c.relkind,
               has_table_privilege(current_user, c.oid, 'SELECT'),
               ARRAY(SELECT a.attname FROM pg_attribute a
                     WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
                       AND has_column_privilege(current_user,c.oid,a.attnum,'UPDATE'))
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname = ANY(:names)
    """), {"names": names})).all()
    for name, *status in rows:
        cache["status"][name] = tuple(status)
    policies = (await session.execute(text("""
        SELECT tablename, permissive, roles, cmd, qual, with_check FROM pg_policies
        WHERE schemaname='public' AND tablename = ANY(:names)
    """), {"names": names})).all()
    for name, *policy in policies:
        cache["policies"].setdefault(name, []).append(tuple(policy))
    indexes = (await session.execute(text("""
        SELECT t.relname, array_agg(a.attname ORDER BY k.ord)
        FROM pg_index i JOIN pg_class t ON t.oid=i.indrelid JOIN pg_namespace n ON n.oid=t.relnamespace
        CROSS JOIN LATERAL unnest(i.indkey::smallint[]) WITH ORDINALITY AS k(attnum, ord)
        JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=k.attnum
        WHERE n.nspname='public' AND t.relname = ANY(:names) AND i.indisunique AND i.indisvalid
          AND i.indisready AND i.indimmediate AND i.indpred IS NULL AND i.indexprs IS NULL
          AND k.ord <= i.indnkeyatts
        GROUP BY t.relname, i.indexrelid
    """), {"names": names})).all()
    for name, columns in indexes:
        cache["indexes"].setdefault(name, []).append(list(columns or []))
    try:
        from app.db.session import get_qa_readonly_engine
        from app.modules.qa.readonly import scope_readonly_conn

        async with get_qa_readonly_engine().connect() as conn, conn.begin():
            await scope_readonly_conn(conn, oid)
            ro_user = await conn.scalar(text("SELECT current_user"))
            visible_rows = (await conn.execute(text("""
                SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='public' AND c.relname = ANY(:names)
            """), {"names": names})).scalars().all()
            visible_set = set(visible_rows)
            grants = (await conn.execute(text("""
                SELECT c.relname, a.attname
                FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                JOIN pg_attribute a ON a.attrelid=c.oid
                WHERE n.nspname='public' AND c.relname = ANY(:names)
                  AND a.attnum>0 AND NOT a.attisdropped
                  AND has_column_privilege(current_user, c.oid, a.attname, 'SELECT')
            """), {"names": names})).all()
        for name in names:
            cache["grants"][name] = set()
        for name, column in grants:
            cache["grants"].setdefault(name, set()).add(column)
        uncommitted_managed = [
            name for name in (set(cache["status"]) - visible_set) if name.startswith(f"ont_m_{oid}_")
        ]
        if uncommitted_managed and ro_user:
            local_grants = (await session.execute(text("""
                SELECT c.relname, a.attname
                FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                JOIN pg_attribute a ON a.attrelid=c.oid
                WHERE n.nspname='public' AND c.relname = ANY(:names)
                  AND a.attnum>0 AND NOT a.attisdropped
                  AND has_column_privilege(:ro, c.oid, a.attname, 'SELECT')
            """), {"names": uncommitted_managed, "ro": ro_user})).all()
            for name, column in local_grants:
                cache["grants"].setdefault(name, set()).add(column)
        cache["grants_loaded"] = True
    except Exception:
        cache["grants_loaded"] = False
    return cache


async def inspect_table(session, name, *, inspector=None, guards=None):
    import app.db.models  # noqa: F401
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", name) or name in Base.metadata.tables:
        raise invalid("只能绑定非平台的 public 业务表")
    if guards is None or "status" not in guards:
        status = (await session.execute(text("""
            SELECT c.relrowsecurity, c.relforcerowsecurity, c.relkind,
                   has_table_privilege(current_user, c.oid, 'SELECT'),
                   ARRAY(SELECT a.attname FROM pg_attribute a
                         WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
                           AND has_column_privilege(current_user,c.oid,a.attnum,'UPDATE'))
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relname=:name
        """), {"name": name})).one_or_none()
        policies = (await session.execute(text("""
            SELECT permissive, roles, cmd, qual, with_check FROM pg_policies
            WHERE schemaname='public' AND tablename=:name
        """), {"name": name})).all()
    else:
        status = guards["status"].get(name)
        policies = guards["policies"].get(name, [])
    if not status or not all(status[:2]) or status[2] not in ('r', b'r') or not status[3] or len(policies) != 1:
        raise invalid("业务表必须存在、可读取且启用强制工作空间 RLS")
    permissive, roles, cmd, qual, check = policies[0]
    if permissive != 'PERMISSIVE' or list(roles) != ['public'] or cmd != 'ALL' or not policy_safe(qual) or not policy_safe(check):
        raise invalid("业务表必须仅配置标准工作空间隔离策略")
    conn = await session.connection()
    try:
        table = await conn.run_sync(lambda sync: Table(name, MetaData(), autoload_with=inspector if inspector is not None else sync))
    except Exception:
        raise invalid("无法读取本机业务表结构") from None
    if not {'id', 'ontology_id'} <= set(table.c.keys()):
        raise invalid("业务表缺少内部行 id 或 ontology_id")
    if not table.c.id.primary_key or not isinstance(table.c.id.type, Integer):
        raise invalid("业务表内部行 id 必须是整数主键")
    return table, frozenset(status[4])


async def validate_binding(session, obj, name, reads, writes, *, sources=None, database=None, inspector=None, guards=None):
    if obj.status != ObjectStatus.published or obj.source_table not in (name, f"public.{name}") or not obj.datasource_name:
        raise invalid("对象须已发布并明确映射到此源表和数据连接")
    if sources is None:
        source = await session.scalar(select(Datasource).where(Datasource.ontology_id == obj.ontology_id, (Datasource.code == obj.datasource_name) | (Datasource.name == obj.datasource_name)))
    else:
        matches = [source for source in sources if source.ontology_id == obj.ontology_id
                   and obj.datasource_name in (source.code, source.name)]
        source = matches[0] if len(matches) == 1 else None
    if database is None:
        database = await session.scalar(text("SELECT current_database()"))
    is_managed_internal = (
        source is not None
        and bool(getattr(source, "internal", False))
        and (source.host or "").strip().lower() == "platform-managed"
        and source.code == f"DS-MANAGED-{obj.ontology_id}"
    )
    if not source or source.type != DsType.postgresql or (not is_managed_internal and source.database != database):
        raise invalid("仅支持与本应用同库的 PostgreSQL 数据源")
    try:
        settings = get_settings()
        main = make_url(settings.database_url)
        ro_raw = settings.qa_readonly_database_url or (settings.database_url if settings.env == "dev" else "")
        readonly = make_url(ro_raw)
        norm_host = lambda h: "127.0.0.1" if (h or "").strip().lower() in ("localhost", "127.0.0.1", "::1") else (h or "").strip().lower()
        if (norm_host(main.host), main.port or 5432, main.database) != (norm_host(readonly.host), readonly.port or 5432, readonly.database):
            raise ValueError()
        if not is_managed_internal and (norm_host(source.host), source.port or 5432, source.database) != (norm_host(main.host), main.port or 5432, main.database):
            raise ValueError()
    except Exception:
        raise invalid("问数只读连接必须指向应用本库") from None
    if not isinstance(reads, list) or not isinstance(writes, list) or len(reads) > 100 or len(writes) > 100 or any(not isinstance(v, str) for v in reads + writes):
        raise invalid("字段配置无效")
    if len(set(reads)) != len(reads) or len(set(writes)) != len(writes) or not set(writes) <= set(reads):
        raise invalid("写字段须为读取字段的子集且不能重复")
    table, update_columns = await inspect_table(session, name, inspector=inspector, guards=guards)
    column = lambda p: p.backing_column or p.source_column
    from app.modules.qa.object_source import primary_property
    primary = primary_property(obj)
    if primary is None or column(primary) not in reads:
        raise invalid("须显式授权读取已发布对象的主键属性")
    if column(primary) not in table.c or not isinstance(table.c[column(primary)].type, String | Integer):
        raise invalid("对象主键须映射到文本或整数列")
    private = {column(p) for p in obj.properties if p.is_sensitive or p.visibility == 'hidden'}
    mapped = {column(p) for p in obj.properties if column(p) and column(p) not in private and not p.transform}
    protected = {column(p) for p in obj.properties if p.is_pk or p.api_name == obj.pk_property or p.is_sensitive or p.visibility == 'hidden'}
    writable = {column(p) for p in obj.properties if column(p) and column(p) not in protected and not p.transform}
    if not set(reads) <= mapped or not set(writes) <= writable or not set(reads) <= set(table.c.keys()):
        raise invalid("字段须对应对象已发布的非敏感属性")
    if set(writes) & {'id', 'code', 'ontology_id', 'lock_version', 'updated_at', 'created_by'}:
        raise invalid("身份和系统字段不能写入")
    if writes and not (set(writes) | {'lock_version', 'updated_at'}) <= update_columns:
        raise invalid("写入需要所选字段及 lock_version、updated_at 的更新权限")
    if guards is not None and guards.get("grants_loaded"):
        granted = guards["grants"].get(name, set())
        if not (set(reads) | {'id', 'ontology_id'}) <= granted:
            raise invalid("问数只读账号缺少所选字段的 SELECT 权限，请管理员先授予后重试")
    else:
        from app.db.session import get_qa_readonly_engine
        from app.modules.qa.readonly import scope_readonly_conn
        try:
            async with get_qa_readonly_engine().connect() as conn, conn.begin():
                await scope_readonly_conn(conn, obj.ontology_id)
                grants = (await conn.execute(text("""
                    SELECT a.attname, has_column_privilege(current_user, c.oid, a.attname, 'SELECT')
                    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    JOIN pg_attribute a ON a.attrelid=c.oid
                    WHERE n.nspname='public' AND c.relname=:name AND a.attnum > 0 AND NOT a.attisdropped
                """), {"name": name})).all()
                granted = {field for field, allowed in grants if allowed}
                if not (set(reads) | {'id', 'ontology_id'}) <= granted:
                    raise invalid("问数只读账号缺少所选字段的 SELECT 权限，请管理员先授予后重试")
        except AppError:
            raise
        except Exception:
            raise invalid("无法验证问数只读账号的源表权限，请检查只读连接配置") from None
    return table


async def validate_supplementary(session, obj, main, reads, spec, *, inspector=None, guards=None):
    """Validate an explicitly mapped 1:1 table on every save and load."""
    if not isinstance(spec, dict) or set(spec) != {"table", "mainKey", "joinKey", "fields"}:
        raise invalid("补充表配置不完整")
    name, main_key, join_key, fields = (spec[k] for k in ("table", "mainKey", "joinKey", "fields"))
    if not all(isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,62}", v) for v in (name, main_key, join_key)):
        raise invalid("补充表及关联字段名称无效")
    if name == main.name or main_key not in reads or main_key not in main.c:
        raise invalid("主表关联字段须是已授权读取的字段，补充表须不同于主表")
    if not isinstance(fields, dict) or not fields or len(fields) > 100 or not all(isinstance(k, str) and isinstance(v, str) for k, v in fields.items()):
        raise invalid("请选择补充表字段映射")
    table, _ = await inspect_table(session, name, inspector=inspector, guards=guards)
    if join_key not in table.c or type(main.c[main_key].type) is not type(table.c[join_key].type):
        raise invalid("关联字段不存在或类型不一致")
    # Hold PostgreSQL ACCESS SHARE locks through validation and the caller's read transaction.
    await session.execute(select(main.c[main_key]).limit(0))
    await session.execute(select(table.c[join_key]).limit(0))
    if guards is None or "indexes" not in guards:
        indexes = (await session.execute(text("""
            SELECT array_agg(a.attname ORDER BY k.ord)
            FROM pg_index i JOIN pg_class t ON t.oid=i.indrelid JOIN pg_namespace n ON n.oid=t.relnamespace
            CROSS JOIN LATERAL unnest(i.indkey::smallint[]) WITH ORDINALITY AS k(attnum, ord)
            JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=k.attnum
            WHERE n.nspname='public' AND t.relname=:name AND i.indisunique AND i.indisvalid
              AND i.indisready AND i.indimmediate AND i.indpred IS NULL AND i.indexprs IS NULL
              AND k.ord <= i.indnkeyatts
            GROUP BY i.indexrelid
        """), {"name": name})).scalars().all()
    else:
        indexes = guards["indexes"].get(name, [])
    if not any(set(index) in ({join_key}, {"ontology_id", join_key}) and len(index) == len(set(index)) for index in indexes):
        raise invalid("补充表关联字段缺少数据库唯一约束；一对多请建子对象及关系")
    props = {p.api_name: p for p in obj.properties}
    private = {p.backing_column or p.source_column for p in obj.properties if p.is_sensitive or p.visibility == "hidden"}
    if len(set(fields.values())) != len(fields):
        raise invalid("补充表字段不能重复映射")
    for api, column in fields.items():
        prop = props.get(api)
        if not prop or prop.is_pk or prop.api_name == obj.pk_property or prop.is_sensitive or prop.visibility == "hidden" or prop.transform or (prop.backing_column or prop.source_column) != column or column not in table.c or column in private or column in {"id", "ontology_id"}:
            raise invalid("补充字段须对应已发布对象的公开属性和明确来源列")
    needed = {join_key, "ontology_id"} | set(fields.values())
    if guards is not None and guards.get("grants_loaded"):
        if not needed <= guards["grants"].get(name, set()):
            raise invalid("只读账号缺少补充表关联字段或投影字段的 SELECT 权限")
    else:
        from app.db.session import get_qa_readonly_engine
        from app.modules.qa.readonly import scope_readonly_conn
        try:
            async with get_qa_readonly_engine().connect() as conn, conn.begin():
                await scope_readonly_conn(conn, obj.ontology_id)
                grants = (await conn.execute(text("""
                    SELECT a.attname, has_column_privilege(current_user,c.oid,a.attname,'SELECT')
                    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    JOIN pg_attribute a ON a.attrelid=c.oid
                    WHERE n.nspname='public' AND c.relname=:name AND a.attnum>0 AND NOT a.attisdropped
                """), {"name": name})).all()
                if not needed <= {col for col, allowed in grants if allowed}:
                    raise invalid("只读账号缺少补充表关联字段或投影字段的 SELECT 权限")
        except AppError:
            raise
        except Exception:
            raise invalid("无法验证补充表只读权限") from None
    return table


async def load_bindings(session, oid, *, include_supplementary=True):
    from app.common.sql_guard import GovernedTable, InheritVia
    from sqlalchemy.orm import undefer
    has_extra = include_supplementary and await session.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('public.governed_binding') AND attname='supplementary' AND NOT attisdropped)"))
    if include_supplementary:
        stmt = select(GovernedBinding).where(GovernedBinding.ontology_id == oid)
        if has_extra:
            stmt = stmt.options(undefer(GovernedBinding.supplementary))
        rows = list(await session.scalars(stmt.execution_options(populate_existing=True)))
    else:
        # Discover physical sources without expiring supplementary JSON already loaded by configuration callers.
        stmt = select(GovernedBinding.object_code, GovernedBinding.table_name,
                      GovernedBinding.read_columns, GovernedBinding.write_columns).where(GovernedBinding.ontology_id == oid)
        rows = list(await session.execute(stmt))
    objects = {obj.code: obj for obj in await session.scalars(
        select(ObjectType).where(ObjectType.ontology_id == oid,
                                 ObjectType.code.in_([row.object_code for row in rows])).execution_options(populate_existing=True)
    )} if rows else {}
    labels = {obj.datasource_name for obj in objects.values() if obj.datasource_name}
    sources = list(await session.scalars(select(Datasource).where(
        Datasource.ontology_id == oid, Datasource.code.in_(labels) | Datasource.name.in_(labels)
    ).execution_options(populate_existing=True))) if labels else []
    sources_by_name = {}
    for source in sources:
        for label in {source.code, source.name}:
            sources_by_name.setdefault(label, []).append(source)
    database = await session.scalar(text("SELECT current_database()")) if rows else None
    conn = await session.connection() if rows else None
    inspector = await conn.run_sync(inspect) if conn is not None else None
    from app.modules.data.object_composition import source_specs
    guard_names = {row.table_name for row in rows}
    if has_extra:
        guard_names.update(
            source["table"] for row in rows if row.supplementary for source in source_specs(row.supplementary)
            if isinstance(source, dict) and isinstance(source.get("table"), str)
        )
    guards = await load_guard_cache(session, oid, guard_names) if rows else None
    main_tables = {row.table_name for row in rows}
    result = {}
    blocked = set()
    extras = {}
    invalid_extras = set()
    for row in rows:
        blocked.add(row.object_code)
        obj = objects.get(row.object_code)
        if not obj:
            continue
        try:
            table = await validate_binding(
                session, obj, row.table_name, row.read_columns, row.write_columns,
                sources=sources_by_name.get(obj.datasource_name, []), database=database, inspector=inspector,
                guards=guards,
            )
            allowed = set(row.read_columns) | {'id', 'ontology_id'}
            if row.write_columns:
                allowed |= {'lock_version', 'updated_at'}
            table = await conn.run_sync(lambda sync: Table(row.table_name, MetaData(), autoload_with=inspector, include_columns=allowed, resolve_fks=False))
            result[row.table_name] = GovernedTable(
                table, row.object_code, {key: table.c[key] for key in row.read_columns},
                field_of_prop={p.display_name: p.backing_column or p.source_column
                               for p in obj.properties if (p.backing_column or p.source_column) in row.read_columns},
                ontology_id=oid, write_columns=frozenset(row.write_columns), projection=frozenset(row.read_columns),
            )
        except (AppError, ValueError, TypeError):
            continue
    if not include_supplementary:
        return result, blocked

    from dataclasses import replace
    from app.modules.data.object_composition import composition, compose_binding, validate_composition

    local_sources = {g.object_type: g for g in result.values()}
    session.info["composition_local_sources"] = local_sources
    session.info["object_compositions"] = {}
    session.info["composition_templates"] = {}
    session.info["composition_source_scopes"] = {}
    session.info["composition_versions"] = {}
    for row in rows:
        spec = row.supplementary if has_extra else None
        if not spec:
            continue
        obj = objects.get(row.object_code)
        main = result.pop(row.table_name, None)
        if obj is None or main is None:
            invalid_extras.add(row.object_code)
            continue
        table, child = main.table, None
        try:
            if composition(spec):
                tables = await validate_composition(
                    session, obj, table, row.read_columns, row.write_columns, spec, inspector=inspector, guards=guards,
                    local_sources=local_sources,
                )
                if any(not source.get("objectType") and (extra.name in main_tables or extra.name in result)
                       for source, extra in zip(spec["sources"], tables)):
                    raise invalid("补充表已绑定其他对象")
                main = replace(compose_binding(obj, table, row.read_columns, spec, tables), write_columns=frozenset(row.write_columns))
                session.info.setdefault("object_compositions", {})[row.object_code] = spec
                session.info["composition_templates"][row.object_code] = (obj, table, row.read_columns, row.write_columns, spec, tables)
            else:
                extra = await validate_supplementary(
                    session, obj, table, row.read_columns, spec, inspector=inspector, guards=guards,
                )
                if extra.name in result or extra.name in main_tables:
                    raise invalid("补充表已绑定其他对象")
                cols = set(spec["fields"].values()) | {spec["joinKey"], "ontology_id"}
                extra = await conn.run_sync(lambda sync: Table(extra.name, MetaData(), autoload_with=inspector, include_columns=cols, resolve_fks=False))
                child = GovernedTable(extra, row.object_code, {}, inherit=InheritVia(local=extra.c[spec["joinKey"]], parent=main, parent_key=table.c[spec["mainKey"]]), ontology_id=oid, projection=frozenset(set(spec["fields"].values()) | {spec["joinKey"]}))
                extras[row.object_code] = (spec, child)
            result[row.table_name] = main
            if child is not None:
                result[child.name] = child
        except (AppError, ValueError, TypeError):
            invalid_extras.add(row.object_code)
    session.info["supplementary_bindings"] = extras
    session.info["supplementary_invalid"] = invalid_extras
    return result, blocked

"""Managed native PostgreSQL backing storage for forward-modeled ObjectTypes.

When an ObjectType is authored first (without an external source table), this module
auto-provisions or evolves a dedicated workspace-isolated physical table `public.ont_m_<oid>_<slug>`,
configures Force RLS (`rengu.ontology_id`), ensures a local Datasource record, maps every Property
to a physical column, and activates `GovernedBinding` for immediate read + Action CRUD.
"""

from __future__ import annotations

import hashlib
import re

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.ontology import require_ontology_id
from app.common.sql_guard import _GOVERNED, _invalidate_bound, load_governed_tables
from app.core import clock
from app.core.config import get_settings
from app.core.errors import AppError, NotFound
from app.db.dialects import get_adapter
from app.modules.data.governed_binding import invalid, validate_binding
from app.modules.data.models import (
    Datasource,
    DatasourceTable,
    DsStatus,
    DsSyncMode,
    DsType,
    GovernedBinding,
)
from app.modules.qa.object_source import primary_property
from app.modules.static.models import ObjectStatus, ObjectType

SYSTEM_COLUMNS = frozenset({"id", "code", "ontology_id", "lock_version", "created_at", "updated_at", "created_by"})


def is_local_platform_pg(host: str | None, port: int | None, database: str | None) -> bool:
    if (host or "").strip().lower() == "platform-managed":
        return True
    main = make_url(get_settings().database_url)
    norm = lambda h: "127.0.0.1" if (h or "").strip().lower() in ("localhost", "127.0.0.1", "::1") else (h or "").strip().lower()
    return (
        norm(host) == norm(main.host)
        and int(port or 5432) == int(main.port or 5432)
        and (database or "").strip() == (main.database or "").strip()
    )


def is_external_datasource(source: Datasource) -> bool:
    if source.type in (DsType.dm8, DsType.mysql, DsType.elasticsearch):
        return True
    if source.type == DsType.postgresql:
        return not is_local_platform_pg(source.host, source.port, source.database)
    return False


def managed_table_prefix(oid: int) -> str:
    return f"ont_m_{oid}_"


def is_managed_table_name(oid: int, source_table: str | None) -> bool:
    if not source_table:
        return False
    bare = source_table.removeprefix("public.")
    return bare.startswith(managed_table_prefix(oid)) and bool(re.fullmatch(r"[a-z][a-z0-9_]{0,62}", bare))


def build_managed_table_name(oid: int, obj: ObjectType) -> str:
    if is_managed_table_name(oid, obj.source_table):
        return (obj.source_table or "").removeprefix("public.")
    raw = re.sub(r"[^a-z0-9_]+", "_", (obj.api_name or obj.code or "obj").lower()).strip("_") or "obj"
    digest = hashlib.sha1(obj.code.encode("utf-8")).hexdigest()[:6]
    prefix = managed_table_prefix(oid)
    max_slug = max(4, 62 - len(prefix) - 7)
    return f"{prefix}{raw[:max_slug]}_{digest}"


def _pg_column_type(data_type: str | None, *, is_pk: bool = False) -> str:
    kind = (data_type or "string").strip().lower()
    if kind in ("int", "integer", "整数"):
        return "INTEGER"
    if is_pk:
        return "VARCHAR(255)"
    if kind in ("decimal", "number", "float", "double", "numeric", "金额", "小数", "数值", "百分比"):
        return "NUMERIC(18, 4)"
    if kind in ("bool", "boolean", "布尔"):
        return "BOOLEAN"
    if kind in ("date", "日期"):
        return "DATE"
    if kind in ("timestamp", "datetime", "时间", "日期时间"):
        return "TIMESTAMPTZ"
    if kind in ("json", "object", "array", "对象", "数组"):
        return "JSONB"
    if kind in ("long_text", "长文本"):
        return "TEXT"
    return "VARCHAR(255)"


def _safe_property_column(prop) -> str:
    for candidate in (prop.backing_column, prop.source_column, prop.api_name):
        if isinstance(candidate, str):
            cleaned = re.sub(r"[^a-z0-9_]+", "_", candidate.strip().lower()).strip("_")
            if cleaned and re.match(r"^[a-z]", cleaned):
                if cleaned in SYSTEM_COLUMNS:
                    cleaned = f"p_{cleaned}"
                return cleaned[:62]
    digest = hashlib.sha1((prop.api_name or "col").encode("utf-8")).hexdigest()[:8]
    return f"p_{digest}"


async def _ensure_local_datasource(session: AsyncSession, oid: int, actor_id: str, actor_name: str) -> Datasource:
    sources = list(await session.scalars(select(Datasource).where(Datasource.ontology_id == oid, Datasource.type == DsType.postgresql)))
    for ds in sources:
        if ds.code == f"DS-MANAGED-{oid}" or is_local_platform_pg(ds.host, ds.port, ds.database):
            if ds.code == f"DS-MANAGED-{oid}":
                ds.host = "platform-managed"
                ds.port = 0
                ds.database = "managed"
                ds.username = "managed"
                ds.internal = True
            return ds
    code = f"DS-MANAGED-{oid}"
    ds = Datasource(
        ontology_id=oid,
        code=code,
        name="平台托管存储",
        type=DsType.postgresql,
        host="platform-managed",
        port=0,
        database="managed",
        username="managed",
        password_enc=None,
        ssl=False,
        status=DsStatus.ok,
        last_test=None,
        owner=actor_name or actor_id,
        object_types=[],
        sync_mode=DsSyncMode.manual,
        sync_cron="-",
        sync_cron_text="",
        sync_window="全天",
        sync_cursor_field="-",
        sync_next_run=None,
        table_count=0,
        internal=True,
        created_on=clock.today(),
        note="平台自动托管的原生对象存储连接",
        created_by=actor_id,
    )
    session.add(ds)
    await session.flush()
    return ds


def _readonly_roles() -> list[str]:
    settings = get_settings()
    candidates: list[str] = ["qa_readonly"]
    if settings.qa_readonly_database_url:
        try:
            ro_user = make_url(settings.qa_readonly_database_url).username
            if ro_user and ro_user not in candidates:
                candidates.insert(0, ro_user)
        except Exception:
            pass
    return [role for role in candidates if re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,62}", role)]


async def provision_managed_object(
    session: AsyncSession,
    user,
    object_code: str,
    *,
    force_managed: bool = False,
    read_properties: list[str] | None = None,
    write_properties: list[str] | None = None,
) -> dict:
    import json

    oid = require_ontology_id(session)
    await get_adapter(session).xact_lock(session, f"governed.binding.{oid}")
    obj = await session.scalar(
        select(ObjectType).where(ObjectType.ontology_id == oid, ObjectType.code == object_code).with_for_update()
    )
    if obj is None:
        raise NotFound("对象不存在")
    if obj.status != ObjectStatus.published:
        raise invalid("请先保存并发布对象类型，再初始化托管存储")
    primary = primary_property(obj)
    if primary is None:
        raise AppError("请先为对象设置一个文本或整数主键属性", code="OBJECT_PRIMARY_KEY_REQUIRED", status_code=422)
    if obj.source_table and not is_managed_table_name(oid, obj.source_table) and not force_managed:
        raise AppError(
            f"对象已映射外部或自定义表 {obj.source_table}；如需切换为托管表，请先清空源表配置",
            code="MANAGED_STORAGE_CONFLICT",
            status_code=409,
        )

    table_name = build_managed_table_name(oid, obj)
    if table_name in _GOVERNED:
        raise invalid("托管表名与内置绑定冲突")

    ds = await _ensure_local_datasource(session, oid, user.id, user.name)

    used_cols: set[str] = set()
    read_columns: list[str] = []
    write_columns: list[str] = []
    cols_spec: list[dict[str, str]] = []
    pk_col = ""

    allowed_reads = set(read_properties) if read_properties is not None else None
    allowed_writes = set(write_properties) if write_properties is not None else None
    for prop in obj.properties:
        is_pk = bool(prop.is_pk or prop.api_name == obj.pk_property)
        col = _safe_property_column(prop)
        while col in used_cols:
            col = f"{col[:56]}_{len(used_cols)}"
        used_cols.add(col)
        pg_type = _pg_column_type(prop.data_type, is_pk=is_pk)
        cols_spec.append({"name": col, "type": pg_type})
        prop.source_column = col
        prop.backing_column = col
        if is_pk:
            pk_col = col
        if (not prop.is_sensitive and prop.visibility != "hidden" and not prop.transform
                and (allowed_reads is None or prop.api_name in allowed_reads)):
            read_columns.append(col)
            if not is_pk and col not in SYSTEM_COLUMNS and (allowed_writes is None or prop.api_name in allowed_writes):
                write_columns.append(col)

    if not pk_col or pk_col not in read_columns:
        raise invalid("对象主键属性须为公开可读取字段")
    if ((allowed_reads is not None and len(read_columns) != len(allowed_reads))
            or (allowed_writes is not None and len(write_columns) != len(allowed_writes))):
        raise invalid("托管授权范围与当前已发布可读写属性不一致，请重新核对")

    from app.modules.qa.readonly import reset_local_reads

    await reset_local_reads(session)
    ro_roles = _readonly_roles()
    await session.execute(
        text("SELECT public.rengu_provision_managed_table(:t, :pk, CAST(:cols AS jsonb), :ro)"),
        {
            "t": table_name,
            "pk": pk_col,
            "cols": json.dumps(cols_spec, ensure_ascii=False),
            "ro": ro_roles,
        },
    )

    existing_cols = set(
        await session.scalars(
            text(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = :t
                """
            ),
            {"t": table_name},
        )
    )

    obj.datasource_name = ds.code
    obj.source_table = f"public.{table_name}"
    if obj.display_name and obj.display_name not in (ds.object_types or []):
        ds.object_types = [*(ds.object_types or []), obj.display_name]

    ds_table = await session.scalar(
        select(DatasourceTable).where(
            DatasourceTable.ontology_id == oid,
            DatasourceTable.datasource_id == ds.id,
            DatasourceTable.schema_name == "public",
            DatasourceTable.name == table_name,
        )
    )
    now = clock.now()
    if ds_table is None:
        ds_table = DatasourceTable(
            ontology_id=oid,
            datasource_id=ds.id,
            seq=0,
            schema_name="public",
            name=table_name,
            object_type=obj.display_name,
            ref=obj.code,
            comment=f"{obj.display_name}（平台托管表）",
            row_count=0,
            col_count=len(existing_cols),
            meta_updated_at=now,
            created_by=user.id,
        )
        session.add(ds_table)
        ds.table_count = (ds.table_count or 0) + 1
    else:
        ds_table.object_type = obj.display_name
        ds_table.ref = obj.code
        ds_table.col_count = len(existing_cols)
        ds_table.meta_updated_at = now

    await session.flush()

    ro_user = ro_roles[0] if ro_roles else "qa_readonly"
    ro_exists = bool(await session.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": ro_user}))
    check_role = ro_user if ro_exists else await session.scalar(text("SELECT current_user"))
    grants = (
        await session.execute(
            text(
                """
                SELECT a.attname, has_column_privilege(:ro, c.oid, a.attname, 'SELECT')
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_attribute a ON a.attrelid = c.oid
                WHERE n.nspname = 'public' AND c.relname = :name AND a.attnum > 0 AND NOT a.attisdropped
                """
            ),
            {"ro": check_role, "name": table_name},
        )
    ).all()
    granted = {field for field, allowed in grants if allowed}
    await validate_binding(
        session,
        obj,
        table_name,
        read_columns,
        write_columns,
        sources=[ds],
        database=ds.database,
        guards={"grants_loaded": True, "grants": {table_name: granted}},
    )

    binding = await session.scalar(
        select(GovernedBinding)
        .where(GovernedBinding.ontology_id == oid, GovernedBinding.object_code == obj.code)
        .with_for_update()
    )
    if binding is None:
        binding = GovernedBinding(
            ontology_id=oid,
            object_code=obj.code,
            table_name=table_name,
            read_columns=read_columns,
            write_columns=write_columns,
        )
        session.add(binding)
    else:
        binding.table_name = table_name
        binding.read_columns = read_columns
        binding.write_columns = write_columns
    await session.flush()

    _invalidate_bound(session, oid)
    await load_governed_tables(session)
    return {
        "bound": True,
        "managed": True,
        "objectId": obj.code,
        "datasourceId": ds.code,
        "table": f"public.{table_name}",
        "readColumns": read_columns,
        "writeColumns": write_columns,
    }


async def sync_managed_object_if_bound(session: AsyncSession, user, object_code: str) -> bool:
    """When an already-managed ObjectType adds/edits properties, evolve its physical table & GovernedBinding."""
    oid = require_ontology_id(session)
    obj = await session.scalar(select(ObjectType).where(ObjectType.ontology_id == oid, ObjectType.code == object_code))
    if obj is None or obj.status != ObjectStatus.published or not is_managed_table_name(oid, obj.source_table):
        return False
    if primary_property(obj) is None:
        return False
    await get_adapter(session).xact_lock(session, f"governed.binding.{oid}")
    binding = await session.scalar(select(GovernedBinding).where(
        GovernedBinding.ontology_id == oid, GovernedBinding.object_code == object_code).with_for_update())
    if binding is None:
        return False
    # Changing a definition evolves the table; changes to the projection are made in the binding editor.
    public = [p for p in obj.properties if not p.is_sensitive and p.visibility != "hidden" and not p.transform]
    reads = [p.api_name for p in public if (p.backing_column or p.source_column) in binding.read_columns]
    writes = [p.api_name for p in public if not p.is_pk and p.api_name != obj.pk_property
              and (p.backing_column or p.source_column) in binding.write_columns]
    await provision_managed_object(session, user, object_code, read_properties=reads, write_properties=writes)
    return True

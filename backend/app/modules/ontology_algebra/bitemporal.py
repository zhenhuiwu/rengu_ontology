"""Unified Writeback Overlay & Bi-Temporal Object Instance State Ledger.

Provides:
1. Append-only bi-temporal state versioning (`[valid_from, valid_to)` + `recorded_at`) for
   governed (`local`) and user-editable mirror (`mirror`) ObjectTypes;
2. Active field-level writeback overlay tracking (`OntologyWritebackOverlay`) honoring
   `ObjectType.conflict_strategy` (`user_edit_wins` vs `latest_source_ts`);
3. OBDA-compatible `bitemporal_historical_source` so multi-hop `ObjectSet` `Traverse`,
   `Filter`, `SetOp`, and `GroupAggregate` push down to a single PostgreSQL query at any
   historical `asOf` timestamp;
4. Governance- and RLS-enforced timeline & checkpoint inspection for UI and AI agents.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    delete,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.common.auth import check_func, row_filter
from app.common.object_identity import property_binding
from app.common.ontology import require_ontology_id, set_ontology_scope
from app.common.row_filter import is_deny_all
from app.core import clock
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.schema import display_time
from app.db.session import get_sessionmaker
from app.modules.ontology_algebra.overlay_models import (
    OntologyBitemporalVersion,
    OntologyWritebackOverlay,
)
from app.modules.qa.object_source import ObjectSource, TYPES, primary_property
from app.modules.static.models import ConflictStrategy, ObjectType

DEFAULT_BASELINE_START = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)


async def bitemporal_tables_ready(session) -> bool:
    info = getattr(session, "info", None)
    if isinstance(info, dict) and "bitemporal_tables_ready" in info:
        return bool(info["bitemporal_tables_ready"])
    ready = bool(
        await session.scalar(text("SELECT to_regclass('public.ontology_bitemporal_version') IS NOT NULL"))
    )
    if isinstance(info, dict):
        info["bitemporal_tables_ready"] = ready
    return ready

OP_LABELS: dict[str, str] = {
    "baseline": "初始基线",
    "create": "新建实例",
    "modify": "属性修改",
    "delete": "删除实例",
    "link": "建立关联",
    "unlink": "解除关联",
}

SOURCE_LABELS: dict[str, str] = {
    "baseline": "平台受控基线",
    "action_writeback": "业务动作写回",
    "mirror_overlay": "镜像本地覆盖",
    "data_import": "受控数据导入",
}


def json_scalar(value: Any) -> Any:
    if value is None or type(value) in (str, int, bool, float):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [json_scalar(x) for x in value]
    if isinstance(value, dict):
        return {str(k): json_scalar(v) for k, v in value.items()}
    return str(value)


def _ensure_utc(dt: Any, fallback: datetime) -> datetime:
    if isinstance(dt, datetime):
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    if isinstance(dt, str):
        try:
            parsed = datetime.fromisoformat(dt)
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            return fallback
    return fallback


def _pk_column_name(obj: ObjectType, governed) -> str | None:
    primary = primary_property(obj)
    if primary is None:
        return None
    col = property_binding(primary, governed)
    if col and col in governed.table.c:
        return col
    return None


def _serialize_governed_row(obj: ObjectType, governed, row_map: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for col in governed.table.c:
        if col.name in row_map:
            payload[col.name] = json_scalar(row_map[col.name])
    for prop in obj.properties:
        if prop.is_sensitive or prop.visibility == "hidden" or prop.transform:
            continue
        col_name = property_binding(prop, governed)
        if col_name and col_name in row_map and prop.api_name not in payload:
            payload[prop.api_name] = json_scalar(row_map[col_name])
    return payload


def _extract_public_api_values(obj: ObjectType, governed, row_map: dict[str, Any] | None) -> dict[str, Any]:
    if not row_map:
        return {}
    out: dict[str, Any] = {}
    for prop in obj.properties:
        if prop.is_sensitive or prop.visibility == "hidden" or prop.transform:
            continue
        col_name = property_binding(prop, governed)
        if col_name and col_name in row_map:
            out[prop.api_name] = json_scalar(row_map[col_name])
        elif prop.api_name in row_map:
            out[prop.api_name] = json_scalar(row_map[prop.api_name])
    return out


def _compute_changed_fields(
    before_api: dict[str, Any],
    after_api: dict[str, Any],
    *,
    op: str,
) -> dict[str, dict[str, Any]]:
    if op == "create":
        return {
            api: {"before": None, "after": val}
            for api, val in after_api.items()
            if val is not None and val != ""
        }
    if op == "delete":
        return {
            api: {"before": val, "after": None}
            for api, val in before_api.items()
            if val is not None and val != ""
        }
    diff: dict[str, dict[str, Any]] = {}
    for api in dict.fromkeys([*before_api.keys(), *after_api.keys()]):
        b_val = before_api.get(api)
        a_val = after_api.get(api)
        if type(b_val) is not type(a_val) or b_val != a_val:
            diff[api] = {"before": b_val, "after": a_val}
    return diff


async def ensure_governed_baseline_in_tx(
    session,
    obj: ObjectType,
    governed,
    *,
    before_time: datetime | None = None,
    exclude_pks: set[str] | None = None,
) -> int:
    """Idempotently capture baseline snapshots for any unrecorded rows in a local governed table."""
    if session.info.get("scenario_capture") is not None:
        return 0
    if governed is None or governed.storage_kind != "local" or governed.source_sql:
        return 0
    if not await bitemporal_tables_ready(session):
        return 0
    pk_col_name = _pk_column_name(obj, governed)
    if not pk_col_name:
        return 0

    oid = require_ontology_id(session)
    existing_pks = set(
        await session.scalars(
            select(OntologyBitemporalVersion.object_pk)
            .where(
                OntologyBitemporalVersion.ontology_id == oid,
                OntologyBitemporalVersion.object_code == obj.code,
            )
            .distinct()
        )
    )

    stmt = select(governed.table)
    if "ontology_id" in governed.table.c:
        stmt = stmt.where(governed.table.c.ontology_id == oid)
    rows = (await session.execute(stmt)).mappings().all()
    if not rows:
        return 0

    now_utc = clock.now()
    ceiling = (before_time - timedelta(seconds=2)) if before_time is not None else now_utc

    to_insert: list[dict[str, Any]] = []
    for raw in rows:
        pk_raw = raw.get(pk_col_name)
        if pk_raw is None:
            continue
        pk_str = str(pk_raw)
        if pk_str in existing_pks or (exclude_pks and pk_str in exclude_pks):
            continue
        existing_pks.add(pk_str)
        row_created = _ensure_utc(raw.get("created_at"), DEFAULT_BASELINE_START)
        v_from = min(row_created, ceiling)
        to_insert.append(
            {
                "ontology_id": oid,
                "object_code": obj.code,
                "object_pk": pk_str,
                "payload": _serialize_governed_row(obj, governed, dict(raw)),
                "changed_fields": {},
                "is_deleted": False,
                "valid_from": v_from,
                "valid_to": None,
                "recorded_at": v_from,
                "source_kind": "baseline",
                "op": "baseline",
                "action_type_code": None,
                "source_ref": None,
                "actor_code": str(raw.get("created_by")) if raw.get("created_by") else "system",
            }
        )

    if not to_insert:
        return 0

    ins = pg_insert(OntologyBitemporalVersion).values(to_insert)
    await session.execute(ins.on_conflict_do_nothing())
    return len(to_insert)


async def ensure_bitemporal_baseline_committed(oid: int, obj: ObjectType, local) -> None:
    """Commit any missing baseline rows in an isolated transaction before opening REPEATABLE READ."""
    if local is None or local.storage_kind != "local" or local.source_sql:
        return
    pk_col_name = _pk_column_name(obj, local)
    if not pk_col_name:
        return

    sessionmaker = get_sessionmaker()
    async with sessionmaker() as seed_session:
        await set_ontology_scope(seed_session, oid, load_data_bindings=False)
        async with seed_session.begin():
            inserted = await ensure_governed_baseline_in_tx(seed_session, obj, local)
            if not inserted:
                return


async def record_governed_writeback(
    session,
    user,
    obj: ObjectType,
    governed,
    *,
    op: str,
    object_pk: str,
    before_row: dict[str, Any] | None,
    after_row: dict[str, Any] | None,
    action_type_code: str | None = None,
    action_run_code: str | None = None,
) -> None:
    """Atomically record a governed table action mutation in Bi-Temporal Ledger + Writeback Overlay."""
    if (capture := session.info.get("scenario_capture")) is not None:
        capture(obj, object_pk, op, _extract_public_api_values(obj, governed, before_row) if before_row is not None else None,
                _extract_public_api_values(obj, governed, after_row) if after_row is not None else None)
        return
    if governed is None or governed.storage_kind != "local" or governed.source_sql:
        return
    if not await bitemporal_tables_ready(session):
        return
    oid = require_ontology_id(session)
    edited_now = clock.now()

    await ensure_governed_baseline_in_tx(
        session,
        obj,
        governed,
        before_time=edited_now,
        exclude_pks={str(object_pk)},
    )

    open_ver = await session.scalar(
        select(OntologyBitemporalVersion)
        .where(
            OntologyBitemporalVersion.ontology_id == oid,
            OntologyBitemporalVersion.object_code == obj.code,
            OntologyBitemporalVersion.object_pk == str(object_pk),
            OntologyBitemporalVersion.valid_to.is_(None),
        )
        .with_for_update()
    )
    if open_ver is not None:
        if edited_now <= open_ver.valid_from:
            edited_now = open_ver.valid_from + timedelta(milliseconds=10)
        open_ver.valid_to = edited_now
        await session.flush()
    elif op != "create" and before_row is not None:
        row_created = _ensure_utc(before_row.get("created_at"), DEFAULT_BASELINE_START)
        v_from = min(row_created, edited_now - timedelta(seconds=2))
        session.add(
            OntologyBitemporalVersion(
                ontology_id=oid,
                object_code=obj.code,
                object_pk=str(object_pk),
                payload=_serialize_governed_row(obj, governed, before_row),
                changed_fields={},
                is_deleted=False,
                valid_from=v_from,
                valid_to=edited_now,
                recorded_at=v_from,
                source_kind="baseline",
                op="baseline",
                action_type_code=None,
                source_ref=None,
                actor_code=str(before_row.get("created_by")) if before_row.get("created_by") else "system",
            )
        )
        await session.flush()

    before_api = _extract_public_api_values(obj, governed, before_row)
    after_api = _extract_public_api_values(obj, governed, after_row)
    changed_fields = _compute_changed_fields(before_api, after_api, op=op)

    is_deleted = op == "delete"
    payload = (
        _serialize_governed_row(obj, governed, after_row)
        if after_row is not None
        else (_serialize_governed_row(obj, governed, before_row) if before_row is not None else {})
    )
    actor_label = f"{getattr(user, 'name', '') or getattr(user, 'id', '')}".strip() or getattr(user, "id", None)

    session.add(
        OntologyBitemporalVersion(
            ontology_id=oid,
            object_code=obj.code,
            object_pk=str(object_pk),
            payload=payload,
            changed_fields=changed_fields,
            is_deleted=is_deleted,
            valid_from=edited_now,
            valid_to=None,
            recorded_at=edited_now,
            source_kind="action_writeback",
            op=op,
            action_type_code=action_type_code,
            source_ref=action_run_code,
            actor_code=actor_label[:128] if actor_label else None,
        )
    )

    existing_overlay = await session.scalar(
        select(OntologyWritebackOverlay)
        .where(
            OntologyWritebackOverlay.ontology_id == oid,
            OntologyWritebackOverlay.object_code == obj.code,
            OntologyWritebackOverlay.object_pk == str(object_pk),
        )
        .with_for_update()
    )
    prev_base = dict(existing_overlay.base_values) if existing_overlay and isinstance(existing_overlay.base_values, dict) else {}
    prev_fields = dict(existing_overlay.field_values) if existing_overlay and isinstance(existing_overlay.field_values, dict) else {}

    effective_op = op
    if op == "delete":
        merged_fields: dict[str, Any] = {}
        merged_base = {**before_api, **prev_base}
    elif op == "create":
        merged_fields = dict(after_api)
        merged_base = {}
    else:
        if not changed_fields and existing_overlay is not None:
            return
        merged_fields = {**prev_fields, **{k: v["after"] for k, v in changed_fields.items()}}
        if existing_overlay is not None and existing_overlay.op == "create":
            effective_op = "create"
            merged_base = {}
        else:
            merged_base = dict(prev_base)
            for k, v in changed_fields.items():
                if k not in merged_base:
                    merged_base[k] = v["before"]

    if existing_overlay is None:
        session.add(
            OntologyWritebackOverlay(
                ontology_id=oid,
                object_code=obj.code,
                object_pk=str(object_pk),
                storage_kind="local",
                op=effective_op,
                field_values=merged_fields,
                base_values=merged_base,
                action_type_code=action_type_code,
                action_run_code=action_run_code,
                actor_code=actor_label[:128] if actor_label else None,
                updated_at=edited_now,
            )
        )
    else:
        existing_overlay.storage_kind = "local"
        existing_overlay.op = effective_op
        existing_overlay.field_values = merged_fields
        existing_overlay.base_values = merged_base
        existing_overlay.action_type_code = action_type_code
        existing_overlay.action_run_code = action_run_code
        existing_overlay.actor_code = actor_label[:128] if actor_label else None
        existing_overlay.updated_at = edited_now


async def record_mirror_writeback(
    session,
    user,
    obj: ObjectType,
    *,
    op_cn: str,
    object_pk: str,
    before_payload: dict[str, Any] | None,
    after_payload: dict[str, Any] | None,
    action_type_code: str | None = None,
    action_run_code: str | None = None,
    edited_now: datetime | None = None,
) -> None:
    """Record user-editable external mirror overrides (`user_edit_wins`) into unified ledger."""
    capture = session.info.get("scenario_capture")
    if capture is None and not await bitemporal_tables_ready(session):
        return
    oid = require_ontology_id(session)
    now_ts = edited_now or clock.now()
    op = {"新建": "create", "修改": "modify", "删除": "delete"}.get(op_cn, "modify")

    col_to_api = {
        p.source_column: p.api_name
        for p in obj.properties
        if p.source_column and not p.is_sensitive and p.visibility != "hidden" and not p.transform
    }
    before_api = {
        api: json_scalar((before_payload or {}).get(col))
        for col, api in col_to_api.items()
        if before_payload and col in before_payload
    }
    after_api = {
        api: json_scalar((after_payload or {}).get(col))
        for col, api in col_to_api.items()
        if after_payload and col in after_payload
    }
    if capture is not None:
        capture(obj, object_pk, op, before_api if before_payload is not None else None,
                after_api if after_payload is not None else None)
        return
    changed_fields = _compute_changed_fields(before_api, after_api, op=op)

    open_ver = await session.scalar(
        select(OntologyBitemporalVersion)
        .where(
            OntologyBitemporalVersion.ontology_id == oid,
            OntologyBitemporalVersion.object_code == obj.code,
            OntologyBitemporalVersion.object_pk == str(object_pk),
            OntologyBitemporalVersion.valid_to.is_(None),
        )
        .with_for_update()
    )
    if open_ver is None and before_payload and op != "create":
        base_time = now_ts - timedelta(seconds=2)
        clean_before = {k: json_scalar(v) for k, v in before_payload.items() if not str(k).startswith("__rengu_")}
        session.add(
            OntologyBitemporalVersion(
                ontology_id=oid,
                object_code=obj.code,
                object_pk=str(object_pk),
                payload=clean_before,
                changed_fields={},
                is_deleted=False,
                valid_from=base_time,
                valid_to=now_ts,
                recorded_at=base_time,
                source_kind="baseline",
                op="baseline",
                actor_code="mirror",
            )
        )
    elif open_ver is not None:
        if now_ts <= open_ver.valid_from:
            now_ts = open_ver.valid_from + timedelta(milliseconds=10)
        open_ver.valid_to = now_ts
        await session.flush()

    clean_after = {
        k: json_scalar(v)
        for k, v in (after_payload or before_payload or {}).items()
        if not str(k).startswith("__rengu_")
    }
    actor_label = f"{getattr(user, 'name', '') or getattr(user, 'id', '')}".strip() or getattr(user, "id", None)
    session.add(
        OntologyBitemporalVersion(
            ontology_id=oid,
            object_code=obj.code,
            object_pk=str(object_pk),
            payload=clean_after,
            changed_fields=changed_fields,
            is_deleted=(op == "delete"),
            valid_from=now_ts,
            valid_to=None,
            recorded_at=now_ts,
            source_kind="mirror_overlay",
            op=op,
            action_type_code=action_type_code,
            source_ref=action_run_code,
            actor_code=actor_label[:128] if actor_label else None,
        )
    )

    existing_overlay = await session.scalar(
        select(OntologyWritebackOverlay)
        .where(
            OntologyWritebackOverlay.ontology_id == oid,
            OntologyWritebackOverlay.object_code == obj.code,
            OntologyWritebackOverlay.object_pk == str(object_pk),
        )
        .with_for_update()
    )
    prev_base = dict(existing_overlay.base_values) if existing_overlay and isinstance(existing_overlay.base_values, dict) else {}
    prev_fields = dict(existing_overlay.field_values) if existing_overlay and isinstance(existing_overlay.field_values, dict) else {}

    merged_fields = {} if op == "delete" else {**prev_fields, **{k: v["after"] for k, v in changed_fields.items()}}
    merged_base = dict(prev_base)
    for k, v in changed_fields.items():
        if k not in merged_base:
            merged_base[k] = v["before"]

    if existing_overlay is None:
        session.add(
            OntologyWritebackOverlay(
                ontology_id=oid,
                object_code=obj.code,
                object_pk=str(object_pk),
                storage_kind="mirror",
                op=op,
                field_values=merged_fields,
                base_values=merged_base,
                action_type_code=action_type_code,
                action_run_code=action_run_code,
                actor_code=actor_label[:128] if actor_label else None,
                updated_at=now_ts,
            )
        )
    else:
        existing_overlay.storage_kind = "mirror"
        existing_overlay.op = op
        existing_overlay.field_values = merged_fields
        existing_overlay.base_values = merged_base
        existing_overlay.action_type_code = action_type_code
        existing_overlay.action_run_code = action_run_code
        existing_overlay.actor_code = actor_label[:128] if actor_label else None
        existing_overlay.updated_at = now_ts


async def clear_mirror_overlays_on_source_priority(session, oid: int, object_code: str) -> None:
    """When `conflict_strategy == latest_source_ts`, mirror sync strips local overrides cleanly."""
    if not await bitemporal_tables_ready(session):
        return
    await session.execute(
        delete(OntologyWritebackOverlay).where(
            OntologyWritebackOverlay.ontology_id == oid,
            OntologyWritebackOverlay.object_code == object_code,
            OntologyWritebackOverlay.storage_kind == "mirror",
        )
    )


async def bitemporal_historical_source(session, obj: ObjectType, local, as_of: datetime, *, recorded_only=False) -> ObjectSource:
    """Build an OBDA-pushdown-capable `ObjectSource` at `as_of` from `ontology_bitemporal_version`."""
    oid = require_ontology_id(session)
    now_utc = datetime.now(UTC)
    if as_of.tzinfo is None or as_of > now_utc + timedelta(seconds=5):
        raise AppError("历史回放时间须带时区且不能晚于当前时间", code="HISTORY_TIME_INVALID", status_code=409)

    if recorded_only:
        # Backfilled baselines use a row's creation time and cannot establish when its values were observed.
        if not await bitemporal_tables_ready(session):
            raise AppError("该对象在版本发布前暂无已记录的写回历史", code="HISTORY_NOT_CAPTURED", status_code=409)
    else:
        await ensure_bitemporal_baseline_committed(oid, obj, local)

    cols: dict[str, str] = {}
    col_types: dict[str, Any] = {}
    for prop in obj.properties:
        col_name = property_binding(prop, local)
        if (
            col_name in (local.projection or ())
            and not prop.is_sensitive
            and prop.visibility != "hidden"
            and not prop.transform
        ):
            cols[prop.api_name] = col_name
            type_factory = TYPES.get(prop.data_type) or String
            col_types[col_name] = type_factory() if callable(type_factory) else type_factory

    for link in (local.links or {}).values():
        fk_name = getattr(link.local, "name", None)
        if fk_name and fk_name not in col_types and fk_name in local.table.c:
            col_types[fk_name] = local.table.c[fk_name].type

    primary = primary_property(obj)
    url = get_settings().qa_readonly_database_url
    if primary is None or primary.api_name not in cols or not url:
        raise AppError("历史回放对象缺少公开主键或只读连接配置", code="HISTORY_UNAVAILABLE", status_code=409)

    ver_tbl = Table(
        "ontology_bitemporal_version",
        MetaData(),
        Column("ontology_id", BigInteger),
        Column("object_code", String),
        Column("object_pk", String),
        Column("payload", JSONB),
        Column("is_deleted", Boolean),
        Column("valid_from", DateTime(timezone=True)),
        Column("valid_to", DateTime(timezone=True)),
        Column("recorded_at", DateTime(timezone=True)),
        Column("source_kind", String),
    )

    projection = [
        ver_tbl.c.payload[col_name].as_string().cast(sql_type).label(col_name)
        for col_name, sql_type in col_types.items()
    ]
    if local.scope_column and local.scope_column not in col_types:
        projection.append(ver_tbl.c.ontology_id.label(local.scope_column))

    statement = select(*projection).where(
        ver_tbl.c.ontology_id == oid,
        ver_tbl.c.object_code == obj.code,
        ver_tbl.c.is_deleted.is_(False),
        ver_tbl.c.valid_from <= as_of,
        or_(ver_tbl.c.valid_to.is_(None), ver_tbl.c.valid_to > as_of),
    )
    if recorded_only:
        statement = statement.where(ver_tbl.c.recorded_at <= as_of, ver_tbl.c.source_kind == "action_writeback")
    subquery = statement.subquery(f"bitemporal_{obj.code[:32]}")

    metadata = {
        "objectType": obj.code,
        "table": local.name,
        "sourceType": "PostgreSQL",
        "readMode": "history",
        "historyAsOf": as_of.isoformat(),
        "historyObservedAt": as_of.isoformat(),
        "consistency": "platform_published_history",
        "crossSourceSnapshot": False,
    }
    return ObjectSource(
        subquery,
        cols,
        cols[primary.api_name],
        url,
        obj.datasource_name or "",
        oid,
        storage_kind="history",
        source_metadata=metadata,
    )


def _ledger_fields(projected):
    return {p["api"]: p["name"] for obj in projected["objects"] for p in obj["properties"]
            if p.get("governanceMask", "none") == "none"}


async def read_object_bitemporal_ledger(
    session,
    user,
    object_code: str,
    *,
    object_id: str | None = None,
    limit: int = 40,
    history=None,
    allow_baseline: bool = True,
) -> dict[str, Any]:
    """Return RLS- and column-governance-filtered Writeback Overlay & Bi-Temporal Ledger."""
    from sqlalchemy.orm import selectinload

    from app.common.sql_guard import ensure_governed_tables, governed_tables
    from app.modules.governance.catalog import filter_catalog
    from app.modules.qa.explore_api import ExploreIn, _bind, _governance_access
    from app.modules.qa.readonly import shared_local_reads
    from app.modules.static.models import ObjectStatus

    check_func(user, "object-search", "view")
    oid = require_ontology_id(session)
    obj = await session.scalar(
        select(ObjectType)
        .where(ObjectType.ontology_id == oid, ObjectType.code == object_code, ObjectType.status == ObjectStatus.published)
        .options(selectinload(ObjectType.properties))
    )
    if obj is None:
        raise AppError("对象类型不存在", code="NOT_FOUND", status_code=404)

    await ensure_governed_tables(session)
    local = next(
        (g for g in governed_tables(oid, session).values() if g.object_type == object_code and g.projection is not None),
        None,
    )
    if history is not None:
        displayed, bound = await history.bind(session, user, object_code)
    else:
        _, bound = await _bind(session, object_code, allow_dm=True)
        displayed = obj
    candidates = [{"api": p.api_name, "name": p.display_name} for p in displayed.properties
                  if not p.is_sensitive and p.visibility != "hidden" and not p.transform
                  and (bound is None or p.api_name in bound.out)]
    projected = await filter_catalog(session, user, {"objects": [{"id": obj.code, "properties": candidates}]})
    visible_props = _ledger_fields(projected)
    primary = primary_property(displayed)
    if primary is None or primary.api_name not in visible_props:
        raise AppError("时间线需要当前对象及主键的明文读取权限", code="GOVERNANCE_DENIED", status_code=403)
    allowed_pks: set[str] | None = None
    if bound is not None:
        await _governance_access(session, user, bound, ExploreIn(with_facets=False),
                                 operation="read", property_keys=list(visible_props))
    rf = await row_filter(user, object_code)
    if rf is not None or history is not None:
        if bound is None or is_deny_all(rf):
            allowed_pks = set()
        else:
            stmt = await bound.stmt(user)
            id_q = stmt.with_only_columns(bound.id_col, maintain_column_froms=True).order_by(None)
            if object_id is not None:
                id_q = id_q.where(bound.id_col == bound.id_value(object_id)).limit(1)
            else:
                id_q = id_q.limit(5000)
            async with shared_local_reads(session), bound.read(session) as reader:
                allowed_pks = {str(r[0]) for r in (await reader.execute(id_q)).all() if r[0] is not None}

    strategy = obj.conflict_strategy or ConflictStrategy.latest_source_ts
    is_user_wins = strategy == ConflictStrategy.user_edit_wins
    strategy_code = "user_edit_wins" if is_user_wins else "latest_source_ts"
    strategy_label = (
        "用户编辑优先（Writeback Overlay 覆盖保护）"
        if is_user_wins
        else "源系统优先（最新源状态对齐）"
    )
    storage_kind = local.storage_kind if local is not None else "external"

    if allowed_pks is not None and len(allowed_pks) == 0:
        return {
            "objectId": obj.code,
            "objectName": displayed.display_name,
            "storageKind": storage_kind,
            "conflictStrategy": strategy_code,
            "conflictStrategyLabel": strategy_label,
            "activeOverlays": [],
            "versions": [],
            "checkpoints": [],
        }

    if allow_baseline and history is None and local is not None and local.storage_kind == "local" and not local.source_sql:
        await ensure_bitemporal_baseline_committed(oid, obj, local)

    ov_stmt = select(OntologyWritebackOverlay).where(
        OntologyWritebackOverlay.ontology_id == oid,
        OntologyWritebackOverlay.object_code == object_code,
    )
    if object_id is not None:
        ov_stmt = ov_stmt.where(OntologyWritebackOverlay.object_pk == str(object_id))
    if allowed_pks is not None:
        ov_stmt = ov_stmt.where(OntologyWritebackOverlay.object_pk.in_(allowed_pks))
    ov_stmt = ov_stmt.order_by(OntologyWritebackOverlay.updated_at.desc(), OntologyWritebackOverlay.id.desc()).limit(limit)
    raw_overlays = [] if history is not None else list(await session.scalars(ov_stmt))

    active_overlays: list[dict[str, Any]] = []
    for ov in raw_overlays:
        fields_list = []
        f_vals = ov.field_values if isinstance(ov.field_values, dict) else {}
        b_vals = ov.base_values if isinstance(ov.base_values, dict) else {}
        for api, cur_val in f_vals.items():
            if api not in visible_props:
                continue
            if ov.op == "create" and cur_val is None:
                continue
            if ov.op == "modify" and b_vals and (api not in b_vals or b_vals.get(api) == cur_val):
                continue
            fields_list.append(
                {
                    "propertyName": visible_props[api],
                    "beforeValue": None if ov.op == "create" else b_vals.get(api),
                    "currentValue": cur_val,
                }
            )
        if not fields_list and ov.op not in ("create", "delete"):
            continue
        if ov.op == "create":
            ov_summary = "；".join(
                f"{f['propertyName']}：{f['currentValue'] if f['currentValue'] is not None else '空'}"
                for f in fields_list[:6]
            )
        else:
            ov_summary = "；".join(
                f"{f['propertyName']}：{f['beforeValue'] if f['beforeValue'] is not None else '空'} → {f['currentValue'] if f['currentValue'] is not None else '空'}"
                for f in fields_list[:6]
            )
        active_overlays.append(
            {
                "objectPk": ov.object_pk,
                "storageKind": ov.storage_kind,
                "op": ov.op,
                "opLabel": OP_LABELS.get(ov.op, ov.op),
                "changeSummary": ov_summary or OP_LABELS.get(ov.op, ov.op),
                "fields": fields_list,
                "actionRunCode": ov.action_run_code,
                "actor": ov.actor_code,
                "updatedAt": display_time(ov.updated_at, "timestamp"),
                "updatedAtIso": ov.updated_at.isoformat(),
            }
        )

    # Order versions with non-baseline mutations first or chronological DESC so real mutations never get pushed out by 100 baseline rows!
    ver_stmt = select(OntologyBitemporalVersion).where(
        OntologyBitemporalVersion.ontology_id == oid,
        OntologyBitemporalVersion.object_code == object_code,
    )
    if object_id is not None:
        ver_stmt = ver_stmt.where(OntologyBitemporalVersion.object_pk == str(object_id))
    if allowed_pks is not None:
        ver_stmt = ver_stmt.where(OntologyBitemporalVersion.object_pk.in_(allowed_pks))
    if history is not None:
        ver_stmt = ver_stmt.where(OntologyBitemporalVersion.recorded_at <= history.as_of,
                                  OntologyBitemporalVersion.valid_from <= history.as_of,
                                  OntologyBitemporalVersion.source_kind != "baseline")
    ver_stmt = ver_stmt.order_by(
        OntologyBitemporalVersion.recorded_at.desc(),
        OntologyBitemporalVersion.id.desc(),
    ).limit(max(limit, 60))
    raw_versions = list(await session.scalars(ver_stmt))

    versions_out: list[dict[str, Any]] = []
    checkpoints: list[dict[str, Any]] = []
    seen_asof: set[str] = set()
    earliest_baseline: datetime | None = None

    prev_start_by_end: dict[tuple[str, datetime], datetime] = {
        (v.object_pk, v.valid_to): v.valid_from
        for v in raw_versions
        if v.valid_to is not None
    }

    for ver in raw_versions:
        if ver.source_kind == "baseline":
            if earliest_baseline is None or ver.valid_from > earliest_baseline:
                earliest_baseline = ver.valid_from

        raw_changes = ver.changed_fields if isinstance(ver.changed_fields, dict) else {}
        changes_list = [
            {
                "propertyName": visible_props[api],
                "before": diff.get("before") if isinstance(diff, dict) else None,
                "after": diff.get("after") if isinstance(diff, dict) else None,
            }
            for api, diff in raw_changes.items()
            if api in visible_props
        ]

        # Step back by 1 second when interval allows, or exact midpoint for rapid sub-second edits
        prev_vf = prev_start_by_end.get((ver.object_pk, ver.valid_from))
        if prev_vf is not None and (ver.valid_from - prev_vf) <= timedelta(seconds=2):
            before_dt = prev_vf + (ver.valid_from - prev_vf) / 2
        else:
            before_dt = ver.valid_from - timedelta(seconds=1)
        before_iso = before_dt.isoformat()

        now_cap = history.as_of if history is not None else datetime.now(UTC)
        valid_to = ver.valid_to
        if history is not None and valid_to is not None and valid_to > now_cap:
            valid_to = None
        if valid_to is not None:
            after_dt = ver.valid_from + min(timedelta(seconds=1), (valid_to - ver.valid_from) / 2)
        else:
            after_dt = min(ver.valid_from + timedelta(seconds=1), now_cap)
            if after_dt < ver.valid_from:
                after_dt = ver.valid_from
        after_iso = after_dt.isoformat()
        vf_disp = display_time(ver.valid_from, "timestamp")
        ver_summary = "；".join(
            f"{c['propertyName']}：{c['before'] if c['before'] is not None else '空'} → {c['after'] if c['after'] is not None else '空'}"
            for c in changes_list[:6]
        )

        if ver.source_kind != "baseline":
            ref_tag = f" · {ver.source_ref}" if ver.source_ref else ""
            if before_iso not in seen_asof:
                seen_asof.add(before_iso)
                checkpoints.append(
                    {
                        "asOf": before_iso,
                        "kind": "before_action",
                        "label": f"变更前快照（{ver.object_pk} {OP_LABELS.get(ver.op, '变更')}前{ref_tag} · {vf_disp}）",
                    }
                )
            if after_iso not in seen_asof:
                seen_asof.add(after_iso)
                checkpoints.append(
                    {
                        "asOf": after_iso,
                        "kind": "after_action",
                        "label": f"变更生效时（{ver.object_pk} {OP_LABELS.get(ver.op, '变更')}后{ref_tag} · {vf_disp}）",
                    }
                )

        if len(versions_out) < limit:
            versions_out.append(
                {
                    "versionId": ver.id,
                    "objectPk": ver.object_pk,
                    "op": ver.op,
                    "opLabel": OP_LABELS.get(ver.op, ver.op),
                    "sourceKind": ver.source_kind,
                    "sourceLabel": SOURCE_LABELS.get(ver.source_kind, ver.source_kind),
                    "sourceRef": ver.source_ref,
                    "actor": ver.actor_code,
                    "isCurrent": valid_to is None and not ver.is_deleted,
                    "isDeleted": ver.is_deleted,
                    "changeSummary": ver_summary or OP_LABELS.get(ver.op, ver.op),
                    "validFrom": ver.valid_from.isoformat(),
                    "validTo": valid_to.isoformat() if valid_to else None,
                    "validFromDisplay": vf_disp,
                    "validToDisplay": display_time(valid_to, "timestamp") if valid_to else (
                        "发布时生效" if history is not None else "当前生效"
                    ),
                    "beforeAsOf": before_iso if ver.source_kind != "baseline" else None,
                    "afterAsOf": after_iso,
                    "changes": changes_list,
                }
            )

    if earliest_baseline is not None:
        # Add +1s so all baseline rows created in the same batch <= baseline_checkpoint
        base_cp_dt = min(earliest_baseline + timedelta(seconds=1), datetime.now(UTC))
        base_iso = base_cp_dt.isoformat()
        if base_iso not in seen_asof:
            checkpoints.append(
                {
                    "asOf": base_iso,
                    "kind": "baseline",
                    "label": f"初始受控基线快照（{display_time(base_cp_dt, 'timestamp')}）",
                }
            )

    return {
        "objectId": obj.code,
        "objectName": displayed.display_name,
        "storageKind": storage_kind,
        "conflictStrategy": strategy_code,
        "conflictStrategyLabel": strategy_label,
        "activeOverlays": active_overlays,
        "versions": versions_out,
        "checkpoints": checkpoints,
    }

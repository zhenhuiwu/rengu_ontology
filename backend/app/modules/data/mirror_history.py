"""Versioned platform-published states, never inferred source-time snapshots."""
from datetime import UTC, datetime
from hashlib import sha256
import json

from fastapi import Query
from sqlalchemy import BigInteger, Column, MetaData, String, Table, or_, select, text
from sqlalchemy.orm import selectinload

from app.common.auth import CurrentUserDep, check_func
from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.core.schema import display_time
from app.db.session import SessionDep
from app.modules.data.models import Datasource, ExternalMirrorState, ExternalReadBinding
from app.modules.data.router import router
from app.modules.static.models import ObjectType


def unavailable(message, code="HISTORY_UNAVAILABLE"):
    return AppError(message, code=code, status_code=409)


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def definition_digest(obj):
    return digest({"pk": obj.pk_property, "properties": sorted(
        (p.api_name, p.source_column, p.data_type, p.transform or "") for p in obj.properties)})


async def capture(session, state, *, keys=None):
    """Caller holds the mirror lock. Row changes and their history commit together."""
    from app.modules.data.external_mirror import mirror_metadata
    if not state.complete or not (state.cursor_value or {}).get("deletionsAligned") or (state.cursor_value or {}).get("binlogCatchupPending") or (state.cursor_value or {}).get("restartRequired"):
        return None
    oid = require_ontology_id(session)
    obj = await session.scalar(select(ObjectType).where(ObjectType.code == state.object_code).options(selectinload(ObjectType.properties)))
    if obj is None:
        return None
    await session.flush()
    metadata = mirror_metadata(state)
    signature = digest({"binding": state.binding_signature, "data": (state.cursor_value or {}).get("dataUpdatedAt"),
                        "publish": (state.cursor_value or {}).get("dataPublishedAt"), "definition": definition_digest(obj)})
    latest = (await session.execute(text("SELECT id,source_digest,binding_signature FROM mirror_history_snapshot WHERE ontology_id=:oid AND object_code=:code ORDER BY id DESC LIMIT 1"),
                                    {"oid": oid, "code": state.object_code})).mappings().first()
    if latest and latest["source_digest"] == signature:
        return latest["id"]
    if keys is None:
        from app.modules.semantics.service import invalidate
        await invalidate(session, obj.code, None)
    if latest is None or latest["binding_signature"] != state.binding_signature:
        keys = None
    params = {"oid": oid, "code": state.object_code, "binding": state.binding_signature,
              "at": datetime.now(UTC), "digest": signature, "definition": definition_digest(obj),
              "metadata": json.dumps(metadata, ensure_ascii=False, default=str)}
    snapshot = await session.scalar(text("INSERT INTO mirror_history_snapshot(ontology_id,object_code,binding_signature,observed_at,source_digest,definition_digest,source_metadata) VALUES(:oid,:code,:binding,:at,:digest,:definition,CAST(:metadata AS jsonb)) RETURNING id"), params)
    params["snapshot"] = snapshot
    clause = ""
    if keys is not None:
        params["keys"] = list(keys)
        clause = " AND h.source_key = ANY(CAST(:keys AS text[]))"
    # Close only removed/changed versions; identical rows share one immutable payload.
    await session.execute(text("UPDATE mirror_history_row h SET valid_to=:snapshot WHERE h.ontology_id=:oid AND h.object_code=:code AND h.valid_to IS NULL" + clause + " AND NOT EXISTS (SELECT 1 FROM external_mirror_row m WHERE m.ontology_id=:oid AND m.object_code=:code AND m.source_key=h.source_key AND m.binding_signature=:binding AND m.is_current AND m.binding_signature=h.binding_signature AND m.payload=h.payload)"), params)
    clause = " AND m.source_key = ANY(CAST(:keys AS text[]))" if keys is not None else ""
    await session.execute(text("INSERT INTO mirror_history_row(ontology_id,object_code,binding_signature,source_key,payload,valid_from) SELECT m.ontology_id,m.object_code,m.binding_signature,m.source_key,m.payload,:snapshot FROM external_mirror_row m WHERE m.ontology_id=:oid AND m.object_code=:code AND m.binding_signature=:binding AND m.is_current" + clause + " AND NOT EXISTS (SELECT 1 FROM mirror_history_row h WHERE h.ontology_id=:oid AND h.object_code=:code AND h.source_key=m.source_key AND h.valid_to IS NULL)"), params)
    return snapshot


async def historical_source(session, obj, as_of, *, binding_object=None):
    from app.core.config import get_settings
    from app.modules.qa.object_source import ObjectSource, TYPES, primary_property
    from app.modules.data.external_mirror import mirror_properties, signature_matches
    oid = require_ontology_id(session)
    if as_of.tzinfo is None or as_of > datetime.now(UTC):
        raise unavailable("历史时间须带时区且不能晚于当前时间", "HISTORY_TIME_INVALID")
    snapshot = (await session.execute(text("SELECT * FROM mirror_history_snapshot WHERE ontology_id=:oid AND object_code=:code AND observed_at<=:at ORDER BY observed_at DESC,id DESC LIMIT 1"),
                                     {"oid": oid, "code": obj.code, "at": as_of})).mappings().first()
    if snapshot is None:
        raise unavailable("该时点尚未捕获完整数据，无法恢复历史；请先建立历史基线", "HISTORY_NOT_CAPTURED")
    state = await session.scalar(select(ExternalMirrorState).where(ExternalMirrorState.object_code == obj.code))
    binding = await session.scalar(select(ExternalReadBinding).where(ExternalReadBinding.object_code == obj.code))
    datasource = await session.scalar(select(Datasource).where(Datasource.code == binding.datasource_code)) if binding else None
    if state is None or binding is None or datasource is None or not signature_matches(state.binding_signature, binding, datasource, binding_object or obj) or state.binding_signature != snapshot["binding_signature"] or definition_digest(obj) != snapshot["definition_digest"]:
        raise unavailable("该历史时点的绑定或属性合同已变化，不能套用当前定义读取", "HISTORY_CONTRACT_CHANGED")
    props, primary = mirror_properties(obj, binding), primary_property(obj)
    if primary not in props:
        raise unavailable("历史对象主键当前不可读取")
    from sqlalchemy.dialects.postgresql import JSONB
    row = Table("mirror_history_row", MetaData(), Column("ontology_id", BigInteger), Column("object_code", String),
                Column("payload", JSONB), Column("valid_from", BigInteger), Column("valid_to", BigInteger))
    projection = [row.c.payload[p.source_column].as_string().cast(TYPES[p.data_type]()).label(p.source_column) for p in {p.source_column:p for p in props}.values()]
    source = select(*projection).where(row.c.ontology_id == oid, row.c.object_code == obj.code,
        row.c.valid_from <= snapshot["id"], or_(row.c.valid_to.is_(None), row.c.valid_to > snapshot["id"])).subquery("historical_mirror")
    metadata = {**snapshot["source_metadata"], "readMode": "history", "historySnapshotId": snapshot["id"],
                "historyAsOf": as_of.isoformat(), "historyObservedAt": snapshot["observed_at"].isoformat(),
                "consistency": "platform_published_history", "crossSourceSnapshot": False}
    return ObjectSource(source, {p.api_name:p.source_column for p in props}, primary.source_column,
        get_settings().qa_readonly_database_url, obj.datasource_name or "", oid, storage_kind="history", source_metadata=metadata)


@router.get("/external-read-bindings/{code}/history")
async def history_list(code: str, session: SessionDep, user: CurrentUserDep, page: int = Query(1, ge=1), size: int = Query(10, ge=1, le=100)):
    check_func(user, "connections", "view")
    params = {"oid": require_ontology_id(session), "code": code, "offset": (page-1)*size, "size": size}
    total = await session.scalar(text("SELECT count(*) FROM mirror_history_snapshot WHERE ontology_id=:oid AND object_code=:code"), params)
    rows = (await session.execute(text("SELECT id,observed_at,source_metadata FROM mirror_history_snapshot WHERE ontology_id=:oid AND object_code=:code ORDER BY id DESC OFFSET :offset LIMIT :size"), params)).mappings().all()
    return {"items": [{"id": r["id"], "observedAt": display_time(r["observed_at"], "timestamp"),
                        "asOf": r["observed_at"].isoformat(), "source": r["source_metadata"]} for r in rows], "total": total, "page": page, "size": size}


@router.post("/external-read-bindings/{code}/history:capture")
async def capture_baseline(code: str, session: SessionDep, user: CurrentUserDep):
    check_func(user, "connections", "manage")
    from app.modules.ontology.router import require_owner
    from app.db.dialects import get_adapter
    await require_owner(session, require_ontology_id(session), user)
    await get_adapter(session).xact_lock(session, f"external.mirror.{require_ontology_id(session)}.{code}")
    state = await session.scalar(select(ExternalMirrorState).where(ExternalMirrorState.object_code == code).with_for_update())
    if state is None or state.status != "succeeded" or not state.complete:
        raise unavailable("请先完成一轮完整同步，再建立历史基线")
    from app.modules.data.external_mirror import signature_matches
    obj = await session.scalar(select(ObjectType).where(ObjectType.code == code).options(selectinload(ObjectType.properties)))
    binding = await session.scalar(select(ExternalReadBinding).where(ExternalReadBinding.object_code == code))
    source = await session.scalar(select(Datasource).where(Datasource.code == binding.datasource_code)) if binding else None
    if obj is None or binding is None or source is None or not signature_matches(state.binding_signature, binding, source, obj):
        raise unavailable("当前绑定已变化，请先重新同步")
    identity = await capture(session, state)
    if identity is None:
        raise unavailable("当前镜像未通过历史捕获条件")
    return {"snapshotId": identity}

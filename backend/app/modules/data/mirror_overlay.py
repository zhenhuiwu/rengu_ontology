"""Deterministic field-level overlay merge across full mirror scans, CDC streams, and rebuilds."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import json

from sqlalchemy import and_, func, or_, select, type_coerce, update
from sqlalchemy.dialects.postgresql import JSONB

from app.modules.data.models import ExternalMirrorRow

USER_EDIT_KEY = "__rengu_user_edit__"
USER_EDIT_META_KEY = "__rengu_user_edit_meta__"
USER_DELETED_KEY = "__rengu_user_deleted__"
USER_CREATED_KEY = "__rengu_user_created__"
OVERLAY_KEYS = frozenset({USER_EDIT_KEY, USER_EDIT_META_KEY, USER_DELETED_KEY, USER_CREATED_KEY})
MAX_MIRROR_PAYLOAD_BYTES = 262144


def is_editable_mirror_object(obj) -> bool:
    from app.modules.static.models import ConflictStrategy

    return bool(obj is not None and getattr(obj, "conflict_strategy", None) == ConflictStrategy.user_edit_wins)


def mirror_writable_columns(obj) -> frozenset[str]:
    if not is_editable_mirror_object(obj):
        return frozenset()
    pk_api = getattr(obj, "pk_property", None)
    return frozenset(
        prop.source_column
        for prop in getattr(obj, "properties", ()) or ()
        if prop.source_column
        and not (prop.is_pk or prop.api_name == pk_api or prop.is_sensitive or prop.transform)
        and prop.visibility != "hidden"
    )


def merge_mirror_overlay(
    source_payload: dict,
    existing_payload: dict | None,
    *,
    editable: bool,
    writable_cols: frozenset[str] | set[str],
) -> tuple[dict, bool]:
    """Merge an authoritative source row with retained platform edits.

    Returns ``(merged_payload, allow_visible)``:
    - When ``editable`` is False (``latest_source_ts``), all local overlay markers are stripped
      and ``(clean_source, True)`` is returned.
    - When ``editable`` is True (``user_edit_wins``):
      * Only columns still in ``writable_cols`` retain their user-edited value.
      * ``__rengu_user_created__`` is cleared automatically once the source row arrives.
      * Same-column source evolution relative to ``baseSourceValue`` is recorded in
        ``__rengu_user_edit_meta__[col]["lastSourceValue"]`` while keeping deterministic
        ``user_edit_wins`` semantics.
      * If ``__rengu_user_deleted__`` is True, the tombstone is preserved and
        ``allow_visible`` is False so source updates never resurrect locally deleted rows.
    """
    clean_source = {k: v for k, v in source_payload.items() if k not in OVERLAY_KEYS}
    if not editable or not isinstance(existing_payload, dict):
        return clean_source, True

    raw_edits = existing_payload.get(USER_EDIT_KEY)
    kept_edits = (
        {col: val for col, val in raw_edits.items() if col in writable_cols}
        if isinstance(raw_edits, dict)
        else {}
    )
    raw_meta = existing_payload.get(USER_EDIT_META_KEY)
    kept_meta: dict[str, dict] = {}
    for col, user_val in kept_edits.items():
        prev_entry = (
            dict(raw_meta[col])
            if isinstance(raw_meta, dict) and isinstance(raw_meta.get(col), dict)
            else {}
        )
        if col in clean_source:
            src_val = clean_source[col]
            if "baseSourceValue" in prev_entry:
                if src_val != prev_entry["baseSourceValue"]:
                    prev_entry["lastSourceValue"] = src_val
                else:
                    prev_entry.pop("lastSourceValue", None)
            elif src_val != user_val:
                prev_entry["lastSourceValue"] = src_val
        if prev_entry:
            kept_meta[col] = prev_entry

    if existing_payload.get(USER_DELETED_KEY) is True:
        merged = {**clean_source, **kept_edits}
        if kept_edits:
            merged[USER_EDIT_KEY] = kept_edits
        if kept_meta:
            merged[USER_EDIT_META_KEY] = kept_meta
        merged[USER_DELETED_KEY] = True
        return merged, False

    if not kept_edits:
        return clean_source, True

    merged = {**clean_source, **kept_edits, USER_EDIT_KEY: kept_edits}
    if kept_meta:
        merged[USER_EDIT_META_KEY] = kept_meta
    return merged, True


async def load_existing_payloads(
    session,
    oid: int,
    object_code: str,
    source_keys: Iterable[str],
) -> dict[str, dict]:
    keys_list = list(dict.fromkeys(source_keys))
    if not keys_list:
        return {}
    rows = (
        await session.execute(
            select(ExternalMirrorRow.source_key, ExternalMirrorRow.payload).where(
                ExternalMirrorRow.ontology_id == oid,
                ExternalMirrorRow.object_code == object_code,
                ExternalMirrorRow.source_key.in_(keys_list),
            )
        )
    ).all()
    return {sk: pl for sk, pl in rows if isinstance(pl, dict)}


async def apply_mirror_overlays(
    session,
    oid: int,
    object_code: str,
    values: list[dict],
    *,
    editable: bool,
    writable_cols: frozenset[str] | set[str],
    on_oversize: Callable[[], Exception] | None = None,
) -> list[dict]:
    if not values:
        return values
    if not editable:
        from app.modules.ontology_algebra.bitemporal import clear_mirror_overlays_on_source_priority

        await clear_mirror_overlays_on_source_priority(session, oid, object_code)
    existing_map = (
        await load_existing_payloads(session, oid, object_code, (v["source_key"] for v in values))
        if editable
        else {}
    )
    merged_values: list[dict] = []
    for item in values:
        merged_payload, allow_visible = merge_mirror_overlay(
            item["payload"],
            existing_map.get(item["source_key"]),
            editable=editable,
            writable_cols=writable_cols,
        )
        if len(json.dumps(merged_payload, ensure_ascii=False).encode()) > MAX_MIRROR_PAYLOAD_BYTES:
            if on_oversize is not None:
                raise on_oversize()
            from app.core.errors import AppError

            raise AppError("源数据行超过镜像大小限制", code="CDC_PAYLOAD_INVALID", status_code=409)
        if not allow_visible:
            merged_values.append(
                {
                    **item,
                    "payload": merged_payload,
                    "last_seen_scan": None,
                    "is_current": False,
                }
            )
        else:
            merged_values.append({**item, "payload": merged_payload})
    return merged_values


async def align_scan_visibility(
    session,
    oid: int,
    object_code: str,
    binding_signature: str,
    scan_id: int,
    *,
    editable: bool,
) -> None:
    is_created = type_coerce(ExternalMirrorRow.payload, JSONB).contains({USER_CREATED_KEY: True})
    is_deleted = type_coerce(ExternalMirrorRow.payload, JSONB).contains({USER_DELETED_KEY: True})
    if editable:
        await session.execute(
            update(ExternalMirrorRow)
            .where(
                ExternalMirrorRow.ontology_id == oid,
                ExternalMirrorRow.object_code == object_code,
                ExternalMirrorRow.binding_signature != binding_signature,
                is_created,
                ~is_deleted,
            )
            .values(binding_signature=binding_signature)
        )
    seen_in_scan = func.coalesce(ExternalMirrorRow.last_seen_scan == scan_id, False)
    target_current = and_(or_(seen_in_scan, is_created), ~is_deleted) if editable else seen_in_scan
    await session.execute(
        update(ExternalMirrorRow)
        .where(
            ExternalMirrorRow.ontology_id == oid,
            ExternalMirrorRow.object_code == object_code,
            ExternalMirrorRow.binding_signature == binding_signature,
            ExternalMirrorRow.is_current.is_distinct_from(target_current),
        )
        .values(is_current=target_current)
    )
    await session.execute(
        update(ExternalMirrorRow)
        .where(
            ExternalMirrorRow.ontology_id == oid,
            ExternalMirrorRow.object_code == object_code,
            ExternalMirrorRow.binding_signature != binding_signature,
            ExternalMirrorRow.is_current.is_(True),
        )
        .values(is_current=False)
    )


async def mark_source_absent(
    session,
    oid: int,
    object_code: str,
    source_keys: Iterable[str],
    *,
    binding_signature: str | None = None,
) -> None:
    keys_list = list(dict.fromkeys(source_keys))
    if not keys_list:
        return
    stmt = update(ExternalMirrorRow).where(
        ExternalMirrorRow.ontology_id == oid,
        ExternalMirrorRow.object_code == object_code,
        ExternalMirrorRow.source_key.in_(keys_list),
    )
    if binding_signature is not None:
        stmt = stmt.where(ExternalMirrorRow.binding_signature == binding_signature)
    await session.execute(
        stmt.values(
            is_current=False,
            last_seen_scan=None,
            payload=type_coerce(ExternalMirrorRow.payload, JSONB).op("-")(USER_CREATED_KEY),
        )
    )

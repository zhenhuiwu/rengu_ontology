"""Regression tests for consistent user-edit overlays across full mirror sync, CDC, and rebuilds."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text

from app.common.auth import resolve_user
from app.modules.auto_ontology.introspect import Column as IntrospectedColumn, Table as IntrospectedTable
from app.modules.data import external_cdc, external_mirror
from app.modules.data.mirror_overlay import (
    USER_CREATED_KEY,
    USER_DELETED_KEY,
    USER_EDIT_KEY,
    USER_EDIT_META_KEY,
    merge_mirror_overlay,
    mirror_writable_columns,
)
from app.modules.data.models import (
    Datasource,
    DsStatus,
    DsSyncMode,
    DsType,
    ExternalCdcSubscription,
    ExternalMirrorRow,
    ExternalMirrorRun,
    ExternalMirrorState,
    ExternalReadBinding,
)
from app.modules.integration.action_edits import _apply_mirror_edit
from app.modules.static.models import ConflictStrategy, Lifecycle, ObjectStatus, ObjectType, Property


def test_merge_overlay_preserves_user_edit_when_source_updates_other_field():
    existing = {
        "po_line_id": "PO-008-10",
        "received_qty": 0,
        "followup_status": "following",
        USER_EDIT_KEY: {"followup_status": "following"},
        USER_EDIT_META_KEY: {
            "followup_status": {
                "editedAt": "2026-11-18T04:00:00+00:00",
                "runId": "ACT-1001",
                "baseSourceValue": "none",
            }
        },
    }
    source_update = {
        "po_line_id": "PO-008-10",
        "received_qty": 40,
        "followup_status": "none",
    }
    merged, allow_visible = merge_mirror_overlay(
        source_update,
        existing,
        editable=True,
        writable_cols=frozenset({"received_qty", "followup_status"}),
    )
    assert allow_visible is True
    assert merged["received_qty"] == 40
    assert merged["followup_status"] == "following"
    assert merged[USER_EDIT_KEY] == {"followup_status": "following"}
    assert "lastSourceValue" not in merged[USER_EDIT_META_KEY]["followup_status"]


def test_merge_overlay_tracks_same_field_conflict_and_is_idempotent_on_replay():
    existing = {
        "po_line_id": "PO-008-10",
        "received_qty": 40,
        "followup_status": "following",
        USER_EDIT_KEY: {"followup_status": "following"},
        USER_EDIT_META_KEY: {
            "followup_status": {
                "editedAt": "2026-11-18T04:00:00+00:00",
                "runId": "ACT-1001",
                "baseSourceValue": "none",
            }
        },
    }
    source_conflict = {
        "po_line_id": "PO-008-10",
        "received_qty": 100,
        "followup_status": "closed_by_erp",
    }
    merged_once, visible_once = merge_mirror_overlay(
        source_conflict,
        existing,
        editable=True,
        writable_cols=frozenset({"received_qty", "followup_status"}),
    )
    merged_twice, visible_twice = merge_mirror_overlay(
        source_conflict,
        merged_once,
        editable=True,
        writable_cols=frozenset({"received_qty", "followup_status"}),
    )
    assert visible_once is True and visible_twice is True
    assert merged_once == merged_twice
    assert merged_once["followup_status"] == "following"
    assert merged_once["received_qty"] == 100
    assert merged_once[USER_EDIT_META_KEY]["followup_status"]["lastSourceValue"] == "closed_by_erp"


def test_merge_overlay_tombstone_prevents_resurrection_until_latest_source_ts_switch():
    tombstoned = {
        "po_line_id": "PO-008-20",
        "received_qty": 10,
        "followup_status": "none",
        USER_DELETED_KEY: True,
    }
    source_update = {"po_line_id": "PO-008-20", "received_qty": 25, "followup_status": "none"}

    merged_editable, visible_editable = merge_mirror_overlay(
        source_update,
        tombstoned,
        editable=True,
        writable_cols=frozenset({"received_qty", "followup_status"}),
    )
    assert visible_editable is False
    assert merged_editable[USER_DELETED_KEY] is True
    assert merged_editable["received_qty"] == 25

    merged_source_wins, visible_source_wins = merge_mirror_overlay(
        source_update,
        merged_editable,
        editable=False,
        writable_cols=frozenset(),
    )
    assert visible_source_wins is True
    assert merged_source_wins == source_update


def test_merge_overlay_drops_revoked_writable_column_and_clears_created_flag_on_source_arrival():
    local_created = {
        "po_line_id": "PO-LOCAL-1",
        "received_qty": 0,
        "followup_status": "draft",
        "secret_note": "override",
        USER_CREATED_KEY: True,
        USER_EDIT_KEY: {"followup_status": "draft", "secret_note": "override"},
        USER_EDIT_META_KEY: {
            "followup_status": {"editedAt": "2026-11-18T04:00:00+00:00", "baseSourceValue": None},
            "secret_note": {"editedAt": "2026-11-18T04:00:00+00:00", "baseSourceValue": None},
        },
    }
    obj = SimpleNamespace(
        pk_property="po_line_id",
        conflict_strategy=ConflictStrategy.user_edit_wins,
        properties=[
            SimpleNamespace(
                api_name="po_line_id",
                source_column="po_line_id",
                is_pk=True,
                is_sensitive=False,
                transform="",
                visibility="normal",
            ),
            SimpleNamespace(
                api_name="received_qty",
                source_column="received_qty",
                is_pk=False,
                is_sensitive=False,
                transform="",
                visibility="normal",
            ),
            SimpleNamespace(
                api_name="followup_status",
                source_column="followup_status",
                is_pk=False,
                is_sensitive=False,
                transform="",
                visibility="normal",
            ),
            SimpleNamespace(
                api_name="secret_note",
                source_column="secret_note",
                is_pk=False,
                is_sensitive=True,
                transform="",
                visibility="normal",
            ),
        ],
    )
    writable = mirror_writable_columns(obj)
    assert writable == frozenset({"received_qty", "followup_status"})

    arrived_from_source = {
        "po_line_id": "PO-LOCAL-1",
        "received_qty": 5,
        "followup_status": "none",
        "secret_note": "from_source",
    }
    merged, allow_visible = merge_mirror_overlay(
        arrived_from_source,
        local_created,
        editable=True,
        writable_cols=writable,
    )
    assert allow_visible is True
    assert USER_CREATED_KEY not in merged
    assert merged["received_qty"] == 5
    assert merged["followup_status"] == "draft"
    assert merged["secret_note"] == "from_source"
    assert merged[USER_EDIT_KEY] == {"followup_status": "draft"}


@pytest.mark.asyncio
async def test_editable_mirror_preserves_edits_across_full_scan_dm_cdc_mysql_rebuild_and_binlog(
    session, monkeypatch
):
    from app.db.seed_runner import run_seeds
    from tests.role_grants import bind_workspace_members, grant_fixture_roles

    await run_seeds(session, ["admin", "versioning"])
    await grant_fixture_roles(session, {"U010001": "R-01"})
    await bind_workspace_members(session)
    await session.flush()

    owner = await resolve_user(session, "U010001")
    oid = owner.ontology_id

    @asynccontextmanager
    async def shared_session():
        yield session

    monkeypatch.setattr(external_mirror, "get_sessionmaker", lambda: shared_session)
    monkeypatch.setattr(external_cdc, "get_sessionmaker", lambda: shared_session)
    monkeypatch.setattr(external_mirror, "decrypt_password", lambda _: "secret")
    monkeypatch.setattr(external_cdc, "decrypt_password", lambda _: "secret")
    monkeypatch.setattr(external_mirror, "_require_real", lambda *_: None)
    monkeypatch.setattr(external_cdc, "_require_real", lambda *_: None)

    po_obj = ObjectType(
        code="po_line",
        api_name="PurchaseOrderLine",
        display_name="采购订单行",
        obj_group="采购",
        pk_property="po_line_id",
        conflict_strategy=ConflictStrategy.user_edit_wins,
        lifecycle=Lifecycle.active,
        status=ObjectStatus.published,
        owner="王敏",
        created_by=owner.id,
        datasource_name="ERP采购源",
        source_table="public.erp_po_line",
    )
    po_obj.properties = [
        Property(
            api_name="po_line_id",
            display_name="订单行号",
            data_type="string",
            prop_group="基本",
            is_pk=True,
            source_column="po_line_id",
        ),
        Property(
            api_name="received_qty",
            display_name="已收数量",
            data_type="int",
            prop_group="数量",
            source_column="received_qty",
        ),
        Property(
            api_name="followup_status",
            display_name="跟进状态",
            data_type="string",
            prop_group="状态",
            source_column="followup_status",
        ),
    ]
    ds = Datasource(
        code="DS-ERP-PO",
        name="ERP采购源",
        type=DsType.dm8,
        host="10.0.0.12",
        port=5236,
        database="erp",
        username="reader",
        password_enc="enc",
        status=DsStatus.ok,
        sync_mode=DsSyncMode.cdc,
        tables=[
            {
                "schema": "public",
                "name": "erp_po_line",
                "columns": ["po_line_id", "received_qty", "followup_status"],
                "pk": ["po_line_id"],
            }
        ],
    )
    session.add_all([po_obj, ds])
    await session.flush()

    binding = ExternalReadBinding(
        object_code="po_line",
        datasource_code=ds.code,
        schema_name="public",
        table_name="erp_po_line",
        read_columns=["po_line_id", "received_qty", "followup_status"],
        created_by=owner.id,
    )
    session.add(binding)
    await session.flush()

    sig = external_mirror.signature(binding, ds, po_obj)
    reflected = [
        IntrospectedTable(
            schema="public",
            name="erp_po_line",
            comment="",
            row_estimate=2,
            pk=["po_line_id"],
            columns=[
                IntrospectedColumn(name="po_line_id", kind="VARCHAR"),
                IntrospectedColumn(name="received_qty", kind="INTEGER"),
                IntrospectedColumn(name="followup_status", kind="VARCHAR"),
            ],
        )
    ]
    monkeypatch.setattr(external_mirror.connector, "inspect_tables", AsyncMock(return_value=reflected))

    source_rows = [
        {"po_line_id": "PO-008-10", "received_qty": 0, "followup_status": "none"},
        {"po_line_id": "PO-008-20", "received_qty": 10, "followup_status": "none"},
    ]
    monkeypatch.setattr(external_mirror.connector, "_read", AsyncMock(side_effect=lambda *_: list(source_rows)))

    run1 = ExternalMirrorRun(
        object_code="po_line",
        datasource_code=ds.code,
        trigger="manual",
        status="running",
        started_at=datetime.now(UTC),
        actor=owner.id,
    )
    session.add(run1)
    await session.flush()
    state = ExternalMirrorState(
        object_code="po_line",
        binding_signature=sig,
        cursor_value={"scanId": run1.id},
        processed=0,
        complete=False,
        status="running",
        batch_size=100,
        active_run_id=run1.id,
        created_by=owner.id,
    )
    session.add(state)
    await session.flush()

    assert await external_mirror._run_batch(oid, "po_line", owner, True, run1.id) is False

    # Human / Action edits: modify PO-008-10, create PO-LOCAL-1, delete PO-008-20.
    await _apply_mirror_edit(
        session,
        owner,
        po_obj,
        "修改",
        "PO-008-10",
        {"followup_status": "following"},
        run_code="ACT-1001",
    )
    await _apply_mirror_edit(
        session,
        owner,
        po_obj,
        "新建",
        "PO-LOCAL-1",
        {"received_qty": 0, "followup_status": "draft"},
        run_code="ACT-1002",
    )
    await _apply_mirror_edit(session, owner, po_obj, "删除", "PO-008-20", {}, run_code="ACT-1003")
    await session.flush()

    # Path A: Full scan after source updates received_qty on both source rows (PO-LOCAL-1 absent in source).
    source_rows[:] = [
        {"po_line_id": "PO-008-10", "received_qty": 20, "followup_status": "none"},
        {"po_line_id": "PO-008-20", "received_qty": 15, "followup_status": "none"},
    ]
    run2 = ExternalMirrorRun(
        object_code="po_line",
        datasource_code=ds.code,
        trigger="manual",
        status="running",
        started_at=datetime.now(UTC),
        actor=owner.id,
    )
    session.add(run2)
    await session.flush()
    state.status = "running"
    state.complete = False
    state.processed = 0
    state.active_run_id = run2.id
    state.cursor_value = {**(state.cursor_value or {}), "scanId": run2.id, "value": None}
    await session.flush()

    assert await external_mirror._run_batch(oid, "po_line", owner, True, run2.id) is False

    rows_after_full = {
        r.source_key: r
        for r in (
            await session.scalars(select(ExternalMirrorRow).where(ExternalMirrorRow.object_code == "po_line"))
        ).all()
    }
    assert rows_after_full['"PO-008-10"'].is_current is True
    assert rows_after_full['"PO-008-10"'].payload["received_qty"] == 20
    assert rows_after_full['"PO-008-10"'].payload["followup_status"] == "following"
    assert rows_after_full['"PO-008-20"'].is_current is False
    assert rows_after_full['"PO-LOCAL-1"'].is_current is True
    assert rows_after_full['"PO-LOCAL-1"'].payload["followup_status"] == "draft"

    # Path B: DM8 incremental CDC updates received_qty=40 on PO-008-10 and received_qty=25 on PO-008-20.
    lease_owner = "worker-test-1"
    sub = ExternalCdcSubscription(
        object_code="po_line",
        datasource_code=ds.code,
        binding_signature=sig,
        binding_version=binding.lock_version,
        capture={
            "mode": "trigger",
            "schemaVersion": 1,
            "generation": "a" * 32,
            "schema": "public",
            "table": "erp_po_line",
            "primaryKey": "po_line_id",
            "bootstrapFenced": True,
        },
        plan_digest="b" * 64,
        installed=True,
        enabled=True,
        phase="streaming",
        actor=owner.id,
        cursor_value={"snapshotComplete": True, "scanId": run2.id},
        lease_owner=lease_owner,
        lease_until=datetime.now(UTC) + timedelta(minutes=5),
    )
    session.add(sub)
    await session.flush()

    monkeypatch.setattr(external_cdc, "_idle_probe", AsyncMock(return_value=False))
    monkeypatch.setattr(
        external_cdc.dm_cdc_source,
        "read_changes",
        AsyncMock(
            return_value={
                "events": [
                    {
                        "eventId": 101,
                        "oldKey": "PO-008-10",
                        "newKey": "PO-008-10",
                        "capturedAt": "2026-11-18T05:00:00Z",
                    },
                    {
                        "eventId": 102,
                        "oldKey": "PO-008-20",
                        "newKey": "PO-008-20",
                        "capturedAt": "2026-11-18T05:00:01Z",
                    },
                ],
                "rows": [
                    {"po_line_id": "PO-008-10", "received_qty": 40, "followup_status": "none"},
                    {"po_line_id": "PO-008-20", "received_qty": 25, "followup_status": "none"},
                ],
                "pendingCount": 0,
            }
        ),
    )
    monkeypatch.setattr(external_cdc.dm_cdc_source, "ack", AsyncMock(return_value=None))

    applied_dm = await external_cdc._consume(oid, "po_line", lease_owner)
    assert applied_dm == 2

    rows_after_dm = {
        r.source_key: r
        for r in (
            await session.scalars(select(ExternalMirrorRow).where(ExternalMirrorRow.object_code == "po_line"))
        ).all()
    }
    assert rows_after_dm['"PO-008-10"'].is_current is True
    assert rows_after_dm['"PO-008-10"'].payload["received_qty"] == 40
    assert rows_after_dm['"PO-008-10"'].payload["followup_status"] == "following"
    assert rows_after_dm['"PO-008-20"'].is_current is False
    assert rows_after_dm['"PO-LOCAL-1"'].is_current is True

    # Verify mirror_history_row never rolled PO-008-10 followup_status back to 'none' after edit.
    history_statuses = [
        r["payload"]["followup_status"]
        for r in (
            await session.execute(
                text(
                    "SELECT payload FROM mirror_history_row "
                    "WHERE ontology_id = :oid AND object_code = 'po_line' AND source_key = :sk "
                    "ORDER BY valid_from ASC"
                ),
                {"oid": oid, "sk": '"PO-008-10"'},
            )
        )
        .mappings()
        .all()
    ]
    assert history_statuses[0] == "none"
    assert all(status == "following" for status in history_statuses[1:])

    # Path C: MySQL baseline snapshot rebuild + catchup publish.
    ds.type = DsType.mysql
    sig_mysql = external_mirror.signature(binding, ds, po_obj)
    state.binding_signature = sig_mysql
    sub.binding_signature = sig_mysql
    sub.capture = {
        "mode": "binlog",
        "schema": "public",
        "table": "erp_po_line",
        "primaryKey": "po_line_id",
        "readColumns": ["po_line_id", "received_qty", "followup_status"],
    }
    sub.cursor_value = {"snapshotComplete": False}
    state.cursor_value = {**(state.cursor_value or {}), "binlogCatchupPending": True}
    await session.flush()

    @asynccontextmanager
    async def fake_mysql_snapshot(_cfg, _capture):
        async def pages(_batch_size):
            yield [
                {"po_line_id": "PO-008-10", "received_qty": 60, "followup_status": "none"},
                {"po_line_id": "PO-008-20", "received_qty": 30, "followup_status": "none"},
            ]

        yield {"file": "mysql-bin.000001", "position": 100}, pages

    monkeypatch.setattr(external_cdc.mysql_cdc_source, "snapshot", fake_mysql_snapshot)
    monkeypatch.setattr(
        external_cdc.mysql_cdc_source,
        "current_position",
        AsyncMock(return_value={"file": "mysql-bin.000001", "position": 200}),
    )
    monkeypatch.setattr(external_cdc.cdc_events, "prepare", AsyncMock(return_value=None))
    monkeypatch.setattr(external_cdc.cdc_events, "emit", AsyncMock(return_value=None))

    snap_count = await external_cdc._consume_mysql(session, sub, ds, binding, {}, lease_owner, owner)
    assert snap_count == 2

    monkeypatch.setattr(
        external_cdc.mysql_cdc_source,
        "read_changes",
        AsyncMock(
            return_value={
                "events": [],
                "position": {"file": "mysql-bin.000001", "position": 200},
                "head": {"file": "mysql-bin.000001", "position": 200},
                "headObservedAt": "2026-11-18T05:10:00+00:00",
            }
        ),
    )
    monkeypatch.setattr(external_cdc.mysql_cdc_source, "position_reached", lambda pos, target: pos == target)
    await external_cdc._consume_mysql(session, sub, ds, binding, {}, lease_owner, owner)

    rows_after_mysql_rebuild = {
        r.source_key: r
        for r in (
            await session.scalars(select(ExternalMirrorRow).where(ExternalMirrorRow.object_code == "po_line"))
        ).all()
    }
    assert rows_after_mysql_rebuild['"PO-008-10"'].is_current is True
    assert rows_after_mysql_rebuild['"PO-008-10"'].payload["received_qty"] == 60
    assert rows_after_mysql_rebuild['"PO-008-10"'].payload["followup_status"] == "following"
    assert rows_after_mysql_rebuild['"PO-008-20"'].is_current is False
    assert rows_after_mysql_rebuild['"PO-LOCAL-1"'].is_current is True

    # Path D: MySQL binlog streaming incremental (same-field conflict + local row arrival in source).
    monkeypatch.setattr(
        external_cdc.mysql_cdc_source,
        "read_changes",
        AsyncMock(
            return_value={
                "events": [
                    {
                        "eventKey": "ev-1",
                        "position": {"file": "mysql-bin.000001", "position": 260},
                        "op": "update",
                        "at": "2026-11-18T05:15:00+00:00",
                        "before": {"po_line_id": "PO-008-10", "received_qty": 60, "followup_status": "none"},
                        "after": {
                            "po_line_id": "PO-008-10",
                            "received_qty": 100,
                            "followup_status": "closed_by_erp",
                        },
                    },
                    {
                        "eventKey": "ev-2",
                        "position": {"file": "mysql-bin.000001", "position": 300},
                        "op": "insert",
                        "at": "2026-11-18T05:15:01+00:00",
                        "before": None,
                        "after": {"po_line_id": "PO-LOCAL-1", "received_qty": 5, "followup_status": "none"},
                    },
                ],
                "position": {"file": "mysql-bin.000001", "position": 300},
                "head": {"file": "mysql-bin.000001", "position": 300},
                "headObservedAt": "2026-11-18T05:15:02+00:00",
            }
        ),
    )
    applied_mysql = await external_cdc._consume_mysql(session, sub, ds, binding, {}, lease_owner, owner)
    assert applied_mysql == 2

    rows_after_binlog = {
        r.source_key: r
        for r in (
            await session.scalars(select(ExternalMirrorRow).where(ExternalMirrorRow.object_code == "po_line"))
        ).all()
    }
    po10 = rows_after_binlog['"PO-008-10"']
    assert po10.is_current is True
    assert po10.payload["received_qty"] == 100
    assert po10.payload["followup_status"] == "following"
    assert po10.payload[USER_EDIT_META_KEY]["followup_status"]["lastSourceValue"] == "closed_by_erp"

    po_local = rows_after_binlog['"PO-LOCAL-1"']
    assert po_local.is_current is True
    assert po_local.payload["received_qty"] == 5
    assert po_local.payload["followup_status"] == "draft"
    assert USER_CREATED_KEY not in po_local.payload

    # Verify sync diagnostic endpoint exposes overlay counts, writable flags, and conflict metadata.
    from app.modules.data.binding_health import one_health

    health = await one_health(session, owner, "po_line")
    assert health["binding"]["conflictStrategy"] == "user_edit_wins"
    assert {f["api"]: f["writable"] for f in health["binding"]["fields"]} == {
        "po_line_id": False,
        "received_qty": True,
        "followup_status": True,
    }
    assert health["overlay"]["editable"] is True
    assert health["overlay"]["editedRows"] == 2
    assert health["overlay"]["createdRows"] == 0
    assert health["overlay"]["deletedRows"] == 1
    assert health["overlay"]["conflictRows"] == 1
    assert health["overlay"]["recentConflicts"][0]["field"] == "followup_status"
    assert health["overlay"]["recentConflicts"][0]["runId"] == "ACT-1001"

    # Path E: Switching back to latest_source_ts clears local overlays and restores deleted source rows.
    po_obj.conflict_strategy = ConflictStrategy.latest_source_ts
    source_rows[:] = [
        {"po_line_id": "PO-008-10", "received_qty": 100, "followup_status": "closed_by_erp"},
        {"po_line_id": "PO-008-20", "received_qty": 30, "followup_status": "none"},
    ]
    run3 = ExternalMirrorRun(
        object_code="po_line",
        datasource_code=ds.code,
        trigger="manual",
        status="running",
        started_at=datetime.now(UTC),
        actor=owner.id,
    )
    session.add(run3)
    await session.flush()
    sig_source_wins = external_mirror.signature(binding, ds, po_obj)
    state.binding_signature = sig_source_wins
    state.status = "running"
    state.complete = False
    state.processed = 0
    state.active_run_id = run3.id
    state.cursor_value = {"scanId": run3.id}
    await session.flush()

    assert await external_mirror._run_batch(oid, "po_line", owner, True, run3.id) is False

    rows_after_switch = {
        r.source_key: r
        for r in (
            await session.scalars(select(ExternalMirrorRow).where(ExternalMirrorRow.object_code == "po_line"))
        ).all()
    }
    assert rows_after_switch['"PO-008-10"'].is_current is True
    assert rows_after_switch['"PO-008-10"'].payload == {
        "po_line_id": "PO-008-10",
        "received_qty": 100,
        "followup_status": "closed_by_erp",
    }
    assert rows_after_switch['"PO-008-20"'].is_current is True
    assert USER_DELETED_KEY not in rows_after_switch['"PO-008-20"'].payload


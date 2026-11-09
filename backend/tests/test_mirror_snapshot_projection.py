"""Restricted snapshot projection regressions without a database or migration execution."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import DBAPIError

from app.core.errors import AppError
from app.modules.data.external_mirror import current_rows_sql, load_read_snapshot, mirror_binding_signatures, mirror_metadata


def projected_row():
    return {
        'ontology_id': 8, 'object_code': 'Device', 'lock_version': 7, 'binding_signature': 'a' * 64,
        'active_run_id': 31, 'status': 'succeeded', 'complete': True, 'scan_id': Decimal(31),
        'previous_binding_signature': None, 'restart_required': False, 'binlog_catchup_pending': False,
        'view_validation_pending': False, 'deletions_aligned': True, 'data_updated_at': '2026-11-07T01:00:00Z',
        'data_checked_at': '2026-11-07T01:00:01Z', 'data_published_at': '2026-11-07T01:00:02Z', 'read_mode': 'cdc',
        'cdc_metadata': {'captureMode': 'binlog', 'generation': 'g1',
                         'binlogCursor': {'file': 'mysql-bin.000001', 'position': 150}},
    }


def test_snapshot_reads_only_the_projection_and_rebuilds_explicit_public_fields():
    row = {**projected_row(), 'cursor_value': {'privateRecoveryKey': 'hidden'}, 'error': 'hidden'}
    result = Mock()
    result.mappings.return_value.all.return_value = [row]
    conn = SimpleNamespace(execute=AsyncMock(return_value=result))
    snapshot = asyncio.run(load_read_snapshot(conn, 8))
    statement, params = conn.execute.await_args.args
    sql = str(statement)
    assert 'public.external_mirror_read_snapshot' in sql and params == {'oid': 8}
    assert 'external_mirror_state' not in sql and 'cursor_value' not in sql and 'error' not in sql
    state = snapshot['Device']
    assert type(state.cursor_value['scanId']) is int
    assert 'privateRecoveryKey' not in state.cursor_value and not hasattr(state, 'error')
    assert state.cursor_value['cdc'] == row['cdc_metadata']
    assert mirror_metadata(state)['mode'] == 'cdc'
    assert mirror_metadata(state)['dataVersion'] == 7


def test_projected_incomplete_scan_keeps_previous_signature_and_visibility():
    row = {**projected_row(), 'complete': False, 'previous_binding_signature': 'b' * 64}
    result = Mock()
    result.mappings.return_value.all.return_value = [row]
    conn = SimpleNamespace(execute=AsyncMock(return_value=result))
    state = asyncio.run(load_read_snapshot(conn, 8))['Device']
    assert mirror_binding_signatures(state) == ['a' * 64, 'b' * 64]
    assert current_rows_sql(state) == '(is_current = TRUE OR last_seen_scan = 31)'
    state.cursor_value['binlogCatchupPending'] = True
    assert current_rows_sql(state) == 'FALSE'


@pytest.mark.parametrize('sqlstate', ['42P01', '42501', '42703'])
def test_missing_projection_or_grant_returns_sanitized_service_error(sqlstate):
    error = Exception('private connection and SQL diagnostics')
    error.sqlstate = sqlstate
    conn = SimpleNamespace(execute=AsyncMock(side_effect=DBAPIError('private SQL', {}, error)))
    with pytest.raises(AppError) as caught:
        asyncio.run(load_read_snapshot(conn, 8))
    assert caught.value.code == 'READ_SNAPSHOT_UNAVAILABLE' and caught.value.status_code == 503
    assert 'private' not in caught.value.message and not caught.value.details

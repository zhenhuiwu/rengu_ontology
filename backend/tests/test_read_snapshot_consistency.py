"""Snapshot boundary regressions using in-memory readers, without a database or service."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import literal, select

from app.core.errors import AppError
from app.modules.data import external_mirror as mirror
from app.modules.qa import readonly
from app.modules.qa.federated_catalog import stable_source
from app.modules.qa.federated_query import Executor


def state(**changes):
    return SimpleNamespace(**{
        'object_code': 'Device', 'binding_signature': 'a' * 64, 'lock_version': 7,
        'active_run_id': 31, 'complete': True, 'status': 'succeeded',
        'cursor_value': {'scanId': 31, 'deletionsAligned': True, 'dataPublishedAt': '2026-11-07T01:00:00Z'},
        **changes,
    })


@pytest.mark.parametrize('change', [
    {'lock_version': 8}, {'active_run_id': 32}, {'binding_signature': 'b' * 64},
    {'cursor_value': {'scanId': 32, 'deletionsAligned': True}},
    {'complete': False}, {'status': 'queued'},
    {'cursor_value': {'scanId': 31, 'deletionsAligned': True, 'binlogCatchupPending': True}},
])
def test_nested_composition_rejects_changed_mirror_before_data_read(change):
    expected = mirror.mirror_metadata(state())
    session = SimpleNamespace(info={'ontology_id': 8, 'local_mirror_snapshot': (8, {'Device': state(**change)})})
    with pytest.raises(AppError) as caught:
        asyncio.run(mirror.validate_read_snapshot(session, [{'kind': 'composition', 'dataSources': [expected]}]))
    assert caught.value.code == 'READ_SNAPSHOT_CHANGED'
    assert not caught.value.details


def test_old_read_keeps_published_version_and_legacy_rows_need_no_new_column():
    published = state()
    snapshot = deepcopy(published)
    expected = mirror.mirror_metadata(snapshot)
    published.lock_version += 1
    published.active_run_id += 1
    session = SimpleNamespace(info={'ontology_id': 8, 'local_mirror_snapshot': (8, {'Device': snapshot})})
    asyncio.run(mirror.validate_read_snapshot(session, [expected]))
    assert expected['dataVersion'] == 7 and expected['mirrorRunId'] == 31


def test_local_counts_pages_and_later_sources_reuse_one_reader_and_close_it(monkeypatch):
    from app.db import session as db

    events = []
    conn = SimpleNamespace(closed=False, in_transaction=lambda: True,
                           get_isolation_level=AsyncMock(return_value='REPEATABLE READ'))

    @asynccontextmanager
    async def transaction():
        events.append('begin')
        yield
        events.append('end')

    @asynccontextmanager
    async def connect():
        events.append('connect')
        yield conn
        events.append('close')

    conn.begin = transaction
    engine = SimpleNamespace(connect=connect)
    monkeypatch.setattr(db, 'get_qa_readonly_engine', lambda: engine)
    monkeypatch.setattr(readonly, 'scope_readonly_conn', AsyncMock())
    loader = AsyncMock(return_value={'Device': state()})
    monkeypatch.setattr(mirror, 'load_read_snapshot', loader)
    session = SimpleNamespace(info={'ontology_id': 8, 'governed_loaded': ('stale',)})

    async def read():
        async with readonly.shared_local_reads(session):
            async with readonly.local_read(session) as count_reader:
                assert count_reader is conn
                assert 'governed_loaded' not in session.info
            async with readonly.local_read(session) as page_reader:
                assert page_reader is count_reader
                assert session.info['local_mirror_snapshot'][1]['Device'].lock_version == 7
            assert events == ['connect', 'begin']
        assert session.info == {'ontology_id': 8}

    asyncio.run(read())
    assert events == ['connect', 'begin', 'end', 'close']
    loader.assert_awaited_once_with(conn, 8)


def test_main_database_connection_is_replaced_by_platform_readonly_reader(monkeypatch):
    from app.db import session as db

    main_engine = object()
    main = SimpleNamespace(engine=main_engine)
    readonly_conn = SimpleNamespace(get_isolation_level=AsyncMock(return_value='REPEATABLE READ'))

    @asynccontextmanager
    async def context(value):
        yield value

    readonly_conn.begin = lambda: context(None)
    monkeypatch.setattr(db, 'get_engine', lambda: main_engine)
    monkeypatch.setattr(db, 'get_qa_readonly_engine', lambda: SimpleNamespace(connect=lambda: context(readonly_conn)))
    monkeypatch.setattr(readonly, 'scope_readonly_conn', AsyncMock())
    monkeypatch.setattr(mirror, 'load_read_snapshot', AsyncMock(return_value={}))

    async def read():
        async with readonly.local_read(SimpleNamespace(info={'ontology_id': 8}), main) as reader:
            assert reader is readonly_conn

    asyncio.run(read())


def test_read_committed_caller_cannot_claim_a_stable_local_snapshot(monkeypatch):
    from app.db import session as db

    main_engine = object()
    monkeypatch.setattr(db, 'get_engine', lambda: main_engine)
    conn = SimpleNamespace(engine=object(), get_isolation_level=AsyncMock(return_value='READ COMMITTED'))

    async def read():
        async with readonly.local_read(SimpleNamespace(info={'ontology_id': 8}), conn):
            pytest.fail('a read-committed reader must be rejected')

    with pytest.raises(AppError) as caught:
        asyncio.run(read())
    assert caught.value.code == 'READ_SNAPSHOT_UNAVAILABLE'


def test_readonly_adapter_preserves_governance_preflight_without_duplicate_sql(monkeypatch):
    from app.modules.governance import query_guard

    session, statement = SimpleNamespace(info={'ontology_id': 8}), select(literal(1))
    conn = SimpleNamespace(execute=AsyncMock(return_value='result'))
    check = AsyncMock()
    monkeypatch.setattr(query_guard, 'check_orm_read', check)
    assert asyncio.run(readonly.LocalReader(session, conn).execute(statement)) == 'result'
    check.assert_awaited_once_with(session, statement)
    conn.execute.assert_awaited_once_with(statement)


def test_governance_denial_precedes_snapshot_validation_and_sql(monkeypatch):
    from app.modules.governance import query_guard

    conn = SimpleNamespace(execute=AsyncMock())
    denied = AppError('denied', code='GOVERNANCE_DENIED', status_code=403)
    monkeypatch.setattr(query_guard, 'check_orm_read', AsyncMock(side_effect=denied))
    validate = AsyncMock()
    monkeypatch.setattr(mirror, 'validate_read_snapshot', validate)
    with pytest.raises(AppError) as caught:
        asyncio.run(readonly.LocalReader(object(), conn, [mirror.mirror_metadata(state())]).execute(select(literal(1))))
    assert caught.value.status_code == 403
    conn.execute.assert_not_awaited()
    validate.assert_not_awaited()


def test_request_scope_clears_the_reader_after_failure_and_cannot_reuse_it():
    session = SimpleNamespace(info={'ontology_id': 8})

    async def read():
        with pytest.raises(ValueError):
            async with readonly.shared_local_reads(session):
                session.info['local_read_connection'] = 8, object()
                session.info['local_mirror_snapshot'] = 8, {'Device': state()}
                raise ValueError('interrupted')
        assert session.info == {'ontology_id': 8}
        async with readonly.shared_local_reads(session):
            assert 'local_read_connection' not in session.info
            assert 'local_mirror_snapshot' not in session.info

    asyncio.run(read())


def test_partial_child_blocks_local_master_federation_and_versions_do_not_invalidate_definitions():
    child = mirror.mirror_metadata(state())
    composition = {'kind': 'composition', 'objectType': 'Master', 'compositionVersion': 3, 'dataSources': [child]}
    newer = deepcopy(composition)
    newer['dataSources'][0].update(dataVersion=8, mirrorRunId=32, scanId=32)
    assert stable_source(composition) == stable_source(newer)
    newer['compositionVersion'] = 4
    assert stable_source(composition) != stable_source(newer)
    partial = deepcopy(composition)
    partial['dataSources'][0]['mirrorCompleteness'] = 'partial'
    with pytest.raises(AppError) as caught:
        Executor(None, None, None, {})._complete_source({'kind': 'local', 'source': partial})
    assert caught.value.code == 'FEDERATED_QUERY_INCOMPLETE'
    assert mirror.read_consistency([composition])['mode'] == 'shared_local_snapshot'
    assert mirror.read_consistency([composition, {'sourceType': 'Elasticsearch'}]) == {
        'mode': 'independent_source_snapshots', 'localIsolation': 'repeatable_read', 'crossSourceSnapshot': False,
    }

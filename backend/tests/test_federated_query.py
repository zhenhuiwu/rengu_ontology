"""Small mocked contracts; no real connections, source requests or application startup."""
import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot
from sqlalchemy import Column, Integer, MetaData, String, Table
from sqlalchemy.engine.result import IteratorResult, SimpleResultMetaData

from app.common.sql_guard import GovernedTable
from app.modules.data import elasticsearch_native as native
from app.modules.qa import federated_query as module


def catalog(cardinality='1 : N'):
    def fields(names):
        return {name: {'api': name, 'name': name, 'type': typ, 'pk': name == 'id', 'title': name == 'name'} for name, typ in names}
    return {'fingerprint': 'offline', 'objects': {
        'Device': {'id': 'Device', 'name': '设备', 'table': 'devices', 'kind': 'local', 'source': {'sourceType': 'PostgreSQL'},
                   'fields': fields([('id', 'string'), ('name', 'string'), ('cost', 'decimal')])},
        'State': {'id': 'State', 'name': '态势', 'table': 'states', 'kind': 'local', 'source': {'sourceType': 'PostgreSQL'},
                  'fields': fields([('id', 'string'), ('device_id', 'string'), ('score', 'decimal'), ('state', 'string'), ('at', 'timestamp')])},
    }, 'relations': {'L': {'id': 'L', 'from': 'Device', 'to': 'State', 'fromField': 'id', 'toField': 'device_id',
                           'cardinality': cardinality, 'nullable': True}}}


def saved(executor, step, obj, rows):
    fields = executor.catalog['objects'][obj]['fields']
    executor.results[step] = {'id': step, 'object': obj, 'columns': list(fields), 'pk': 'id', 'rows': rows, 'rowCount': len(rows),
        'complete': True, 'source': {'objectType': obj}, 'readAt': 'offline', 'elapsedMs': 0, 'signature': step,
        'reused': False, 'explicitLimit': None,
        'permissions': {'filter': set(fields), 'aggregate': set(fields), 'aggregateObject': True}}
    executor.commands[step] = {'id': step, 'object': obj, 'sql': 'offline', 'navigation': None, 'latest': None}


def finish(aggregates=None):
    return {'baseStep': 'base', 'attachments': [{'step': 'states', 'relationId': 'L', 'kind': 'left'}],
            'fields': [] if aggregates else [{'step': 'base', 'field': 'name', 'label': '设备'},
                                             {'step': 'states', 'field': 'score', 'label': '态势'}],
            'filters': [], 'groupBy': [], 'aggregates': aggregates or [], 'order': [], 'limit': None}


def test_left_join_keeps_missing_and_exact_decimal():
    executor = module.Executor(None, None, None, catalog())
    saved(executor, 'base', 'Device', [{'id': 'A', 'name': '甲', 'cost': Decimal('0.10')}, {'id': 'B', 'name': '乙', 'cost': Decimal('0.20')}])
    saved(executor, 'states', 'State', [{'id': 'E1', 'device_id': 'A', 'score': Decimal('0.30')}])
    result = executor.finish(finish())
    assert result['rows'] == [['甲', Decimal('0.30')], ['乙', None]]
    assert result['total'] == 2 and not result['truncated']


def test_fanout_cannot_repeat_base_sum_but_distinct_identity_is_exact():
    executor = module.Executor(None, None, None, catalog())
    saved(executor, 'base', 'Device', [{'id': 'A', 'name': '甲', 'cost': Decimal('0.1')}])
    saved(executor, 'states', 'State', [{'id': 'E1', 'device_id': 'A', 'score': Decimal('0.2')},
                                         {'id': 'E2', 'device_id': 'A', 'score': Decimal('0.3')}])
    with pytest.raises(module.AppError) as caught:
        executor.finish(finish([{'op': 'sum', 'step': 'base', 'field': 'cost', 'label': '金额'}]))
    assert caught.value.code == 'FEDERATED_CARDINALITY_VIOLATION'
    result = executor.finish(finish([{'op': 'countDistinct', 'step': 'base', 'field': 'id', 'label': '设备数'},
                                      {'op': 'sum', 'step': 'states', 'field': 'score', 'label': '态势和'}]))
    assert result['rows'] == [[1, Decimal('0.5')]]


def test_declared_unique_side_is_verified_and_finish_permissions_are_enforced():
    executor = module.Executor(None, None, None, catalog('1 : 1'))
    saved(executor, 'base', 'Device', [{'id': 'A', 'name': '甲'}])
    saved(executor, 'states', 'State', [{'id': 'E1', 'device_id': 'A', 'score': 1}, {'id': 'E2', 'device_id': 'A', 'score': 2}])
    with pytest.raises(module.AppError) as caught:
        executor.finish(finish())
    assert caught.value.code == 'FEDERATED_CARDINALITY_VIOLATION'
    executor.results['states']['rows'] = executor.results['states']['rows'][:1]
    executor.results['states']['permissions']['filter'].clear()
    command = finish()
    command['filters'] = [{'step': 'states', 'field': 'score', 'op': 'gt', 'value': 0}]
    with pytest.raises(module.Forbidden):
        executor.finish(command)


def test_navigation_injects_only_real_previous_keys_and_reuses_reads(monkeypatch):
    from app.modules.qa import federated_catalog
    cat = catalog()
    session = SimpleNamespace(info={'ontology_id': 11})
    executor = module.Executor(session, object(), SimpleNamespace(ontology_id=11), cat)
    saved(executor, 'base', 'Device', [{'id': 'A', 'name': '甲'}])
    table = Table('states', MetaData(), Column('id', String), Column('device_id', String), Column('score', Integer))
    governed = GovernedTable(table, 'State', {name: table.c[name] for name in table.c.keys()}, projection=frozenset(table.c.keys()), ontology_id=11)
    monkeypatch.setattr(federated_catalog, 'build_catalog', AsyncMock(return_value=cat))
    monkeypatch.setattr(module, 'ensure_governed_tables', AsyncMock())
    monkeypatch.setattr(module, 'governed_tables', lambda *args: {'states': governed})
    executor._permissions = AsyncMock(return_value={'filter': {'id', 'device_id', 'score'}, 'aggregate': {'score'}, 'aggregateObject': True})
    result = IteratorResult(SimpleResultMetaData(['id', 'device_id', 'score']), iter([('E1', 'A', 2)]))
    execute = AsyncMock(return_value=result)
    monkeypatch.setattr(module, 'run_guarded', execute)
    command = {'id': 'states', 'object': 'State', 'sql': 'SELECT id, device_id, score FROM states',
               'navigation': {'fromStep': 'base', 'relationId': 'L'}, 'latest': None}
    first = asyncio.run(executor.query(command))
    second = asyncio.run(executor.query({**command, 'id': 'same'}))
    sql = execute.await_args.args[1]
    assert "'A'" in sql and 'IN' in sql and 'LIMIT 1000' in sql
    assert first['rowCount'] == 1 and not first['reused'] and second['reused']
    assert execute.await_count == 1
    federated_catalog.build_catalog.return_value = {**cat, 'fingerprint': 'changed'}
    with pytest.raises(module.AppError) as caught:
        asyncio.run(executor.query(command))
    assert caught.value.code == 'FEDERATED_CATALOG_CHANGED'
    assert execute.await_count == 1


def test_latest_tie_rejects_instead_of_random_selection(monkeypatch):
    specs = {'_id': {'path': '_id', 'exact': '_id', 'kind': 'string'},
             'device_id': {'path': 'device_id', 'exact': 'device_id', 'kind': 'string'},
             'at': {'path': 'at', 'exact': 'at', 'kind': 'timestamp'}}
    governed = SimpleNamespace(name='states', projection=frozenset(specs))
    plan = native.Plan(governed, specs, sqlglot.parse_one('SELECT _id, device_id, at FROM states', read='postgres'))
    monkeypatch.setattr(native, '_validate_single_values', AsyncMock())
    monkeypatch.setattr(native, '_search', AsyncMock(return_value={'aggregations': {'entities': {'buckets': [
        {'latest_rows': {'hits': {'hits': [{'_id': 'E1', 'sort': [1]}, {'_id': 'E2', 'sort': [1]}]}}}
    ]}}}))
    with pytest.raises(module.AppError) as caught:
        asyncio.run(native._latest({}, {'pitId': 'offline'}, plan, {'key': 'device_id', 'time': 'at'}))
    assert caught.value.code == 'FEDERATED_LATEST_AMBIGUOUS'


def test_sum_preserves_more_than_128_source_digits_and_rejects_key_coercion():
    executor = module.Executor(None, None, None, catalog())
    saved(executor, 'base', 'Device', [{'id': 'A', 'cost': Decimal('1' + '0' * 150)}, {'id': 'B', 'cost': Decimal('0.1')}])
    command = {'baseStep': 'base', 'attachments': [], 'fields': [], 'filters': [], 'groupBy': [],
               'aggregates': [{'op': 'sum', 'step': 'base', 'field': 'cost', 'label': '金额'}], 'order': [], 'limit': None}
    assert executor.finish(command)['rows'] == [[Decimal('1' + '0' * 150 + '.1')]]
    with pytest.raises(module.AppError) as caught:
        module._declared_key(1001, 'string')
    assert caught.value.code == 'FEDERATED_RELATION_TYPE_MISMATCH'


def test_child_count_star_and_nonfinite_filter_cannot_fake_missing_data():
    executor = module.Executor(None, None, None, catalog())
    saved(executor, 'base', 'Device', [{'id': 'A', 'name': '甲'}])
    saved(executor, 'states', 'State', [])
    command = finish([{'op': 'count', 'step': 'states', 'field': None, 'label': '态势数量'}])
    with pytest.raises(module.AppError, match='子步骤计数'):
        executor.finish(command)
    command = finish()
    command['filters'] = [{'step': 'states', 'field': 'score', 'op': 'gt', 'value': float('nan')}]
    with pytest.raises(module.AppError, match='严格 JSON'):
        executor.finish(command)


@pytest.mark.parametrize('suffix', ['LIMIT 1', 'OFFSET 1', 'FETCH FIRST ROW ONLY'])
def test_source_limits_are_rejected_before_any_read(monkeypatch, suffix):
    from app.modules.qa import federated_catalog
    cat = catalog()
    executor = module.Executor(SimpleNamespace(info={'ontology_id': 11}), object(), SimpleNamespace(ontology_id=11), cat)
    table = Table('devices', MetaData(), Column('id', String), Column('name', String))
    governed = GovernedTable(table, 'Device', {name: table.c[name] for name in table.c.keys()}, projection=frozenset(table.c.keys()), ontology_id=11)
    monkeypatch.setattr(federated_catalog, 'build_catalog', AsyncMock(return_value=cat))
    monkeypatch.setattr(module, 'ensure_governed_tables', AsyncMock())
    monkeypatch.setattr(module, 'governed_tables', lambda *args: {'devices': governed})
    execute = AsyncMock()
    monkeypatch.setattr(module, 'run_guarded', execute)
    with pytest.raises(module.AppError, match='finish.limit'):
        asyncio.run(executor.query({'id': 'base', 'object': 'Device', 'sql': f'SELECT id, name FROM devices {suffix}'}))
    execute.assert_not_called()


def test_sql_latest_ignores_older_ties_and_uses_only_final_maximum(monkeypatch):
    from app.modules.qa import federated_catalog
    cat = catalog()
    executor = module.Executor(SimpleNamespace(info={'ontology_id': 11}), object(), SimpleNamespace(ontology_id=11), cat)
    saved(executor, 'base', 'Device', [{'id': 'A', 'name': '甲'}])
    table = Table('states', MetaData(), Column('id', String), Column('device_id', String), Column('at', String))
    governed = GovernedTable(table, 'State', {name: table.c[name] for name in table.c.keys()}, projection=frozenset(table.c.keys()), ontology_id=11)
    monkeypatch.setattr(federated_catalog, 'build_catalog', AsyncMock(return_value=cat))
    monkeypatch.setattr(module, 'ensure_governed_tables', AsyncMock())
    monkeypatch.setattr(module, 'governed_tables', lambda *args: {'states': governed})
    executor._permissions = AsyncMock(return_value={'filter': {'id', 'device_id', 'at'}, 'aggregate': {'device_id'}, 'aggregateObject': True})
    result = IteratorResult(SimpleResultMetaData(['id', 'device_id', 'at']), iter([
        ('E1', 'A', '2026-11-01T00:00:00+00:00'), ('E2', 'A', '2026-11-01T00:00:00+00:00'),
        ('E3', 'A', '2026-11-02T00:00:00+00:00'),
    ]))
    monkeypatch.setattr(module, 'run_guarded', AsyncMock(return_value=result))
    command = {'id': 'latest', 'object': 'State', 'sql': 'SELECT id, device_id, at FROM states',
               'navigation': {'fromStep': 'base', 'relationId': 'L'}, 'latest': {'key': 'device_id', 'time': 'at'}}
    assert asyncio.run(executor.query(command))['rowCount'] == 1
    assert executor.results['latest']['rows'][0]['id'] == 'E3'


@pytest.mark.parametrize('suffix,duplicate_name,winner', [
    ('', False, None),
    ('ORDER BY at DESC', False, None),
    ('ORDER BY record_name DESC', False, 'E3'),
    ('ORDER BY 4 DESC', False, 'E3'),
    ('ORDER BY record_name DESC', True, None),
])
def test_sql_latest_uses_only_explicit_business_tie_breaks(monkeypatch, suffix, duplicate_name, winner):
    from app.modules.qa import federated_catalog
    cat = catalog()
    cat['objects']['State']['fields']['record_name'] = {'api': 'record_name', 'name': '记录名称', 'type': 'string', 'pk': False, 'title': False}
    executor = module.Executor(SimpleNamespace(info={'ontology_id': 11}), object(), SimpleNamespace(ontology_id=11), cat)
    saved(executor, 'base', 'Device', [{'id': 'A', 'name': '甲'}])
    names = ['id', 'device_id', 'at', 'record_name']
    table = Table('states', MetaData(), *(Column(name, String) for name in names))
    governed = GovernedTable(table, 'State', {name: table.c[name] for name in names}, projection=frozenset(names), ontology_id=11)
    monkeypatch.setattr(federated_catalog, 'build_catalog', AsyncMock(return_value=cat))
    monkeypatch.setattr(module, 'ensure_governed_tables', AsyncMock())
    monkeypatch.setattr(module, 'governed_tables', lambda *args: {'states': governed})
    executor._permissions = AsyncMock(return_value={'filter': set(names), 'aggregate': {'device_id'}, 'aggregateObject': True})
    result = IteratorResult(SimpleResultMetaData(names), iter([
        ('E1', 'A', '2026-11-01T00:00:00+00:00', 'Z'),
        ('E2', 'A', '2026-11-02T00:00:00+00:00', 'B' if duplicate_name else 'A'),
        ('E3', 'A', '2026-11-02T00:00:00+00:00', 'B'),
    ]))
    monkeypatch.setattr(module, 'run_guarded', AsyncMock(return_value=result))
    command = {'id': 'latest', 'object': 'State', 'sql': f'SELECT id, device_id, at, record_name FROM states {suffix}',
               'navigation': {'fromStep': 'base', 'relationId': 'L'}, 'latest': {'key': 'device_id', 'time': 'at'}}
    if winner is None:
        with pytest.raises(module.AppError) as caught:
            asyncio.run(executor.query(command))
        assert caught.value.code == 'FEDERATED_LATEST_AMBIGUOUS'
    else:
        asyncio.run(executor.query(command))
        assert executor.results['latest']['rows'][0]['id'] == winner


@pytest.mark.parametrize('secondary', ['A', 'B'])
def test_es_latest_pushes_business_tie_break_and_still_rejects_full_ties(monkeypatch, secondary):
    specs = {name: {'path': name, 'exact': name, 'kind': 'timestamp' if name == 'at' else 'string',
                    'type': 'date' if name == 'at' else 'keyword', 'json': False}
             for name in ('_id', 'device_id', 'at', 'record_name')}
    governed = SimpleNamespace(name='states', projection=frozenset(specs))
    tree = sqlglot.parse_one('SELECT _id, device_id, at, record_name FROM states ORDER BY at ASC, device_id DESC, record_name DESC', read='postgres')
    plan = native.Plan(governed, specs, tree)
    monkeypatch.setattr(native, '_validate_single_values', AsyncMock())
    search = AsyncMock(return_value={'aggregations': {'entities': {'buckets': [{'latest_rows': {'hits': {'hits': [
        {'_id': 'E1', 'sort': [2, 'B'], '_source': {'device_id': 'A', 'at': '2026-11-02T00:00:00Z', 'record_name': 'B'}},
        {'_id': 'E2', 'sort': [2, secondary], '_source': {'device_id': 'A', 'at': '2026-11-02T00:00:00Z', 'record_name': secondary}},
    ]}}}]}}})
    monkeypatch.setattr(native, '_search', search)
    if secondary == 'B':
        with pytest.raises(module.AppError) as caught:
            asyncio.run(native._latest({}, {'pitId': 'offline'}, plan, {'key': 'device_id', 'time': 'at'}))
        assert caught.value.code == 'FEDERATED_LATEST_AMBIGUOUS'
    else:
        _, rows = asyncio.run(native._latest({}, {'pitId': 'offline'}, plan, {'key': 'device_id', 'time': 'at'}))
        assert rows[0][0] == 'E1'
    sorts = search.await_args.args[2]['aggs']['entities']['aggs']['latest_rows']['top_hits']['sort']
    assert len(sorts) == 2 and sorts[0] == {'at': {'order': 'desc'}}
    assert sorts[1]['record_name']['order'] == 'desc' and '_id' not in str(sorts)


@pytest.mark.parametrize('remaining', [1, 12])
@pytest.mark.parametrize('base_count', [1, 501])
def test_zero_source_rows_probe_once_preserving_navigation_and_shared_read_budget(monkeypatch, remaining, base_count):
    from app.modules.qa import federated_catalog, federated_values
    cat = catalog()
    executor = module.Executor(SimpleNamespace(info={'ontology_id': 11}), object(), SimpleNamespace(ontology_id=11), cat)
    executor.read_count = module.MAX_READS - remaining
    saved(executor, 'base', 'Device', [{'id': 'A' if i == 0 else f'A{i}', 'name': '甲'} for i in range(base_count)])
    names = ['id', 'device_id', 'state']
    table = Table('states', MetaData(), *(Column(name, String) for name in names))
    governed = GovernedTable(table, 'State', {name: table.c[name] for name in names}, projection=frozenset(names), ontology_id=11)
    monkeypatch.setattr(federated_catalog, 'build_catalog', AsyncMock(return_value=cat))
    monkeypatch.setattr(module, 'ensure_governed_tables', AsyncMock())
    monkeypatch.setattr(module, 'governed_tables', lambda *args: {'states': governed})
    executor._permissions = AsyncMock(return_value={'filter': set(names), 'aggregate': set(names), 'aggregateObject': True})
    execute = AsyncMock(return_value=IteratorResult(SimpleResultMetaData(names), iter([])))
    monkeypatch.setattr(module, 'run_guarded', execute)
    candidate = {'field': 'state', 'queryValue': 'A', 'values': ['A区'], 'complete': True, 'source': {}, 'readAt': 'offline'}
    async def probe(session, conn, user, current_catalog, command, *, on_read, max_reads):
        assert "IN ('A')" in command['sql']
        if max_reads:
            on_read()
            return [candidate]
        return []
    lookup = AsyncMock(side_effect=probe)
    monkeypatch.setattr(federated_values, 'probe_empty_values', lookup)
    command = {'id': 'empty', 'object': 'State', 'sql': "SELECT id, device_id, state FROM states WHERE state = 'A'",
               'navigation': {'fromStep': 'base', 'relationId': 'L'}, 'latest': None}
    first = asyncio.run(executor.query(command))
    second = asyncio.run(executor.query({**command, 'id': 'cached'}))
    assert first['rowCount'] == 0 and first['sample'] == [] and second['reused']
    assert lookup.await_count == (1 if base_count == 1 else 0)
    assert execute.await_count == (1 if base_count == 1 else 2)
    if remaining > 1 and base_count == 1:
        assert first['valueCandidates'] == [candidate] and second['valueCandidates'] == [candidate]
        assert executor.read_count == 2
    else:
        assert executor.read_count == module.MAX_READS - remaining + 1 and not first.get('valueCandidates')
    if remaining == 1:
        with pytest.raises(module.AppError) as caught:
            asyncio.run(executor.query({**command, 'id': 'new', 'sql': command['sql'].replace("'A'", "'B'")}))
        assert caught.value.code == 'FEDERATED_QUERY_LIMIT'
    result = executor.finish({'baseStep': 'empty', 'attachments': [], 'fields': [{'step': 'empty', 'field': 'state', 'label': '状态'}]})
    assert result['rows'] == [] and result['total'] == 0
    assert all('valueCandidates' not in step for step in result['execution']['steps'])


def test_fresh_watermarks_block_only_participating_mirror_sources(monkeypatch):
    from copy import deepcopy
    from app.modules.qa import federated_catalog
    initial = catalog()
    initial['objects']['Device']['kind'] = 'mirror'
    initial['objects']['Device']['source'].update(mirrorCompleteness='full', deletionsAligned=True)
    fresh = deepcopy(initial)
    fresh['objects']['Device']['source'].update(mirrorCompleteness='partial', deletionsAligned=False)
    executor = module.Executor(SimpleNamespace(info={'ontology_id': 11}), None, SimpleNamespace(ontology_id=11), initial)
    monkeypatch.setattr(federated_catalog, 'build_catalog', AsyncMock(return_value=fresh))
    saved(executor, 'unrelated', 'State', [])
    asyncio.run(executor.validate_catalog())
    assert executor.catalog is fresh
    saved(executor, 'used', 'Device', [{'id': 'A', 'name': '甲'}])
    with pytest.raises(module.AppError) as caught:
        asyncio.run(executor.validate_catalog())
    assert caught.value.code == 'FEDERATED_QUERY_INCOMPLETE'
    executor.results.pop('used')
    with pytest.raises(module.AppError) as caught:
        asyncio.run(executor.query({'id': 'new', 'object': 'Device', 'sql': 'SELECT id FROM devices'}))
    assert caught.value.code == 'FEDERATED_QUERY_INCOMPLETE'


def test_numeric_aggregates_use_declared_numbers_without_changing_navigation_keys():
    executor = module.Executor(None, None, None, catalog())
    saved(executor, 'base', 'Device', [
        {'id': 'A', 'cost': 10}, {'id': 'B', 'cost': 20.0},
        {'id': 'C', 'cost': 20}, {'id': 'D', 'cost': None},
    ])
    command = {'baseStep': 'base', 'attachments': [], 'fields': [], 'groupBy': [],
               'aggregates': [{'op': op, 'step': 'base', 'field': 'cost', 'label': op}
                              for op in ('countDistinct', 'sum', 'min', 'max')]}
    assert executor.finish(command)['rows'] == [[2, Decimal('50'), Decimal('10'), Decimal('20')]]
    assert module._key('20') != module._key(20)
    with pytest.raises(module.AppError):
        module._key(20.0)
    executor.catalog['objects']['Device']['fields']['cost']['type'] = 'string'
    executor.results['base']['rows'] = [{'id': 'A', 'cost': '20'}, {'id': 'B', 'cost': 20}]
    command['aggregates'] = command['aggregates'][:1]
    assert executor.finish(command)['rows'] == [[2]]
    executor.catalog['objects']['Device']['fields']['cost']['type'] = 'boolean'
    executor.results['base']['rows'] = [{'id': 'A', 'cost': False}, {'id': 'B', 'cost': True}]
    assert executor.finish(command)['rows'] == [[2]]


@pytest.mark.parametrize('op', ['countDistinct', 'sum', 'avg', 'min', 'max'])
@pytest.mark.parametrize('bad', [True, '20', float('nan'), float('inf'), Decimal('NaN')])
def test_numeric_aggregates_reject_text_boolean_and_nonfinite_source_values(op, bad):
    executor = module.Executor(None, None, None, catalog())
    saved(executor, 'base', 'Device', [{'id': 'A', 'cost': 20}, {'id': 'B', 'cost': bad}])
    command = {'baseStep': 'base', 'attachments': [], 'fields': [], 'groupBy': [],
               'aggregates': [{'op': op, 'step': 'base', 'field': 'cost', 'label': op}]}
    with pytest.raises(module.AppError):
        executor.finish(command)

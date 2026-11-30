"""Offline CDC guard: late commits stay pending and ACK uses exact IDs only."""
import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from sqlalchemy.engine.default import DefaultDialect

from app.modules.data import dm_cdc_source as source


async def main():
    capture = source._capture({'generation': 'a' * 32, 'schema': 'fixture', 'table': 'rows',
                               'primaryKey': 'id', 'primaryKind': 'string', 'readColumns': ['id'],
                               'structureSignature': 'b' * 64, 'bindingSignature': 'c' * 64})
    other = source._capture({**capture, 'generation': 'd' * 32, 'resources': {
        key: name.replace('a' * 32, 'd' * 32) for key, name in capture['resources'].items()}})
    assert set(capture['resources'].values()).isdisjoint(other['resources'].values())
    assert source._tokens('"key with space"') != source._tokens('"keywithspace"')
    assert source._quote('x";DROP TABLE y;--') == '"x"";DROP TABLE y;--"'
    assert source._trigger_matches(source._statements(capture)[2].replace('CREATE TRIGGER', 'CREATE OR REPLACE TRIGGER', 1), capture)
    assert source._trigger_matches(source._trigger_body(capture), capture)
    assert not source._trigger_matches(source._trigger_body(capture).replace("'I'", "'D'", 1), capture)

    class CatalogConnection:
        dialect = DefaultDialect()

        def execute(self, statement, parameters):
            assert parameters['owner'] == 'FIXTURE'
            return [(capture['resources']['journal'], 'TABLE', Decimal(42), 'VALID')]

    catalog = source._objects(CatalogConnection(), capture)
    assert type(catalog[capture['resources']['journal']]['id']) is int
    json.dumps(catalog)  # DM catalog NUMBER values must be safe in PG capture JSON.

    class Row:
        _mapping = {'id': 'late'}

    class Result:
        rowcount = 1

        def __init__(self, rows=()):
            self.rows = rows

        def all(self):
            return self.rows

        def __iter__(self):
            return iter(self.rows)

    class Connection:
        pending = [(2, capture['generation'], 'I', None, 'late', None)]

        def execute(self, statement, params=None):
            if params is not None:
                sql = str(statement)
                assert ' IN (:id0)' in sql and '>' not in sql and '<' not in sql
                assert params == {'generation': capture['generation'], 'id0': 2}
                self.pending = [event for event in self.pending if event[0] != 2]
                return Result()
            if statement.get_final_froms()[0].name == capture['resources']['journal']:
                assert statement.whereclause is None, 'A sequence lower bound can lose late commits'
                return Result(self.pending[:statement._limit_clause.value])
            return Result([Row()])

    conn = Connection()

    async def run(kind, cfg, operation, **kwargs):
        return operation(conn)

    status = {'valid': True, 'pendingCount': 1, 'oldestCapturedAt': None, 'capture': capture}
    with patch.object(source, '_run', run), patch.object(source, '_validate_conn', return_value=status):
        batch = await source.read_changes(source.KIND, {}, capture)
        assert [event['eventId'] for event in batch['events']] == [2]
        assert await source.ack(source.KIND, {}, capture, [2]) == 1
        # Event 1 was allocated earlier but becomes visible after event 2 is ACKed.
        conn.pending.append((1, capture['generation'], 'U', 'late', 'late', None))
        batch = await source.read_changes(source.KIND, {}, capture)
        assert [event['eventId'] for event in batch['events']] == [1]
        assert batch['rows'] == [{'id': 'late'}]

    capture2 = source._capture({**capture, 'schemaVersion': 2,
        'readColumns': ['id', 'state', 'amount', 'note', 'stamp'],
        'imageColumnTypes': {'id': 'VARCHAR(40)', 'state': 'VARCHAR(40)', 'amount': 'NUMBER(20, 10)',
                             'note': 'VARCHAR(4000)', 'stamp': 'TIMESTAMP(6)'}})
    assert source._config_hash(capture2) != source._config_hash(capture)
    sql = source._statements(capture2)
    assert 'JSON_OBJECT' not in '\n'.join(sql)
    assert '"before_2" NUMBER(20, 10)' in sql[1] and '"after_2" NUMBER(20, 10)' in sql[1]
    assert ':OLD."state"' in sql[2] and ':NEW."state"' in sql[2]
    assert ':OLD."note"' in sql[2] and ':NEW."note"' in sql[2]
    assert source._trigger_matches(sql[2], capture2)
    assert not source._trigger_matches(sql[2].replace(':OLD."state"', ':NEW."state"'), capture2)
    at = datetime(2026, 11, 7, 1, 2, 3, 456789, UTC)

    def record(event_id, old_state='A', new_state='B', *, operation='U', old_key='one', new_key='one'):
        value = dict(event_id=event_id, generation=capture2['generation'], operation=operation,
                     old_key=old_key, new_key=new_key, captured_at=at)
        for index, name in enumerate(capture2['readColumns']):
            before = {'id': old_key, 'state': old_state, 'amount': Decimal('0.1000000001'), 'note': None, 'stamp': at}[name]
            after = {'id': new_key, 'state': new_state, 'amount': Decimal('0.2000000001'), 'note': None, 'stamp': at}[name]
            value[f'before_{index}'] = None if operation == 'I' else before
            value[f'after_{index}'] = None if operation == 'D' else after
        return value

    first = source._row_event(capture2, record(3))
    second = source._row_event(capture2, record(4, 'B', 'C'))
    reverted = source._row_event(capture2, record(5, 'C', 'A'))
    assert [(e['before']['state'], e['after']['state']) for e in (first, second, reverted)] == [('A', 'B'), ('B', 'C'), ('C', 'A')]
    assert first['before']['note'] is None and first['before']['amount'] == '0.1000000001'
    assert first['position']['decimalPaths'] == ['before.amount', 'after.amount']
    assert first['at'] == at.isoformat() and first['source'] == 'dm-trigger'
    assert source._row_event(capture2, record(Decimal('3.0')))['eventKey'] == first['eventKey']
    created = source._row_event(capture2, record(6, operation='I', old_key=None))
    deleted = source._row_event(capture2, record(7, operation='D', new_key=None))
    moved = source._row_event(capture2, record(8, new_key='two'))
    assert created['before'] is None and deleted['after'] is None
    assert moved['before']['id'] == 'one' and moved['after']['id'] == 'two'
    numeric_primary = source._capture({**capture2, 'primaryKind': 'integer',
                                      'imageColumnTypes': {**capture2['imageColumnTypes'], 'id': 'NUMBER(38, 0)'}})
    large_key = 10**37
    numeric_record = {**record(8, old_key=Decimal(large_key), new_key=Decimal(large_key + 1)),
                      'before_0': Decimal(large_key), 'after_0': Decimal(large_key + 1)}
    assert source._row_event(numeric_primary, numeric_record)['after']['id'] == large_key + 1
    assert '"old_key" NUMBER(38, 0), "new_key" NUMBER(38, 0)' in source._statements(numeric_primary)[1]
    assert '"old_key" VARCHAR(1600)' in source._statements(capture)[1]
    malformed = [record(0), record(True), record(9, old_key=None), {**record(9), 'before_0': 'wrong'},
                 {**record(9), 'after_2': '0.2'}, {**record(9), 'after_2': 0.2}, {**record(9), 'after_2': Decimal('NaN')},
                 {**record(9), 'after_3': 'x' * 262145}, {**record(9), 'captured_at': None},
                 {**record(9, operation='I', old_key=None), 'before_1': 'invented'}]
    missing = record(9)
    del missing['after_1']
    malformed.append(missing)
    for value in malformed:
        try:
            source._row_event(capture2, value)
        except source.SourceCaptureInvalid:
            pass
        else:
            raise AssertionError('malformed/incomplete image was accepted')

    image_names = [*source.JOURNAL_COLUMNS,
                   *(side for _, old, new in source._image_columns(capture2) for side in (old, new))]
    Row._mapping = {'id': 'one', 'state': 'A', 'amount': Decimal('0.3'), 'note': None, 'stamp': at}
    conn.pending = [tuple(record(3)[name] for name in image_names), tuple(record(4, 'B', 'C')[name] for name in image_names)]
    with patch.object(source, '_run', run), patch.object(source, '_validate_conn', return_value={**status, 'capture': capture2}):
        batch = await source.read_changes(source.KIND, {}, capture2)
        assert [e['after']['state'] for e in batch['events']] == ['B', 'C']
        assert batch['rows'][0]['state'] == 'A'  # Current mirror read does not supply historical images.
        conn.pending = [tuple(record(2, 'C', 'A')[name] for name in image_names)]
        assert (await source.read_changes(source.KIND, {}, capture2))['events'][0]['eventId'] == 2

    class NativeType:
        def __init__(self, value='TIMESTAMP'):
            self.value = value

        def compile(self, dialect):
            return self.value

    native_connection = SimpleNamespace(dialect=DefaultDialect(), execute=lambda *args: [('STAMP', 'TIMESTAMP(3)', 3)])
    with patch.object(source, 'inspect', return_value=SimpleNamespace(
            get_columns=lambda *args, **kwargs: [{'name': 'stamp', 'type': NativeType()}])):
        assert source._native_image_types(native_connection, {**capture2, 'readColumns': ['stamp']}) == {'stamp': 'TIMESTAMP(3)'}
        native_connection.execute = lambda *args: [('STAMP', 'TIMESTAMP(9)', 9)]
        try:
            source._native_image_types(native_connection, {**capture2, 'readColumns': ['stamp']})
        except source.SourceCaptureInvalid as exc:
            assert exc.details['reason'] == 'precision_unsupported'
            assert exc.details['dataType'] == 'TIMESTAMP(9)' and exc.details['dataScale'] == '9'
        else:
            raise AssertionError('unsupported temporal precision was accepted')
    for schema, table, column_name, raw_column, expected_schema, expected_table in (
        ('sales', 'deploy_points', 'stamp', 'STAMP', 'SALES', 'DEPLOY_POINTS'),
        ('SalesSpace', 'DeployPoint', 'CapturedAt', 'CapturedAt', 'SalesSpace', 'DeployPoint'),
        (source.quoted_name('sales', True), source.quoted_name('deploy_points', True),
         source.quoted_name('stamp', True), 'stamp', 'sales', 'deploy_points'),
        ('sales', capture2['resources']['journal'], 'before_4', 'before_4', 'SALES', capture2['resources']['journal']),
    ):
        def read_temporal_catalog(statement, parameters):
            assert parameters == {'owner': expected_schema, 'table': expected_table}
            return [(raw_column, 'TIMESTAMP(3)', Decimal(3))]

        native_connection.execute = read_temporal_catalog
        with patch.object(source, 'inspect', return_value=SimpleNamespace(
                get_columns=lambda *args, **kwargs: [{'name': column_name, 'type': NativeType()}])):
            selected = {**capture2, 'schema': schema, 'table': table, 'readColumns': [column_name]}
            assert source._native_image_types(native_connection, selected) == {column_name: 'TIMESTAMP(3)'}
    with patch.object(source, 'inspect', return_value=SimpleNamespace(
            get_columns=lambda *args, **kwargs: [{'name': 'stamp', 'type': NativeType()}])):
        selected = {**capture2, 'schema': 'sales', 'table': 'deploy_points', 'readColumns': ['stamp']}
        native_connection.execute = lambda *args: [('STAMP', 'TIMESTAMP(3)', None)]
        assert source._native_image_types(native_connection, selected) == {'stamp': 'TIMESTAMP(3)'}
        for rows, reason in (([], 'column_metadata_missing'),
                             ([('STAMP', 'TIMESTAMP', None)], 'precision_metadata_missing'),
                             ([('STAMP', 'TIMESTAMP(3)', Decimal('3.5'))], 'precision_metadata_invalid'),
                             ([('STAMP', 'TIMESTAMP(6)', 3)], 'precision_metadata_invalid'),
                             ([('STAMP', 'TIMESTAMP', 9)], 'precision_unsupported')):
            native_connection.execute = lambda *args: rows
            try:
                source._native_image_types(native_connection, selected)
            except source.SourceCaptureInvalid as exc:
                assert exc.details['reason'] == reason
                assert exc.details['column'] == 'stamp'
            else:
                raise AssertionError('missing or invalid temporal metadata was accepted')
    for lob in ('CLOB', 'NCLOB', 'TEXT', 'LONGVARCHAR'):
        with patch.object(source, 'inspect', return_value=SimpleNamespace(
                get_columns=lambda *args, **kwargs: [{'name': 'stamp', 'type': NativeType(lob)}])):
            try:
                source._native_image_types(native_connection, {**capture2, 'readColumns': ['stamp']})
            except source.SourceCaptureInvalid as exc:
                assert 'LOB' in exc.message
            else:
                raise AssertionError('LOB capture was accepted before a bounded baseline reader exists')

    from app.modules.data import cdc_events, cdc_router, external_cdc
    from app.modules.dynamic import lifecycle_runtime
    from app.modules.semantics import service as semantics

    fact_session = SimpleNamespace(execute=AsyncMock())
    sub = SimpleNamespace(ontology_id=8, object_code='Device', capture=capture2, binding_signature='fixture',
                          last_applied_at=at, applied_count=3, cursor_value={'lastObservedEventId': reverted['eventId']})
    obj = SimpleNamespace(code='Device', properties=[SimpleNamespace(api_name=name, source_column=name)
                                                   for name in capture2['readColumns']])
    with patch.object(semantics, 'invalidate', AsyncMock()), \
            patch.object(lifecycle_runtime, 'retain_observed_change', AsyncMock()) as lifecycle, \
            patch.object(cdc_events, 'emit', AsyncMock()) as emit:
        for event in (first, second, reverted):
            await external_cdc._retain_row_fact(fact_session, sub, obj, event, None, by='DM CDC')
        await external_cdc._archive_applied_rows(fact_session, sub, [first, second, reverted])
        assert [(call.args[3]['state'], call.args[4]['state']) for call in lifecycle.await_args_list] == [('A', 'B'), ('B', 'C'), ('C', 'A')]
        assert [call.kwargs['event_id'] for call in lifecycle.await_args_list] == [e['eventKey'] for e in (first, second, reverted)]
        assert all(call.kwargs['at'] == at for call in lifecycle.await_args_list)
        assert emit.await_count == 3
        stored = fact_session.execute.await_args.args[1]
        assert [row['after_image']['state'] for row in stored] == ['B', 'C', 'A']
        assert all(row['source_position']['schemaVersion'] == 2 for row in stored)
        assert all(not row['source_position']['application']['visibleAtCheckpoint'] for row in stored)

    decimal_event = source._row_event(capture2, {**record(30), 'before_2': Decimal('40.5'), 'after_2': Decimal('0.1')})
    plan = {'field': 'state', 'states': [], 'transitions': [
        {'id': 'decimal-transition', 'from': 'A', 'to': 'B', 'trigger': '动作', 'actionId': 'advance',
         'guard': json.dumps({'v': 1, 'all': [{'field': 'amount', 'op': 'gte', 'value': 40.5}]}),
         'effect': json.dumps({'v': 1, 'set': {'amount': {'value': 0.1}}})}]}
    decimal_session = SimpleNamespace(execute=AsyncMock())
    with patch.object(semantics, 'invalidate', AsyncMock()), \
            patch.object(lifecycle_runtime, 'lifecycle_plan', AsyncMock(return_value=plan)), \
            patch.object(lifecycle_runtime, 'append_change', AsyncMock()) as append, \
            patch.object(cdc_events, 'emit', AsyncMock()):
        await external_cdc._retain_row_fact(decimal_session, sub, obj, decimal_event, None, by='DM CDC')
        await external_cdc._archive_applied_rows(decimal_session, sub, [decimal_event])
        assert append.await_count == 1
        assert append.await_args.args[3]['amount'] == Decimal('40.5')
        assert append.await_args.args[4]['amount'] == Decimal('0.1')
        assert append.await_args.args[5]['id'] == 'decimal-transition'
        assert append.await_args.kwargs['by'] == 'DM CDC'
        assert decimal_event['before']['amount'] == '40.5' and decimal_event['after']['amount'] == '0.1'
        retained = decimal_session.execute.await_args.args[1][0]
        assert retained['after_image']['amount'] == '0.1'

    untouched = {**decimal_event, 'position': {}}
    assert cdc_events.typed_images(untouched, capture2['readColumns'])[0]['amount'] == '40.5'
    for paths, after in [(['after.private'], decimal_event['after']), (['after.missing'], decimal_event['after']),
                         (['after.amount', 'after.amount'], decimal_event['after']),
                         (['after.amount'], {**decimal_event['after'], 'amount': 'NaN'}),
                         (['after.amount'], {**decimal_event['after'], 'amount': 0.1}),
                         (['after.amount'], {**decimal_event['after'], 'amount': ' 0.1'}),
                         ('after.amount', decimal_event['after'])]:
        damaged = {**decimal_event, 'position': {'decimalPaths': paths}, 'after': after}
        rejected_session = SimpleNamespace(execute=AsyncMock())
        try:
            await external_cdc._retain_row_fact(rejected_session, sub, obj, damaged, None, by='DM CDC')
        except Exception as exc:
            assert getattr(exc, 'code', None) == 'CDC_PAYLOAD_INVALID'
        else:
            raise AssertionError('damaged decimal type evidence was accepted')
        rejected_session.execute.assert_not_awaited()

    saved = SimpleNamespace(capture=capture, restart_required=False, binding_signature=capture['bindingSignature'],
                            cursor_value={}, installed=True, pending_ack=[2], plan_digest='e' * 64)
    binding = SimpleNamespace(lock_version=1)
    datasource = SimpleNamespace(type=cdc_router.DsType.dm8, code='source')
    fresh_capture = {key: capture[key] for key in ('schema', 'table', 'primaryKey', 'primaryKind',
                                                  'readColumns', 'structureSignature', 'bindingSignature')}
    planned_type = {'id': 'VARCHAR(40)'}

    async def preview(kind, cfg, requested):
        return {'capture': source._capture({**requested, 'imageColumnTypes': dict(planned_type)}),
                'planDigest': 'f' * 64}

    plan_session = SimpleNamespace(flush=AsyncMock())
    with patch.object(cdc_router, 'authorize'), patch.object(cdc_router, '_lock', AsyncMock()), \
            patch.object(cdc_router, '_audit', AsyncMock()), \
            patch.object(cdc_router, '_version_context', AsyncMock(side_effect=lambda *args: (
                None, datasource, binding, {}, dict(fresh_capture)))), \
            patch.object(external_cdc, 'require_schema', AsyncMock()), \
            patch.object(external_cdc, 'require_paused', AsyncMock(return_value=saved)), \
            patch.object(source, 'plan', preview):
        await cdc_router.cdc_plan('Device', cdc_router.PlanIn(version=1), plan_session, SimpleNamespace(id=1), None)
        assert saved.capture['schemaVersion'] == 2 and saved.capture['generation'] != capture['generation']
        assert not saved.installed and not saved.pending_ack
        assert saved.cursor_value['retiredCaptures'][0]['pendingAck'] == [2]
        assert saved.cursor_value['retiredCaptures'][0]['capture'] == capture
        installed_generation = saved.capture['generation']
        saved.capture['resourceIds'] = {'journal': 1, 'metadata': 2, 'trigger': 3}
        saved.capture['bootstrapFenced'] = True
        await cdc_router.cdc_plan('Device', cdc_router.PlanIn(version=1), plan_session, SimpleNamespace(id=1), None)
        assert saved.capture['generation'] == installed_generation and saved.capture['bootstrapFenced']
        assert saved.capture['resourceIds']['journal'] == 1
        planned_type['id'] = 'VARCHAR(80)'
        await cdc_router.cdc_plan('Device', cdc_router.PlanIn(version=1), plan_session, SimpleNamespace(id=1), None)
        assert saved.capture['generation'] != installed_generation
        assert len(saved.cursor_value['retiredCaptures']) == 2

    from pydantic import ValidationError

    assert not cdc_router.PlanIn.model_validate({'version': 1}).preview_only
    for invalid_mode in ('true', 'false', 1, 0, None, [], {}):
        try:
            cdc_router.PlanIn.model_validate({'version': 1, 'previewOnly': invalid_mode})
        except ValidationError:
            pass
        else:
            raise AssertionError('previewOnly accepted a non-boolean mode')
    active = SimpleNamespace(capture=deepcopy(capture), enabled=True, installed=True, pending_ack=[2],
                             cursor_value={'retiredCaptures': [{'capture': {'generation': 'retained'}}]},
                             plan_digest='e' * 64, phase='streaming')
    original = deepcopy(vars(active))
    readonly_session = SimpleNamespace(flush=AsyncMock(), add=Mock())
    with patch.object(cdc_router, 'authorize'), patch.object(cdc_router, '_lock', AsyncMock()) as lock, \
            patch.object(cdc_router, '_audit', AsyncMock()) as audit, \
            patch.object(cdc_router, '_version_context', AsyncMock(side_effect=lambda *args: (
                None, datasource, binding, {}, dict(fresh_capture)))), \
            patch.object(external_cdc, 'require_schema', AsyncMock()), \
            patch.object(external_cdc, 'subscription', AsyncMock(return_value=active)), \
            patch.object(external_cdc, 'require_paused', AsyncMock(return_value=active)) as paused, \
            patch.object(source, 'plan', preview), patch.object(source, 'install', AsyncMock()) as installer:
        result = await cdc_router.cdc_plan('Device', cdc_router.PlanIn(version=1, previewOnly=True),
                                          readonly_session, SimpleNamespace(id=1), None)
        assert result['previewOnly'] and result['requiresPause']
        assert result['capture']['schemaVersion'] == 2
        assert result['capture']['generation'] != capture['generation']
        assert vars(active) == original
        paused.assert_not_awaited()
        lock.assert_not_awaited()
        audit.assert_not_awaited()
        readonly_session.flush.assert_not_awaited()
        readonly_session.add.assert_not_called()
        try:
            await cdc_router.cdc_install('Device', cdc_router.InstallIn(version=1, planDigest=result['planDigest']),
                                         readonly_session, SimpleNamespace(id=1), None)
        except Exception as exc:
            assert getattr(exc, 'code', None) == 'CDC_PLAN_REQUIRED'
        else:
            raise AssertionError('unretained preview plan was installed')
        installer.assert_not_awaited()
    print('CDC offline guard passed; no databases were opened')


if __name__ == '__main__':
    asyncio.run(main())

"""Pure SQL/DSL and mocked transport checks; no application startup or real source access."""
import asyncio
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot
from sqlalchemy import Column, MetaData, String, Table, select

from app.modules.data import elasticsearch_native as native


def test_logical_request_reuses_pit_and_closes_it_once(monkeypatch):
    opened, closed = AsyncMock(return_value='private-pit'), AsyncMock()
    monkeypatch.setattr(native, 'source_context', AsyncMock(return_value=({'host': 'local'}, 'docs', {'id': {'kind': 'string'}})))
    monkeypatch.setattr(native.es, 'open_snapshot', opened)
    monkeypatch.setattr(native.es, 'close_snapshot', closed)

    async def run():
        async with AsyncExitStack() as stack:
            session = SimpleNamespace(info={'local_read_stack': stack})
            governed = SimpleNamespace(ontology_id=21, table=SimpleNamespace(info={'elasticsearch': {'datasource': 'DS-ES'}}))
            async with native.source_snapshot(session, governed) as first:
                identity = first[2]['readSnapshotId']
            assert closed.await_count == 0
            async with native.source_snapshot(session, governed) as second:
                assert second[2]['readSnapshotId'] == identity
                assert second[2]['pitId'] == 'private-pit'
            assert opened.await_count == 1
        assert closed.await_count == 1

    asyncio.run(run())


def plan(sql):
    specs = {
        '_id': {'path': '_id', 'exact': '_id', 'type': 'keyword', 'kind': 'string', 'json': False},
        'status': {'path': 'status', 'exact': 'status', 'type': 'keyword', 'kind': 'string', 'json': False},
        'score': {'path': 'score', 'exact': 'score', 'type': 'integer', 'kind': 'integer', 'json': False},
    }
    governed = SimpleNamespace(name='documents', projection=frozenset(specs))
    return native.Plan(governed, specs, sqlglot.parse_one(sql, read='postgres'))


def test_unwraps_generated_count_without_losing_scope_and_rejects_join():
    query = plan('SELECT count(*) AS n FROM (SELECT _id FROM documents WHERE status = \'active\') AS q')
    assert query.tree.find(sqlglot.exp.Where) is not None
    assert 'active' in str(query.where)
    with pytest.raises(Exception, match='JOIN'):
        plan('SELECT d._id FROM documents d JOIN other o ON d._id = o._id')


def test_detail_pages_reuse_snapshot_cursor(monkeypatch):
    monkeypatch.setattr(native, '_validate_single_values', AsyncMock())
    search = AsyncMock(side_effect=[
        {'hits': {'hits': [{'_id': 'a', '_source': {'score': 10}, 'sort': [1]}]}},
        {'hits': {'hits': [{'_id': 'b', '_source': {'score': 20}, 'sort': [2]}]}},
    ])
    monkeypatch.setattr(native, '_search', search)
    snapshot = {'pitId': 'offline'}
    keys, rows = asyncio.run(native._rows({}, snapshot, plan('SELECT _id, score FROM documents LIMIT 1')))
    assert keys == ['_id', 'score'] and rows == [('a', 10)]
    _, rows = asyncio.run(native._rows({}, snapshot, plan('SELECT _id, score FROM documents LIMIT 1 OFFSET 1')))
    assert rows == [('b', 20)]
    assert search.await_args.args[2]['search_after'] == [1]


@pytest.mark.asyncio
async def test_federation_stream_keeps_projection_and_filter_across_pit_batches(monkeypatch):
    query = plan("SELECT _id, score FROM documents WHERE status = 'active'")
    table = Table('documents', MetaData(), Column('_id', String), Column('status', String), Column('score', String))
    table.info['elasticsearch'] = {'datasource': 'offline', 'index': 'documents'}
    governed = SimpleNamespace(table=table, name=table.name, ontology_id=11, projection=query.governed.projection,
                               source_metadata={'objectType': 'Document'})
    session = SimpleNamespace(info={})
    source = native.NativeSource(session, governed, {})
    source.snapshot_context = {}, query.specs, {'pitId': 'offline', 'readSnapshotId': 'read', 'snapshotStartedAt': ''}
    validate = AsyncMock()
    search = AsyncMock(side_effect=[
        {'hits': {'hits': [{'_id': 'a', '_source': {'score': 10}, 'sort': [1]},
                          {'_id': 'b', '_source': {'score': 20}, 'sort': [2]}]}},
        {'hits': {'hits': [{'_id': 'c', '_source': {'score': 30}, 'sort': [3]}]}},
    ])
    monkeypatch.setattr(native, '_validate_single_values', validate)
    monkeypatch.setattr(native, '_search', search)
    monkeypatch.setattr(native, 'MAX_RESULT', 1)
    stmt = select(table.c._id, table.c.score).where(table.c.status == 'active')
    batches = [batch async for batch in source.stream_rows(stmt, 2)]
    assert batches == [[{'_id': 'a', 'score': 10}, {'_id': 'b', 'score': 20}], [{'_id': 'c', 'score': 30}]]
    first, second = [call.args[2] for call in search.await_args_list]
    assert first['query'] == second['query'] == query.where
    assert first['_source'] == second['_source'] == ['score']
    assert 'search_after' not in first and second['search_after'] == [2]
    assert validate.await_count == 1 and source.source_metadata['readSnapshotId'] == 'read'


def test_null_negation_preserves_sql_unknown():
    query = plan("SELECT _id FROM documents WHERE NOT(status = 'active')")
    assert 'exists' in str(query.where)
    assert 'must_not' in str(query.where)
    unknown = plan('SELECT _id FROM documents WHERE score NOT IN (1, NULL)')
    assert unknown.where == {'match_none': {}}
    between = plan('SELECT _id FROM documents WHERE score BETWEEN NULL AND 100')
    assert 'None' not in str(between.where)
    assert {'match_none': {}} in between.where['bool']['filter']


@pytest.mark.parametrize('predicate,present', [
    ('score IS NULL', False),
    ('score IS NOT NULL', True),
    ('NOT(score IS NULL)', True),
    ('NOT(score IS NOT NULL)', False),
])
def test_postgres_null_predicates_keep_negation_with_navigation(predicate, present):
    sql = f'SELECT _id FROM documents WHERE {predicate}'
    query = plan(sql)
    exists = {'exists': {'field': 'score'}}
    missing = {'bool': {'must_not': [exists]}}
    yes, no = (exists, missing) if present else (missing, exists)
    assert query.where == yes
    assert query.predicate(query.tree.args['where'].this) == (yes, no)
    if predicate == 'score IS NOT NULL':
        # PostgreSQL stores NOT on Is itself, rather than wrapping it in Not.
        assert isinstance(query.tree.args['where'].this, sqlglot.exp.Is)
        assert query.tree.args['where'].this.args.get('negate') is True
    tree = sqlglot.parse_one(sql, read='postgres')
    tree.where(sqlglot.exp.In(
        this=sqlglot.exp.column('score', table='documents', quoted=True),
        expressions=[sqlglot.exp.Literal.number(value) for value in (1, 2, 3)],
    ), append=True, copy=False)
    # Federated navigation serializes and parses the augmented SQL before execution.
    navigated = plan(tree.sql(dialect='postgres'))
    assert navigated.where == {'bool': {'filter': [yes, {'terms': {'score': [1, 2, 3]}}]}}


@pytest.mark.parametrize('predicate', ['IS TRUE', 'IS NOT TRUE', 'IS FALSE', 'IS NOT FALSE'])
def test_boolean_is_predicates_remain_unsupported(predicate):
    with pytest.raises(Exception, match='该过滤表达式'):
        plan(f'SELECT _id FROM documents WHERE score {predicate}')


def test_unsafe_exact_mapping_stays_readable_but_rejects_scalar_use():
    query = plan('SELECT status FROM documents')
    query.specs['status']['exact'] = None
    query.specs['status']['exactUnavailableReason'] = 'ignore_above 会改变原值'
    assert query.column(sqlglot.exp.column('status'))[0] == 'status'
    with pytest.raises(Exception, match='改变原值'):
        query.column(sqlglot.exp.column('status'), exact=True)


def test_array_aggregate_is_rejected_before_returning_a_value(monkeypatch):
    query = plan('SELECT sum(score) AS total FROM documents')
    search = AsyncMock(return_value={'aggregations': {'invalid_arrays': {'doc_count': 1}}})
    monkeypatch.setattr(native, '_search', search)
    with pytest.raises(Exception, match='数组'):
        asyncio.run(native._aggregates({}, {'pitId': 'offline'}, query))
    body = search.await_args.args[2]
    assert 'runtime_mappings' in body and body['size'] == 0
    assert 'params._source' in body['runtime_mappings']['__rengu_array_guard']['script']['source']


def test_distinct_is_exact_composite_pagination(monkeypatch):
    query = plan('SELECT count(DISTINCT status) FROM documents')
    search = AsyncMock(side_effect=[
        {'aggregations': {'distinct_values': {'buckets': [{'key': {'v': 'a'}}, {'key': {'v': 'b'}}], 'after_key': {'v': 'b'}}}},
        {'aggregations': {'distinct_values': {'buckets': [{'key': {'v': 'c'}}]}}},
    ])
    monkeypatch.setattr(native, '_search', search)
    assert asyncio.run(native._distinct({}, {'pitId': 'offline'}, query, 'status', query.where)) == 3
    assert search.await_args.args[2]['aggs']['distinct_values']['composite']['after'] == {'v': 'b'}


@pytest.mark.parametrize('pattern', [r'%a\\b%', r'100\%', r'%100\%%'])
def test_generated_like_keeps_one_escape_and_literal_backslashes(monkeypatch, pattern):
    table = Table('documents', MetaData(), Column('status', String))
    table.info['elasticsearch'] = {'datasource': 'offline', 'index': 'offline'}
    governed = SimpleNamespace(table=table, ontology_id=11, source_metadata={})
    source = native.NativeSource(None, governed, {'status': 'status'})
    execute = AsyncMock()
    monkeypatch.setattr(native, 'execute', execute)
    asyncio.run(source.execute(select(table.c.status).where(table.c.status.ilike(pattern, escape='\\'))))
    tree = execute.await_args.args[2]
    escape = tree.find(sqlglot.exp.Escape)
    assert escape.expression.this == '\\'
    assert escape.this.expression.this == pattern
    with pytest.raises(Exception, match='默认反斜杠'):
        plan("SELECT status FROM documents WHERE status LIKE '%a%' ESCAPE 'xx'")


def test_role_scope_like_does_not_turn_literal_percent_into_a_wildcard(monkeypatch):
    from app.common import auth, sql_guard

    table = Table('documents', MetaData(), Column('status', String))
    governed = SimpleNamespace(table=table, scope_object_type='Document')
    session, user = SimpleNamespace(info={}), SimpleNamespace(attrs={})
    monkeypatch.setattr(auth, 'row_filter', AsyncMock(return_value={}))
    monkeypatch.setattr(sql_guard, '_condition', lambda *args: table.c.status.like(r'100\%', escape='\\'))
    execute = AsyncMock()
    monkeypatch.setattr(native, 'execute', execute)

    asyncio.run(native.run_guarded(session, user, sqlglot.parse_one('SELECT status FROM documents'), governed))
    predicate = execute.await_args.args[3]
    assert plan('SELECT status FROM documents').predicate(predicate)[0] == {
        'wildcard': {'status': {'value': '100%', 'case_insensitive': False}},
    }


def test_native_budget_includes_source_metadata(monkeypatch):
    async def delayed_metadata(*args):
        await asyncio.sleep(0.02)
    monkeypatch.setattr(native, 'get_settings', lambda: SimpleNamespace(qa_statement_timeout_ms=1))
    monkeypatch.setattr(native, 'source_context', delayed_metadata)
    with pytest.raises(native.AppError) as caught:
        asyncio.run(native.execute(None, None, sqlglot.parse_one('SELECT 1')))
    assert caught.value.code == 'ES_QUERY_TIMEOUT' and caught.value.status_code == 504


def test_native_budget_includes_opening_pit(monkeypatch):
    async def delayed_open(*args):
        await asyncio.sleep(0.02)

    monkeypatch.setattr(native, 'get_settings', lambda: SimpleNamespace(qa_statement_timeout_ms=1))
    monkeypatch.setattr(native, 'source_context', AsyncMock(return_value=({}, 'docs', {})))
    monkeypatch.setattr(native.es, 'open_snapshot', delayed_open)
    governed = SimpleNamespace(ontology_id=21, table=SimpleNamespace(info={'elasticsearch': {'datasource': 'DS-ES'}}))
    with pytest.raises(native.AppError) as caught:
        asyncio.run(native.execute(SimpleNamespace(info={}), governed, sqlglot.parse_one('SELECT 1')))
    assert caught.value.code == 'ES_QUERY_TIMEOUT' and caught.value.status_code == 504


@pytest.mark.parametrize('stage', ['metadata', 'pit'])
def test_snapshot_transport_failures_remain_read_errors(monkeypatch, stage):
    failed = AsyncMock(side_effect=native.es.ElasticsearchError('offline source failure'))
    monkeypatch.setattr(native, 'source_context', failed if stage == 'metadata' else AsyncMock(return_value=({}, 'docs', {})))
    monkeypatch.setattr(native.es, 'open_snapshot', failed if stage == 'pit' else AsyncMock(return_value='offline'))
    governed = SimpleNamespace(ontology_id=21, table=SimpleNamespace(info={'elasticsearch': {'datasource': 'DS-ES'}}))
    with pytest.raises(native.AppError) as caught:
        asyncio.run(native.execute(SimpleNamespace(info={}), governed, sqlglot.parse_one('SELECT 1')))
    assert caught.value.code == 'ES_READ_FAILED' and caught.value.status_code == 503


def test_qa_preindex_cannot_send_native_virtual_tables_to_postgres(monkeypatch):
    from app.modules.qa import chain
    binding = SimpleNamespace(storage_kind='elasticsearch')
    monkeypatch.setattr(chain, '_qa_read_binding', AsyncMock(return_value=binding))
    session = SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock())
    with pytest.raises(native.AppError) as caught:
        asyncio.run(chain._read_distinct_values(session, None, None, 31))
    assert caught.value.code == 'ES_VALUE_INDEX_UNAVAILABLE'
    with pytest.raises(native.AppError) as caught:
        asyncio.run(chain._read_table_count(session, None))
    assert caught.value.code == 'ES_VALUE_INDEX_UNAVAILABLE'
    session.execute.assert_not_called()
    session.scalar.assert_not_called()


@pytest.mark.parametrize('sql', [
    'SELECT d.status, COUNT(*) AS n FROM documents d GROUP BY status ORDER BY COUNT(1) DESC, d.status LIMIT 100',
    'SELECT status, COUNT(1) AS n FROM documents d GROUP BY d.status ORDER BY COUNT(*) DESC, status LIMIT 100',
    'SELECT d.status, COUNT(d._id) AS n FROM documents d GROUP BY status ORDER BY COUNT(*) DESC LIMIT 100',
])
def test_group_order_matches_authorized_columns_and_equivalent_counts(monkeypatch, sql):
    query = plan(sql)
    monkeypatch.setattr(native, '_validate_single_values', AsyncMock())
    search = AsyncMock(return_value={'aggregations': {
        'groups': {'buckets': [{'key': 'active', 'doc_count': 7}], 'sum_other_doc_count': 0, 'doc_count_error_upper_bound': 0},
        'missing': {'doc_count': 0},
    }})
    monkeypatch.setattr(native, '_search', search)
    keys, rows = asyncio.run(native._aggregates({}, {'pitId': 'offline'}, query))
    assert keys == ['status', 'n'] and rows == [('active', 7)]
    assert search.await_args.args[2]['aggs']['groups']['terms']['order'][0] == {'_count': 'desc'}


def test_group_metric_order_without_a_bounded_window_stays_rejected(monkeypatch):
    query = plan('SELECT status, COUNT(*) AS n FROM documents GROUP BY status ORDER BY COUNT(*) DESC')
    monkeypatch.setattr(native, '_validate_single_values', AsyncMock())
    search = AsyncMock()
    monkeypatch.setattr(native, '_search', search)
    with pytest.raises(native.AppError, match='10000'):
        asyncio.run(native._aggregates({}, {'pitId': 'offline'}, query))
    search.assert_not_called()


def test_aggregate_identity_does_not_merge_nullable_counts_or_unknown_sources():
    query = plan('SELECT status, COUNT(*) AS n FROM documents d GROUP BY status')
    parse = lambda text: sqlglot.parse_one(text, read='postgres')
    assert query.expression_identity(parse('d.status')) == query.expression_identity(parse('status'))
    assert query.expression_identity(parse('documents.status')) == query.expression_identity(parse('status'))
    assert query.expression_identity(parse('SUM(d.score)')) == query.expression_identity(parse('SUM(score)'))
    assert query.expression_identity(parse('COUNT(score)')) != query.expression_identity(parse('COUNT(*)'))
    with pytest.raises(native.AppError):
        query.expression_identity(parse('SUM(other.score)'))
    with pytest.raises(native.AppError):
        query.expression_identity(parse('COUNT(NULL)'))


def test_order_by_unprojected_aggregate_stays_rejected(monkeypatch):
    query = plan('SELECT status, COUNT(*) AS n FROM documents GROUP BY status ORDER BY SUM(score) DESC')
    search = AsyncMock()
    monkeypatch.setattr(native, '_search', search)
    with pytest.raises(native.AppError, match='已投影'):
        asyncio.run(native._aggregates({}, {'pitId': 'offline'}, query))
    search.assert_not_called()


def test_role_scope_values_use_native_guard_without_postgres_fallback(monkeypatch):
    from app.common import sql_guard
    from app.modules.admin import roles
    table = Table('documents', MetaData(), Column('status', String))
    statement = select(table.c.status).where(table.c.status.is_not(None)).group_by(table.c.status)
    session = SimpleNamespace(connection=AsyncMock(return_value=object()), scalars=AsyncMock())
    reader = AsyncMock(return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: ['active'])))
    monkeypatch.setattr(sql_guard, 'run_guarded', reader)
    governed = SimpleNamespace(storage_kind='elasticsearch')
    viewer = object()
    assert asyncio.run(roles._scope_values(session, viewer, governed, statement)) == ['active']
    assert reader.await_args.args[2] is viewer and reader.await_args.kwargs['session'] is session
    assert 'GROUP BY' in reader.await_args.args[1] and 'LIMIT 10001' in reader.await_args.args[1]
    session.scalars.assert_not_called()
    reader.side_effect = native.unsupported('offline unsafe mapping')
    assert asyncio.run(roles._scope_values(session, viewer, governed, statement)) == []
    reader.side_effect = native.AppError('offline unavailable', code='ES_READ_FAILED', status_code=503)
    with pytest.raises(native.AppError):
        asyncio.run(roles._scope_values(session, viewer, governed, statement))
    session.scalars.assert_not_called()


@pytest.mark.parametrize('old_type,old_port,changes,requires_password', [
    ('Elasticsearch', 9200, {}, False),
    ('Elasticsearch', 9300, {}, True),
    ('MySQL', 9200, {}, True),
    ('Elasticsearch', 9200, {'host': 'changed.example'}, True),
    ('Elasticsearch', 9200, {'user': 'changed-reader'}, True),
    ('Elasticsearch', 9200, {'port': 9201}, True),
])
def test_datasource_password_follows_effective_connection_target(monkeypatch, old_type, old_port, changes, requires_password):
    from app.modules.data import external_cdc, service
    from app.modules.data.models import DsType
    from app.modules.data.schemas import DatasourceUpdate
    monkeypatch.setattr(external_cdc, 'schema_ready', AsyncMock(return_value=False))
    source = SimpleNamespace(name='offline', type=DsType(old_type), host='offline.example',
                             port=old_port, username='reader', password_enc='opaque-fixture',
                             database='*', ssl=False, sync_mode=service.DsSyncMode.manual, sync_cron='-')
    svc = service.DatasourceService(SimpleNamespace(info={'ontology_id': 11}))
    svc.get = AsyncMock(return_value=source)
    svc.repo.update = AsyncMock(return_value=source)
    body = DatasourceUpdate(**{'name': 'offline', 'type': 'Elasticsearch', 'host': 'offline.example', 'user': 'reader', **changes})
    if requires_password:
        with pytest.raises(service.PasswordRequired):
            asyncio.run(svc.update('offline', body, actor='reader'))
        svc.repo.update.assert_not_called()
    else:
        asyncio.run(svc.update('offline', body, actor='reader'))
        assert svc.repo.update.await_args.args[1]['port'] == 9200
        assert 'password_enc' not in svc.repo.update.await_args.args[1]


def test_native_metadata_reloads_orm_identity_and_properties():
    session = SimpleNamespace(info={'ontology_id': 11}, execute=AsyncMock(return_value=[]),
                              scalar=AsyncMock(side_effect=[None, None, None]))
    assert asyncio.run(native.governed_sources(session, 11, set(), set())) == ({}, set())
    registered = session.execute.await_args.args[0]
    assert registered.get_execution_options()['populate_existing'] is True and registered._with_options
    table = Table('documents', MetaData())
    table.info['elasticsearch'] = {'datasource': 'offline'}
    governed = SimpleNamespace(table=table, object_type='Offline')
    with pytest.raises(native.AppError):
        asyncio.run(native.source_context(session, governed))
    assert all(call.args[0].get_execution_options()['populate_existing'] is True for call in session.scalar.await_args_list)
    assert session.scalar.await_args_list[0].args[0]._with_options


def test_es_keyword_uses_exact_id_and_preserves_text_search_permissions():
    from sqlalchemy.dialects import postgresql
    from app.modules.qa.explore_api import Bound, ExploreIn
    table = Table('documents', MetaData(), Column('_id', String), Column('status', String), Column('secret', String))
    bound = Bound.__new__(Bound)
    bound.source = SimpleNamespace(is_elasticsearch=True)
    bound.out = ['id', 'status', 'secret']
    bound.id_col = table.c._id
    bound.cols = {'id': table.c._id, 'status': table.c.status, 'secret': table.c.secret}
    bound.props = {key: SimpleNamespace(searchable=True, filterable=False, sortable=False,
                                       is_sensitive=key == 'secret', visibility='normal')
                   for key in bound.cols}
    statement = bound.where(select(table.c._id, table.c.status), ExploreIn(kw='not-found'))
    dialect = postgresql.dialect()
    dialect._backslash_escapes = False
    tree = sqlglot.parse_one(str(statement.compile(dialect=dialect, compile_kwargs={'literal_binds': True})), read='postgres')
    assert 'secret' not in tree.args['where'].sql()
    assert tree.find(sqlglot.exp.EQ).this.name == '_id'
    assert tree.find(sqlglot.exp.ILike).this.this.name == 'status'
    query = plan(tree.sql(dialect='postgres'))
    assert 'ids' in str(query.where) and 'wildcard' in str(query.where)


@pytest.mark.parametrize('tail,limit', [
    ('LIMIT 1', 1), ('FETCH FIRST 1 ROW ONLY', 1), ('FETCH NEXT 5 ROWS ONLY', 5), ('FETCH FIRST ROW ONLY', 1),
])
def test_native_limit_and_fetch_keep_the_same_row_budget(tail, limit):
    sql = f'SELECT _id FROM documents {tail}'
    assert plan(sql).limit == limit
    assert plan(f'SELECT * FROM ({sql}) AS _qa LIMIT 201').limit == limit


@pytest.mark.parametrize('fetch', [
    sqlglot.exp.Fetch(count=sqlglot.exp.Literal.number(1), limit_options=sqlglot.exp.LimitOptions(with_ties=True)),
    sqlglot.exp.Fetch(count=sqlglot.exp.Literal.number(1), limit_options=sqlglot.exp.LimitOptions(percent=True)),
    sqlglot.exp.Fetch(count=sqlglot.exp.Literal.number(0)),
    sqlglot.exp.Fetch(count=sqlglot.exp.Literal.string('1')),
])
def test_native_fetch_rejects_non_exact_row_limits(fetch):
    with pytest.raises(native.AppError):
        native._number(fetch)


@pytest.mark.parametrize('direction,nulls,expected', [
    ('DESC', 'LAST', ['b', 'a', None]), ('DESC', 'FIRST', [None, 'b', 'a']),
    ('ASC', 'LAST', ['a', 'b', None]), ('ASC', 'FIRST', [None, 'a', 'b']),
])
def test_metric_order_secondary_group_keeps_explicit_null_position(monkeypatch, direction, nulls, expected):
    query = plan(f'SELECT status, COUNT(*) AS n FROM documents GROUP BY status '
                 f'ORDER BY n DESC, status {direction} NULLS {nulls} LIMIT 10')
    monkeypatch.setattr(native, '_validate_single_values', AsyncMock())
    monkeypatch.setattr(native, '_search', AsyncMock(return_value={'aggregations': {
        'groups': {'buckets': [{'key': 'a', 'doc_count': 1}, {'key': 'b', 'doc_count': 1}],
                   'sum_other_doc_count': 0, 'doc_count_error_upper_bound': 0},
        'missing': {'doc_count': 1},
    }}))
    _, rows = asyncio.run(native._aggregates({}, {'pitId': 'offline'}, query))
    assert [row[0] for row in rows] == expected
    assert [row[1] for row in rows] == [1, 1, 1]


@pytest.mark.parametrize('expression,expected', [
    ("CAST('007' AS TEXT)", '007'), ("CAST('literal' AS VARCHAR)", 'literal'),
    ('CAST(TRUE AS BOOLEAN)', True), ('CAST(20 AS INTEGER)', 20),
    ('CAST(-32768 AS SMALLINT)', -32768), ('CAST(9223372036854775807 AS BIGINT)', 9223372036854775807),
    ('CAST(NULL AS INTEGER)', None), ("CAST('2026-11-06' AS DATE)", '2026-11-06'),
])
def test_native_constant_cast_accepts_only_proven_lossless_conversions(expression, expected):
    query = plan('SELECT _id FROM documents')
    assert query.value(sqlglot.parse_one(expression, read='postgres')) == expected


@pytest.mark.parametrize('expression', [
    'CAST(1.8 AS INTEGER)', "CAST('20' AS INTEGER)", 'CAST(TRUE AS TEXT)',
    'CAST(2147483648 AS INTEGER)', 'CAST(32768 AS SMALLINT)',
    "CAST('abcd' AS VARCHAR(2))", "CAST('2026-11-06T12:00:00' AS DATE)",
    "CAST('2026-11-06' AS TIMESTAMP)", "CAST('2026-02-30' AS DATE)",
])
def test_native_constant_cast_never_discards_unknown_conversion_semantics(expression):
    with pytest.raises(native.AppError) as caught:
        plan(f'SELECT _id FROM documents WHERE score = {expression}')
    assert caught.value.code == 'ES_QUERY_UNSUPPORTED'


@pytest.mark.parametrize('target', ['TEXT', 'VARCHAR'])
@pytest.mark.parametrize('operator', ['LIKE', 'ILIKE'])
def test_native_like_column_cast_only_allows_lossless_text(target, operator):
    query = plan(f"SELECT _id FROM documents WHERE CAST(status AS {target}) {operator} 'ab%'")
    assert query.where == {'wildcard': {'status': {'value': 'ab*', 'case_insensitive': operator == 'ILIKE'}}}


@pytest.mark.parametrize('expression', [
    'CAST(status AS VARCHAR(2))', 'CAST(status AS CHAR(2))', 'CAST(status AS INTEGER)',
    'CAST(status AS BOOLEAN)', 'CAST(score AS TEXT)', 'CAST(score AS VARCHAR)',
])
@pytest.mark.parametrize('operator', ['LIKE', 'ILIKE'])
def test_native_like_column_cast_never_discards_length_or_type(expression, operator):
    with pytest.raises(native.AppError) as caught:
        plan(f"SELECT _id FROM documents WHERE {expression} {operator} 'ab'")
    assert caught.value.code == 'ES_QUERY_UNSUPPORTED'

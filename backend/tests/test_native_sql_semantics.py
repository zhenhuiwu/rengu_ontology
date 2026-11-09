"""Native SQL semantic regression definitions. No live source or model requests."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot

from app.core.errors import AppError
from app.modules.qa import native_sql_semantics as native
from app.modules.qa.federated_semantics import validate_requirements
from app.modules.qa.generation_budget import GenerationBudget


CATALOG = {'fingerprint': 'current', 'objects': {'Observation': {
    'id': 'Observation', 'name': '观测记录', 'table': 'observations', 'kind': 'elasticsearch',
    'countStar': True, 'source': {'sourceType': 'Elasticsearch'}, 'fields': {
        'temperature': {'api': 'temperature', 'name': 'temperature', 'type': 'decimal',
                        'semanticEvidence': ['temperature'], 'operations': ['read', 'group', 'avg', 'sum', 'count', 'countDistinct']},
        'observed_at': {'api': 'observed_at', 'name': '观测时间', 'type': 'timestamp',
                        'semanticEvidence': ['观测时间'], 'operations': ['read', 'group', 'order']},
    },
}}}
BINDINGS = {'observations': SimpleNamespace(name='observations', storage_kind='elasticsearch',
                                           projection=frozenset({'temperature', 'observed_at'}))}


def requirement(text='温度', field='temperature', op=None):
    return {'text': text, 'object': 'Observation', 'field': field, 'op': op,
            'alias': '数量' if field is None else '日期' if field == 'observed_at' else '温度',
            'evidence': '观测记录' if field is None else '观测时间' if field == 'observed_at' else 'temperature'}


async def check(monkeypatch, sql, question, requirements, *, cache=None, budget=None, previous=None):
    async def generate_translations(llm, catalog, shared_budget):
        async def generate():
            return [{'object': 'Observation', 'field': 'temperature', 'source': 'temperature', 'alias': '温度'}]
        return await shared_budget.run(generate)

    async def concepts(llm, catalog, current_question, previous_question, *, budget, translations, inherited=None):
        async def generate():
            return validate_requirements({'requirements': requirements, 'missing': []}, catalog,
                                         current_question, previous_question, inherited=inherited, translations=translations)
        return await budget.run(generate)

    monkeypatch.setattr(native, 'field_translations', generate_translations)
    monkeypatch.setattr(native, 'requested_concepts', concepts)
    return await native.validate_native_sql(None, sqlglot.parse_one(sql, read='postgres'), BINDINGS,
        CATALOG, question, budget=budget or GenerationBudget(), cache={} if cache is None else cache, previous=previous)


@pytest.mark.parametrize('sql', [
    'SELECT temperature AS "评分" FROM observations',
    'SELECT AVG(temperature) AS "平均评分" FROM observations',
])
async def test_native_alias_cannot_relabel_a_real_temperature_field(monkeypatch, sql):
    with pytest.raises(AppError, match='业务概念依据'):
        await check(monkeypatch, sql, '展示温度', [requirement(op='avg' if 'AVG' in sql else None)])


async def test_requested_score_cannot_pass_with_an_honestly_named_temperature_column(monkeypatch):
    with pytest.raises(AppError, match='完整业务含义'):
        await check(monkeypatch, 'SELECT temperature FROM observations', '展示评分', [requirement('评分')])


@pytest.mark.parametrize('sql,question,requirements', [
    ('SELECT temperature AS "温度" FROM observations', '展示温度', [requirement()]),
    ('SELECT AVG(temperature) AS "平均温度" FROM observations', '展示平均温度', [requirement('平均温度', op='avg')]),
    ('SELECT COUNT(*) AS "数量" FROM observations', '展示数量', [requirement('数量', None, 'count')]),
    ('SELECT COUNT(*) AS "数量" FROM observations', '统计记录数量，只展示数量，不限制时间', [requirement('记录数量', None, 'count')]),
    ('SELECT COUNT(DISTINCT temperature) AS "温度去重数" FROM observations', '展示温度去重数', [requirement('温度去重数', op='countDistinct')]),
    ("SELECT CAST(DATE_TRUNC('day', observed_at AT TIME ZONE 'UTC') AS DATE) AS 日期, AVG(temperature) AS 平均温度 FROM observations GROUP BY CAST(DATE_TRUNC('day', observed_at AT TIME ZONE 'UTC') AS DATE) ORDER BY 日期",
     '只展示日期、平均温度', [requirement('日期', 'observed_at'), requirement('平均温度', op='avg')]),
])
async def test_native_fields_counts_and_date_buckets_keep_their_proven_concepts(monkeypatch, sql, question, requirements):
    assert await check(monkeypatch, sql, question, requirements)
    assert '日期' not in CATALOG['objects']['Observation']['fields']['observed_at'].get('semanticAliases', [])


async def test_syntax_repair_reuses_request_proof_and_generation_budget(monkeypatch):
    cache, budget = {}, GenerationBudget()
    budget.used = 1  # Original planner generation already consumed the first slot.
    sql = 'SELECT temperature AS "温度" FROM observations'
    assert await check(monkeypatch, sql, '展示温度', [requirement()], cache=cache, budget=budget)
    assert budget.used == 3
    assert await check(monkeypatch, sql + ' ORDER BY temperature', '展示温度', [requirement()], cache=cache, budget=budget)
    assert budget.used == 3


async def test_postgresql_only_catalog_skips_semantic_model_calls(monkeypatch):
    translations, concepts = AsyncMock(), AsyncMock()
    monkeypatch.setattr(native, 'field_translations', translations)
    monkeypatch.setattr(native, 'requested_concepts', concepts)
    bindings = {'local_rows': SimpleNamespace(storage_kind='local')}
    assert not await native.validate_native_sql(None, sqlglot.parse_one('SELECT score FROM local_rows'),
        bindings, {'objects': {'Local': {'kind': 'local'}}}, '展示评分', budget=GenerationBudget(), cache={})
    translations.assert_not_awaited()
    concepts.assert_not_awaited()


async def test_three_omitted_filter_followups_recheck_each_question_with_complete_inherited_proof(monkeypatch):
    sql = 'SELECT temperature AS "温度" FROM observations'
    proof = await check(monkeypatch, sql, '只展示温度', [requirement()])
    question = '只展示温度'
    async def concepts_for_question(llm, catalog, current_question, previous_question, *, budget, translations, inherited):
        assert inherited == [requirement()]
        async def generate():
            return validate_requirements({'requirements': inherited, 'missing': []}, catalog,
                current_question, previous_question, inherited=inherited, translations=translations)
        return await budget.run(generate)
    translations, concepts = AsyncMock(), AsyncMock(side_effect=concepts_for_question)
    monkeypatch.setattr(native, 'field_translations', translations)
    monkeypatch.setattr(native, 'requested_concepts', concepts)
    for current_question, where in [('只看大于10的', ' > 10'), ('改为大于20', ' > 20'), ('改为大于30', ' > 30')]:
        current_sql = sql + ' WHERE temperature' + where
        budget = GenerationBudget()
        budget.used = 1
        proof = await native.validate_native_sql(None, sqlglot.parse_one(current_sql), BINDINGS, CATALOG,
            current_question, budget=budget, cache={}, previous={
                'question': question, 'sql': sql, 'nativeSqlSemantics': proof})
        assert proof['requirements'] == [requirement()] and proof['exclusive']
        assert budget.used == 2
        sql, question = current_sql.split(' WHERE ')[0], current_question
    translations.assert_not_awaited()
    assert concepts.await_count == 3


async def test_changed_aggregate_uses_independent_oracle_with_inherited_requirements(monkeypatch):
    sql = 'SELECT temperature AS "温度" FROM observations'
    proof = await check(monkeypatch, sql, '展示温度', [requirement()])
    oracle = AsyncMock(return_value=[requirement('平均温度', op='avg')])
    translations = AsyncMock()
    monkeypatch.setattr(native, 'requested_concepts', oracle)
    monkeypatch.setattr(native, 'field_translations', translations)
    result = await native.validate_native_sql(None, sqlglot.parse_one('SELECT AVG(temperature) AS "平均温度" FROM observations'),
        BINDINGS, CATALOG, '改为平均温度', budget=GenerationBudget(), cache={},
        previous={'question': '展示温度', 'sql': sql, 'nativeSqlSemantics': proof})
    assert result['requirements'][0]['op'] == 'avg'
    assert oracle.await_args.kwargs['inherited'] == [requirement()]
    translations.assert_not_awaited()


async def test_changed_catalog_cannot_reuse_an_old_native_semantic_proof(monkeypatch):
    sql = 'SELECT temperature AS "温度" FROM observations'
    proof = await check(monkeypatch, sql, '展示温度', [requirement()])
    catalog = {**CATALOG, 'fingerprint': 'changed'}
    with pytest.raises(AppError, match='目录已变化'):
        await native.validate_native_sql(None, sqlglot.parse_one(sql), BINDINGS, catalog,
            '只看大于20', budget=GenerationBudget(), cache={},
            previous={'question': '展示温度', 'sql': sql, 'nativeSqlSemantics': proof})


async def test_output_change_rechecks_concepts_even_if_planner_keeps_sql_and_false_shape_flag(monkeypatch):
    sql = 'SELECT temperature AS "温度" FROM observations'
    proof = await check(monkeypatch, sql, '展示温度', [requirement()])
    oracle = AsyncMock(side_effect=AppError('当前对象没有评分定义', code='FEDERATED_SEMANTIC_UNSUPPORTED', status_code=422))
    monkeypatch.setattr(native, 'requested_concepts', oracle)
    with pytest.raises(AppError, match='没有评分定义'):
        await native.validate_native_sql(None, sqlglot.parse_one(sql), BINDINGS, CATALOG,
            '改为展示评分', budget=GenerationBudget(), cache={},
            previous={'question': '展示温度', 'sql': sql, 'nativeSqlSemantics': proof,
                      'delta': {'shapeChanged': False}})
    oracle.assert_awaited_once()


def mixed_catalog():
    catalog = deepcopy(CATALOG)
    catalog['objects']['Local'] = {'id': 'Local', 'name': '关系记录', 'table': 'local_rows', 'kind': 'local',
        'source': {'sourceType': 'PostgreSQL'}, 'fields': {
            'score': {'api': 'score', 'name': '评分', 'type': 'decimal', 'semanticEvidence': ['评分']}}}
    bindings = {**BINDINGS, 'local_rows': SimpleNamespace(storage_kind='local')}
    return catalog, bindings


@pytest.mark.parametrize('sql', [
    'SELECT score FROM local_rows',
    'WITH observations AS (SELECT score FROM local_rows) SELECT score FROM observations',
])
async def test_mixed_catalog_relational_sql_cannot_substitute_for_proven_es_source(monkeypatch, sql):
    catalog, bindings = mixed_catalog()
    async def concepts(llm, current, question, previous_question, **kwargs):
        assert set(current['objects']) == {'Observation', 'Local'}
        return [requirement()]
    monkeypatch.setattr(native, 'field_translations', AsyncMock(return_value=[]))
    monkeypatch.setattr(native, 'requested_concepts', AsyncMock(side_effect=concepts))
    with pytest.raises(AppError, match='实际查询来源未覆盖'):
        await native.validate_native_sql(None, sqlglot.parse_one(sql), bindings, catalog,
            '只查原生ES温度', budget=GenerationBudget(), cache={})


async def test_mixed_catalog_pg_complex_sql_and_followup_use_source_audit_without_es_plan(monkeypatch):
    catalog, bindings = mixed_catalog()
    required = {'text': '平均评分', 'object': 'Local', 'field': 'score', 'op': 'avg',
                'alias': '评分', 'evidence': '评分'}
    async def concepts(llm, current, question, previous_question, *, budget, inherited=None, translations):
        assert set(current['objects']) == {'Observation', 'Local'}
        async def generate():
            return validate_requirements({'requirements': [required], 'missing': []}, current,
                question, previous_question, inherited=inherited, translations=translations)
        return await budget.run(generate)
    oracle = AsyncMock(side_effect=concepts)
    translations = AsyncMock(return_value=[])
    monkeypatch.setattr(native, 'requested_concepts', oracle)
    monkeypatch.setattr(native, 'field_translations', translations)
    monkeypatch.setattr(native, 'Plan', lambda *args: pytest.fail('Relational SQL cannot use the ES executor plan'))
    sql = 'SELECT COALESCE(AVG(score), 0) AS average_score FROM local_rows'
    budget = GenerationBudget()
    budget.used = 1
    proof = await native.validate_native_sql(None, sqlglot.parse_one(sql), bindings, catalog,
        '展示平均评分', budget=budget, cache={})
    assert budget.used == 2
    next_budget = GenerationBudget()
    next_budget.used = 1
    continued = await native.validate_native_sql(None, sqlglot.parse_one(sql + ' WHERE score > 10'),
        bindings, catalog, '只看大于10的', budget=next_budget, cache={},
        previous={'question': '展示平均评分', 'sql': sql, 'nativeSqlSemantics': proof})
    assert next_budget.used == 2 and continued['requirements'] == [required]
    assert oracle.await_args.kwargs['inherited'] == [required]
    assert translations.await_count == 1


async def test_full_catalog_native_date_bucket_keeps_temporal_aliases_local(monkeypatch):
    catalog, bindings = mixed_catalog()
    required = [requirement('日期', 'observed_at'), requirement('平均温度', op='avg')]
    async def concepts(llm, current, question, previous_question, *, translations, **kwargs):
        assert set(current['objects']) == {'Observation', 'Local'}
        return validate_requirements({'requirements': required, 'missing': []}, current, question,
                                     translations=translations)
    monkeypatch.setattr(native, 'requested_concepts', AsyncMock(side_effect=concepts))
    monkeypatch.setattr(native, 'field_translations', AsyncMock(return_value=[{
        'object': 'Observation', 'field': 'temperature', 'source': 'temperature', 'alias': '温度'}]))
    sql = "SELECT CAST(DATE_TRUNC('day', observed_at AT TIME ZONE 'UTC') AS DATE) AS 日期, AVG(temperature) AS 平均温度 FROM observations GROUP BY CAST(DATE_TRUNC('day', observed_at AT TIME ZONE 'UTC') AS DATE)"
    assert await native.validate_native_sql(None, sqlglot.parse_one(sql, read='postgres'), bindings, catalog,
        '只展示日期、平均温度', budget=GenerationBudget(), cache={})
    assert '日期' not in catalog['objects']['Observation']['fields']['observed_at'].get('semanticAliases', [])


async def test_es_missing_score_is_independently_reviewed_even_when_sql_only_uses_pg(monkeypatch):
    catalog, bindings = mixed_catalog()
    async def concepts(llm, current, question, previous_question, *, budget, **kwargs):
        assert question == '只查原生ES评分' and set(current['objects']) == {'Observation', 'Local'}
        async def generate():
            raise AppError('ES缺少评分定义', code='FEDERATED_SEMANTIC_UNSUPPORTED', status_code=422)
        return await budget.run(generate)
    oracle = AsyncMock(side_effect=concepts)
    monkeypatch.setattr(native, 'requested_concepts', oracle)
    monkeypatch.setattr(native, 'field_translations', AsyncMock(return_value=[]))
    budget = GenerationBudget()
    budget.used = 1
    with pytest.raises(AppError, match='ES缺少评分定义'):
        await native.validate_native_sql(None, sqlglot.parse_one('SELECT score FROM local_rows'),
            bindings, catalog, '只查原生ES评分', budget=budget, cache={})
    assert budget.used == 2
    oracle.assert_awaited_once()


def test_ambiguous_source_aliases_return_a_clear_semantic_error():
    _, bindings = mixed_catalog()
    tree = sqlglot.parse_one('SELECT a.score FROM local_rows a JOIN local_rows a ON true')
    with pytest.raises(AppError, match='无法唯一核实'):
        native.sql_sources(tree, bindings)

"""Regression definitions only. No source I/O, model requests, or service startup."""

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.errors import AppError
from app.modules.qa import federated_agent as agent
from app.modules.qa import federated_semantics as semantics


QUESTION = '以可靠性验收设备为主，沿已配置关系查询每台设备的最新ES状态和评分，保留没有ES记录的设备，不限制时间，只展示设备编号、设备名称、ES状态与ES评分'
CATALOG = {'semanticVersion': 1, 'fingerprint': 'semantic-current', 'relations': {}, 'objects': {
    'Device': {'id': 'Device', 'name': '可靠性验收设备', 'kind': 'mirror', 'source': {'sourceType': 'MySQL'},
        'fields': {'id': {'api': 'id', 'name': 'id', 'pk': True},
                   'name': {'api': 'name', 'name': 'name', 'title': True},
                   'score': {'api': 'score', 'name': '评分', 'semanticAliases': ['分数']}}},
    'Observation': {'id': 'Observation', 'name': '镜像设备 ES 状态', 'kind': 'elasticsearch',
        'source': {'sourceType': 'Elasticsearch'}, 'fields': {
            'temperature': {'api': 'temperature', 'name': '温度', 'semanticAliases': ['气温', '共享读数'],
                            'semanticEvidence': ['实测温度，摄氏度', '共享读数']},
            'state': {'api': 'state', 'name': '状态'}}},
}}
COMMANDS = [{'id': 'base', 'object': 'Device'}, {'id': 'obs', 'object': 'Observation'}]


def output(label='ES温度', field='temperature', op=None):
    key = 'fields' if op is None else 'aggregates'
    item = {'step': 'obs', 'field': field, 'label': label}
    if op is not None:
        item['op'] = op
    return {key: [item]}


def requirement(text='ES温度', *, alias='温度', obj='Observation', field='temperature', op=None, evidence='温度'):
    return {'text': text, 'object': obj, 'field': field, 'op': op, 'alias': alias, 'evidence': evidence}


@pytest.mark.parametrize('label', ['ES评分', 'ES评分（temperature共享读数）', 'ES收益（temperature）', '温度%'])
def test_foreign_concept_cannot_be_smuggled_into_label(label):
    with pytest.raises(AppError, match='业务概念依据'):
        semantics.validate_output(output(label), COMMANDS, CATALOG)


@pytest.mark.parametrize('label,op', [('ES温度', None), ('ES气温', None), ('ES共享读数', None),
                                    ('ES温度均值', 'avg'), ('Elasticsearch温度总和', 'sum')])
def test_known_synonyms_source_qualifiers_and_aggregates_remain_supported(label, op):
    semantics.validate_output(output(label, op=op), COMMANDS, CATALOG)


def test_identity_labels_remain_supported():
    finish = {'fields': [{'step': 'base', 'field': 'id', 'label': '设备编号'},
                         {'step': 'base', 'field': 'name', 'label': '设备名称'}]}
    semantics.validate_output(finish, COMMANDS, CATALOG)


@pytest.mark.parametrize('alias,evidence', [('评分', '温度'), ('temperature', 'temperature'), ('共享读数', '共享读数')])
def test_even_independent_model_cannot_invent_score_mapping(alias, evidence):
    value = {'requirements': [requirement('ES评分', alias=alias, evidence=evidence)], 'missing': []}
    with pytest.raises(AppError):
        semantics.validate_requirements(value, CATALOG, QUESTION)


def test_requested_source_cannot_be_replaced_by_another_objects_real_score():
    value = {'requirements': [requirement('ES评分', alias='评分', obj='Device', field='score', evidence='评分')], 'missing': []}
    with pytest.raises(AppError, match='来源'):
        semantics.validate_requirements(value, CATALOG, QUESTION)


def test_valid_title_cannot_silently_drop_an_unmet_requirement():
    requirements = [requirement('设备评分', obj='Device', field='score', alias='评分', evidence='评分')]
    with pytest.raises(AppError, match='未覆盖'):
        semantics.validate_output(output(), COMMANDS, CATALOG, requirements)


def test_explicit_output_list_blocks_model_omission_of_missing_concept():
    value = {'requirements': [
        requirement('设备编号', alias='编号', obj='Device', field='id', evidence='id'),
        requirement('设备名称', alias='名称', obj='Device', field='name', evidence='name'),
        requirement('ES状态', alias='状态', field='state', evidence='状态'),
    ], 'missing': []}
    with pytest.raises(AppError, match='ES评分'):
        semantics.validate_requirements(value, CATALOG, QUESTION)


def test_all_explicit_positive_output_concepts_are_covered():
    value = {'requirements': [
        requirement('设备编号', alias='编号', obj='Device', field='id', evidence='id'),
        requirement('设备名称', alias='名称', obj='Device', field='name', evidence='name'),
        requirement('ES状态', alias='状态', field='state', evidence='状态'),
        requirement('ES温度'),
    ], 'missing': []}
    question = '只展示设备编号、设备名称、ES状态与ES温度'
    assert len(semantics.validate_requirements(value, CATALOG, question)) == 4


def test_translation_requires_definition_bound_evidence_independent_of_user_text():
    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['fields']['temperature']['name'] = 'temperature'
    value = {'requirements': [requirement('temperature温度', evidence='temperature')], 'missing': []}
    with pytest.raises(AppError):
        semantics.validate_requirements(value, catalog, '展示temperature温度')
    translations = [{'object': 'Observation', 'field': 'temperature', 'source': 'temperature', 'alias': '温度'}]
    requirements = semantics.validate_requirements(value, catalog, '展示temperature温度', translations=translations)
    semantics.validate_output(output('ES温度'), COMMANDS, catalog, requirements)
    value['requirements'][0]['evidence'] = 'not-a-definition'
    with pytest.raises(AppError):
        semantics.validate_requirements(value, catalog, '展示temperature温度', translations=translations)


@pytest.mark.parametrize('text,alias,field,evidence', [
    ('设备编号', 'id', 'id', 'id'), ('设备名称', 'name', 'name', 'name'),
])
def test_original_chinese_identity_and_registered_api_alias_share_one_concept(text, alias, field, evidence):
    value = {'requirements': [requirement(text, alias=alias, obj='Device', field=field, evidence=evidence)], 'missing': []}
    assert semantics.validate_requirements(value, CATALOG, '只展示' + text)[0]['alias'] == alias


def test_original_chinese_temperature_and_registered_english_api_need_no_literal_alias_overlap():
    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['fields']['temperature']['name'] = 'temperature'
    translations = [{'object': 'Observation', 'field': 'temperature', 'source': 'temperature', 'alias': '温度'}]
    value = {'requirements': [requirement('温度', alias='temperature', evidence='temperature')], 'missing': []}
    requirements = semantics.validate_requirements(value, catalog, '只展示温度', translations=translations)
    assert requirements[0]['alias'] == 'temperature'
    semantics.validate_output(output('ES温度'), COMMANDS, catalog, requirements, translations=translations)
    value['requirements'].append(requirement('设备名称', alias='name', obj='Device', field='name', evidence='name'))
    assert len(semantics.validate_requirements(value, catalog, '只展示设备名称、温度', translations=translations)) == 2


def test_noncontiguous_source_and_field_quote_has_specific_safe_diagnostic():
    value = {'requirements': [requirement('ES温度')], 'missing': []}
    with pytest.raises(AppError, match='第1项.*连续原文'):
        semantics.validate_requirements(value, CATALOG, '展示ES状态与温度')


def test_user_bilingual_adjacency_cannot_redefine_voltage_as_temperature():
    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['fields']['voltage'] = {'api': 'voltage', 'name': 'voltage'}
    value = {'requirements': [requirement('voltage温度', field='voltage', evidence='voltage')], 'missing': []}
    translations = [{'object': 'Observation', 'field': 'voltage', 'source': 'voltage', 'alias': '电压'}]
    with pytest.raises(AppError, match='业务含义'):
        semantics.validate_requirements(value, catalog, '展示voltage温度', translations=translations)


@pytest.mark.parametrize('translated', ['设备ID', '设备标识', '设备标识符', '设备编号'])
@pytest.mark.parametrize('label', ['设备ID', '设备标识', '设备标识符', '设备编号'])
def test_identity_suffix_synonyms_keep_the_complete_proven_field_prefix(translated, label):
    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['fields']['device_id'] = {'api': 'device_id', 'name': 'device_id', 'pk': False}
    translations = [{'object': 'Observation', 'field': 'device_id', 'source': 'device_id', 'alias': translated}]
    value = {'requirements': [requirement('设备编号', alias=label, field='device_id', evidence='device_id')], 'missing': []}
    requirements = semantics.validate_requirements(value, catalog, '只展示设备编号', translations=translations)
    semantics.validate_output(output(label, field='device_id'), COMMANDS, catalog, requirements, translations=translations)


@pytest.mark.parametrize('label', ['客户编号', '评分标识', '设备评分编号', '编号'])
def test_identity_suffix_synonyms_cannot_drop_or_replace_the_proven_business_prefix(label):
    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['fields']['device_id'] = {'api': 'device_id', 'name': 'device_id', 'pk': False}
    translations = [{'object': 'Observation', 'field': 'device_id', 'source': 'device_id', 'alias': '设备ID'}]
    value = {'requirements': [requirement(label, alias=label, field='device_id', evidence='device_id')], 'missing': []}
    with pytest.raises(AppError, match='完整业务含义'):
        semantics.validate_requirements(value, catalog, '只展示' + label, translations=translations)
    with pytest.raises(AppError, match='业务概念依据'):
        semantics.validate_output(output(label, field='device_id'), COMMANDS, catalog, translations=translations)


def test_identity_suffix_equivalence_requires_an_actual_identity_token():
    assert semantics._display_matches('设备编号', ['设备ID'], CATALOG['objects']['Observation'], None)
    assert not semantics._display_matches('val编号', ['valid'], CATALOG['objects']['Observation'], None)
    assert not semantics._display_matches('评分', ['温度'], CATALOG['objects']['Observation'], None)


def test_latest_record_qualifier_preserves_field_meaning():
    obj = {'id': 'Observation', 'name': '设备观测'}
    assert semantics._display_matches('最新一条设备观测的温度', ['温度'], obj, None)
    assert semantics._display_matches('最新记录的设备观测温度', ['温度'], obj, None)
    assert not semantics._display_matches('最新一条设备观测的评分', ['温度'], obj, None)
    assert not semantics._display_matches('最新一条设备观测评分（温度）', ['温度'], obj, None)


def test_possessive_qualifier_preserves_field_meaning():
    obj = {'id': 'MaintenanceDevice', 'name': '维护设备'}
    assert semantics._display_matches('维护设备的 id', ['id'], obj, None)
    assert semantics._display_matches('维护设备的名称', ['名称'], obj, None)
    assert not semantics._display_matches('维护设备的温度', ['评分'], obj, None)
    assert not semantics._display_matches('其他对象的 id', ['id'], obj, None)
    assert not semantics._display_matches('维护设备的评分（温度）', ['温度'], obj, None)


def test_acceptance_count_phrases_match_the_authorized_object_not_another_measure():
    obj = {'id': 'device', 'name': 'ES验收设备', 'countStar': True, 'kind': 'elasticsearch', 'fields': {}}
    names = semantics._concept_names(obj, None, 'count')
    assert semantics._display_matches('ES验收设备一共有多少台', names, obj, 'count')
    assert semantics._display_matches('一共有多少条记录', names, obj, 'count')
    assert semantics._display_matches('各区ES验收设备数量', names, obj, 'count')
    assert not semantics._display_matches('ES验收设备一共有多少台', semantics._concept_names(obj, 'score', 'sum'), obj, 'sum')


@pytest.mark.parametrize('text', ['记录数量', '记录数', '记录条数', '行数', '记录行数', 'record count', 'row count'])
def test_authorized_object_count_accepts_generic_record_counts_and_preserves_alias_checks(text):
    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['countStar'] = True
    value = {'requirements': [requirement(text, alias='数量', field=None, op='count', evidence='镜像设备 ES 状态')], 'missing': []}
    requirements = semantics.validate_requirements(value, catalog, '统计' + text, translations=[])
    semantics.validate_output(output('数量', field=None, op='count'), COMMANDS, catalog, requirements)
    with pytest.raises(AppError, match='业务概念依据'):
        semantics.validate_output(output('评分', field=None, op='count'), COMMANDS, catalog, requirements)


@pytest.mark.parametrize('field,op', [('temperature', 'count'), ('temperature', 'avg'), (None, 'avg')])
def test_record_count_names_do_not_relabel_field_counts_or_other_aggregates(field, op):
    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['countStar'] = True
    with pytest.raises(AppError):
        semantics.validate_output(output('记录数量', field=field, op=op), COMMANDS, catalog)


def test_generic_record_count_requires_authorized_object_count():
    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['countStar'] = False
    with pytest.raises(AppError, match='完整业务含义'):
        semantics.validate_requirements({'requirements': [requirement('记录数量', alias='数量', field=None,
            op='count', evidence='镜像设备 ES 状态')], 'missing': []}, catalog, '统计记录数量')


@pytest.mark.parametrize('suffix', ['，按温度降序', '，筛选温度大于10', ', order by temperature desc'])
def test_explicit_columns_exclude_sort_and_filter_tail(suffix):
    value = {'requirements': [requirement('设备名称', alias='名称', obj='Device', field='name', evidence='name'),
                              requirement('温度')], 'missing': []}
    assert len(semantics.validate_requirements(value, CATALOG, '只展示设备名称、温度' + suffix)) == 2


@pytest.mark.parametrize('tail', ['，不限制时间，不关联其他对象', '，不限时间', '，时间不限',
                                 '，不限定任何范围', '，无需关联其他来源', '，并且不要连接其他对象'])
def test_explicit_columns_end_before_time_and_source_constraints(tail):
    question = '只展示设备名称和温度' + tail
    assert semantics.explicit_output_terms(question) == ['设备名称', '温度']
    value = {'requirements': [requirement('设备名称', alias='name', obj='Device', field='name', evidence='name'),
                              requirement('温度')], 'missing': []}
    assert len(semantics.validate_requirements(value, CATALOG, question)) == 2


def test_explicit_constraint_boundary_keeps_all_real_outputs_including_missing_score():
    question = '只展示设备名称、温度和ES评分，不限制时间，不关联其他对象'
    assert semantics.explicit_output_terms(question) == ['设备名称', '温度', 'ES评分']
    value = {'requirements': [requirement('设备名称', alias='name', obj='Device', field='name', evidence='name'),
                              requirement('温度')], 'missing': []}
    with pytest.raises(AppError, match='ES评分'):
        semantics.validate_requirements(value, CATALOG, question)
    with pytest.raises(AppError, match='业务概念依据'):
        semantics.validate_output(output('ES评分', field='temperature'), COMMANDS, CATALOG)


def test_plain_time_and_source_names_remain_actual_explicit_columns():
    assert semantics.explicit_output_terms('只展示编号、温度、时间和来源') == ['编号', '温度', '时间', '来源']


def test_final_exclusive_list_overrides_earlier_state_and_safely_narrows_projection():
    value = {'requirements': [requirement('设备名称', alias='name', obj='Device', field='name', evidence='name'),
                              requirement('ES状态', alias='state', field='state', evidence='state'),
                              requirement('温度')], 'missing': []}
    question = '查询每台设备最新ES状态和温度，只展示设备名称、温度，按温度降序'
    requirements = semantics.validate_requirements(value, CATALOG, question)
    assert [item['field'] for item in requirements] == ['name', 'temperature']
    finish = {'baseStep': 'base', 'attachments': [{'step': 'obs', 'relationId': 'published', 'kind': 'left'}],
              'fields': [{'step': 'base', 'field': 'name', 'label': '设备名称'},
                         {'step': 'obs', 'field': 'state', 'label': 'ES状态'},
                         {'step': 'obs', 'field': 'temperature', 'label': '温度'}],
              'filters': [], 'order': [{'label': '温度', 'direction': 'desc'}], 'limit': None}
    normalized = semantics.normalize_projection(finish, COMMANDS, CATALOG, requirements, exclusive=True)
    assert [item['field'] for item in normalized['fields']] == ['name', 'temperature']
    assert len(finish['fields']) == 3
    assert all(normalized[key] == finish[key] for key in ('attachments', 'filters', 'order', 'limit'))
    semantics.validate_output(normalized, COMMANDS, CATALOG, requirements, exclusive=True)


def test_exclusive_projection_does_not_invent_a_missing_column_or_drop_sort():
    requirements = [requirement('温度')]
    with pytest.raises(AppError, match='不能补造'):
        semantics.normalize_projection({'fields': []}, COMMANDS, CATALOG, requirements, exclusive=True)
    finish = {**output('温度'), 'fields': [*output('温度')['fields'], {'step': 'obs', 'field': 'state', 'label': '状态'}],
              'order': [{'label': '状态', 'direction': 'desc'}]}
    with pytest.raises(AppError, match='排序'):
        semantics.normalize_projection(finish, COMMANDS, CATALOG, requirements, exclusive=True)


def test_exclusive_projection_never_removes_grouping_or_changes_aggregation():
    requirements = [requirement('温度均值', op='avg')]
    finish = {'fields': [], 'groupBy': [{'step': 'obs', 'field': 'state', 'label': '状态'}],
              'aggregates': [{'step': 'obs', 'field': 'temperature', 'op': 'avg', 'label': '温度均值'}]}
    assert semantics.normalize_projection(finish, COMMANDS, CATALOG, requirements, exclusive=True) is finish
    with pytest.raises(AppError, match='不能通过删除分组或聚合'):
        semantics.validate_output(finish, COMMANDS, CATALOG, requirements, exclusive=True)


def test_third_turn_inherits_verified_original_concepts_not_recent_filter_words():
    original = [requirement('ES温度')]
    second = semantics.validate_requirements({'requirements': original, 'missing': []}, CATALOG, '只看设备1',
                                             inherited=original)
    third = semantics.validate_requirements({'requirements': second, 'missing': []}, CATALOG, '再只看ready状态',
                                            previous_question='只看设备1', inherited=second)
    assert third == original
    with pytest.raises(AppError, match='原文引用'):
        semantics.validate_requirements({'requirements': original, 'missing': []}, CATALOG, '开始新问题，设备名称')


async def test_metadata_only_translation_shares_generation_budget_and_has_no_user_text():
    from app.modules.qa.generation_budget import GenerationBudget
    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['fields']['temperature']['name'] = 'temperature'
    budget = GenerationBudget()
    budget.used = 2
    model = SimpleNamespace(generate_json=AsyncMock(return_value=json.dumps({'translations': [
        {'object': 'Observation', 'field': 'temperature', 'source': 'temperature', 'alias': '温度'}]})))
    translations = await semantics.field_translations(model, catalog, budget)
    assert budget.used == 3 and len(translations) == 1
    assert 'voltage温度' not in str(model.generate_json.call_args)
    with pytest.raises(AppError) as error:
        await semantics.requested_concepts(model, catalog, '展示温度', budget=budget, translations=translations)
    assert error.value.code == 'QA_GENERATION_LIMIT'
    assert model.generate_json.await_count == 1


async def test_concept_prompt_keeps_all_semantics_without_execution_metadata():
    from app.modules.qa.generation_budget import GenerationBudget

    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['source']['cdc'] = {'runtime': 'RUNTIME_SENTINEL' * 400}
    catalog['objects']['Observation']['fields']['temperature'].update(
        operations=['read', 'filter', 'sum'], description='实测温度，摄氏度')
    relation = {'schema': 1, 'root': {'alias': 'device', 'objectType': 'Device'}, 'joins': [],
                'measures': [{'id': 'records', 'aggregation': 'count', 'expression': None,
                              'grain': ['device'], 'allocation': 'exclusive'}],
                'dimensions': [{'id': 'device', 'label': '设备编号', 'field': 'device.id'}]}
    catalog['semanticMetrics'] = [{'id': 'records', 'name': '设备计数', 'synonyms': ['设备数'],
        'unit': '台', 'desc': '按设备身份计数', 'formula': 'records',
        'execDef': {'timeField': 'device.created_at', 'defaultFilter': 'device.enabled = true',
                    'defaultRange': {'kind': 'rolling_days', 'days': 7}, 'relationPlan': relation,
                    'ast': {'parsed': 'AST_SENTINEL' * 600}}}]
    original = deepcopy(catalog)
    old_prompt = json.dumps({'objects': {code: {key: obj[key] for key in ('id', 'name', 'fields', 'source')}
                                        for code, obj in catalog['objects'].items()},
                             'metrics': catalog['semanticMetrics']}, ensure_ascii=False)
    model = SimpleNamespace(generate_json=AsyncMock(return_value=json.dumps({
        'requirements': [requirement()], 'missing': []})))
    budget = GenerationBudget()
    result = await semantics.requested_concepts(model, catalog, '只展示ES温度', budget=budget)
    assert result == [requirement()]
    prompt = model.generate_json.await_args.args[0][1]['content']
    payload = json.loads(prompt)
    assert 'SENTINEL' in old_prompt and 'SENTINEL' not in prompt
    assert len(prompt) < len(old_prompt) / 4
    assert set(payload['objects']) == set(catalog['objects'])
    for code, obj in catalog['objects'].items():
        projected = payload['objects'][code]
        assert projected['id'] == obj['id'] and projected['name'] == obj['name']
        assert set(projected['fields']) == set(obj['fields'])
        for field, prop in obj['fields'].items():
            assert projected['fields'][field] == {key: value for key, value in prop.items()
                if key in ('api', 'name', 'type', 'pk', 'title', 'semanticAliases', 'semanticEvidence')}
        assert projected['source'] == {'sourceType': obj['source']['sourceType']}
    metric = payload['metrics'][0]
    assert metric['name'] == '设备计数' and metric['synonyms'] == ['设备数'] and metric['unit'] == '台'
    assert metric['desc'] == '按设备身份计数' and metric['formula'] == 'records'
    assert metric['execDef'] == {key: value for key, value in catalog['semanticMetrics'][0]['execDef'].items()
                               if key != 'ast'}
    assert catalog == original and budget.used == 1


@pytest.mark.parametrize('execution', [
    None, 'invalid', [], {'relationPlan': 'invalid'},
    {'relationPlan': {'root': None, 'joins': [], 'measures': [], 'dimensions': []}},
    {'relationPlan': {'root': {}, 'joins': None, 'measures': [], 'dimensions': []}},
    {'relationPlan': {'root': {}, 'joins': ['invalid'], 'measures': [], 'dimensions': []}},
])
async def test_concept_prompt_handles_unset_or_malformed_metric_definitions(execution):
    from app.modules.qa.generation_budget import GenerationBudget

    catalog = deepcopy(CATALOG)
    catalog['semanticMetrics'] = [{'id': 'metric', 'name': '合成指标', 'execDef': execution}]
    model = SimpleNamespace(generate_json=AsyncMock(return_value=json.dumps({
        'requirements': [requirement()], 'missing': []})))
    budget = GenerationBudget()
    if execution is None:  # Unconfigured execution is valid, and supplies no invented defaults.
        assert await semantics.requested_concepts(model, catalog, '只展示ES温度', budget=budget)
        payload = json.loads(model.generate_json.await_args.args[0][1]['content'])
        assert payload['metrics'][0]['execDef'] == {}
    else:
        with pytest.raises(AppError) as error:
            await semantics.requested_concepts(model, catalog, '只展示ES温度', budget=budget)
        assert error.value.code == 'FEDERATED_SEMANTIC_UNSUPPORTED' and error.value.status_code == 422
        assert budget.used == 0
        model.generate_json.assert_not_awaited()


async def test_original_missing_concept_clarifies_before_any_source_read(monkeypatch):
    from app.modules.qa import federated_query
    executor = SimpleNamespace(query=AsyncMock(), summaries=lambda: [],
                               validate_catalog=AsyncMock(), close=Mock())
    monkeypatch.setattr(federated_query, 'Executor', lambda *args, **kwargs: executor)
    monkeypatch.setattr(semantics, 'requested_concepts', AsyncMock(side_effect=semantics.invalid('缺少ES评分定义')))
    plan = {'steps': [{'id': 'base', 'object': 'Device', 'sql': 'SELECT id FROM device', 'navigation': None, 'latest': None}],
            'finish': {'baseStep': 'base', 'fields': [{'step': 'base', 'field': 'id', 'label': '设备编号'}]},
            'context': {'mode': 'new', 'sourceTurnId': None}}
    result = await agent.run_plan(SimpleNamespace(info={}), None, None, None, CATALOG, plan, QUESTION)
    assert result['clarification']['question'] == '缺少ES评分定义'
    executor.query.assert_not_awaited()


async def test_bad_plan_label_clarifies_without_a_repair_or_read(monkeypatch):
    from app.modules.qa import federated_query
    executor = SimpleNamespace(query=AsyncMock(), summaries=lambda: [],
                               validate_catalog=AsyncMock(), close=Mock())
    monkeypatch.setattr(federated_query, 'Executor', lambda *args, **kwargs: executor)
    monkeypatch.setattr(semantics, 'requested_concepts', AsyncMock(return_value=[requirement()]))
    plan = {'steps': [{'id': 'obs', 'object': 'Observation', 'sql': 'SELECT temperature FROM observation', 'navigation': None, 'latest': None}],
            'finish': {'baseStep': 'obs', **output('ES评分（temperature共享读数）')},
            'context': {'mode': 'new', 'sourceTurnId': None}}
    model = SimpleNamespace(generate_json=AsyncMock())
    result = await agent.run_plan(SimpleNamespace(info={}), None, model, None, CATALOG, plan, '展示ES温度')
    assert result['clarification']['term'] == '业务概念'
    executor.query.assert_not_awaited()
    model.generate_json.assert_not_awaited()


@pytest.mark.parametrize('question', ['改为展示ES评分', '只看设备1', '再只看ready状态'])
async def test_continuation_always_checks_current_concepts_despite_false_shape_flag(monkeypatch, question):
    from app.modules.qa import federated_query
    from app.modules.qa.generation_budget import GenerationBudget

    catalog = deepcopy(CATALOG)
    catalog['objects']['Observation']['table'] = 'observation'
    old_plan = {'steps': [{'id': 'obs', 'object': 'Observation', 'sql': 'SELECT temperature FROM observation',
                           'navigation': None, 'latest': None}],
                'finish': {'baseStep': 'obs', **output()}, 'context': {'mode': 'new', 'sourceTurnId': None}}
    inherited = [requirement()]
    previous = {'sourceTurnId': 'T-original', 'catalogFingerprint': catalog['fingerprint'],
                'question': '展示ES温度', 'plan': old_plan,
                'semantics': {'version': 2, 'requirements': inherited, 'translations': [], 'exclusive': False}}
    plan = deepcopy(old_plan)
    plan['context'] = {'mode': 'continue', 'sourceTurnId': 'T-original',
        'delta': {'replace': [], 'remove': [], 'shapeChanged': False,
                  'latestChanged': [], 'orderChanged': False, 'limitChanged': False}}
    budget = GenerationBudget()
    budget.used = 1

    async def concepts(llm, current_catalog, current_question, previous_question, *, budget, inherited, translations):
        assert current_question == question and inherited == [requirement()]
        assert previous_question == '展示ES温度' and translations == []
        async def generate():
            raise semantics.invalid('当前问题必须先独立核验')
        return await budget.run(generate)

    oracle, translations = AsyncMock(side_effect=concepts), AsyncMock()
    executor = SimpleNamespace(query=AsyncMock(), summaries=lambda: [],
                               validate_catalog=AsyncMock(), close=Mock())
    monkeypatch.setattr(federated_query, 'Executor', lambda *args, **kwargs: executor)
    monkeypatch.setattr(semantics, 'requested_concepts', oracle)
    monkeypatch.setattr(semantics, 'field_translations', translations)
    result = await agent.run_plan(SimpleNamespace(info={}), None, None, None, catalog, plan, question,
                                  previous=previous, generation_budget=budget)
    assert result['clarification']['question'] == '当前问题必须先独立核验'
    assert budget.used == 2
    oracle.assert_awaited_once()
    translations.assert_not_awaited()
    executor.query.assert_not_awaited()

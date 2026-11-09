"""Pure continuation contracts; definitions do not access sources or start the application."""
from copy import deepcopy

import pytest
import sqlglot

from app.core.errors import AppError
from app.modules.qa.federated_continuation import merge_plan, validate_delta


def catalog():
    return {'fingerprint': 'stable', 'objects': {
        'Device': {'table': 'device', 'fields': {name: {} for name in ('id', 'region', 'score', 'active')}},
        'Observation': {'table': 'observation', 'fields': {name: {} for name in ('id', 'device_id', 'at', 'status', 'temperature', 'record_name')}},
    }}


def delta(**changes):
    return {'replace': [], 'remove': [], 'shapeChanged': False, 'latestChanged': [],
            'orderChanged': False, 'limitChanged': False, **changes}


def previous():
    return {'sourceTurnId': 'T1', 'catalogFingerprint': 'stable', 'plan': {
        'context': {'mode': 'new', 'sourceTurnId': None},
        'steps': [
            {'id': 'base', 'object': 'Device', 'navigation': None, 'latest': None,
             'sql': "SELECT id, region, score FROM device WHERE region = 'A区' AND score >= 10 AND score <= 80"},
            {'id': 'obs', 'object': 'Observation', 'navigation': {'fromStep': 'base', 'relationId': 'R'},
             'latest': {'key': 'device_id', 'time': 'at'},
             'sql': "SELECT id, device_id, at, status, temperature, record_name FROM observation WHERE at >= '2026-11-01' ORDER BY record_name DESC"},
        ],
        'finish': {'baseStep': 'base', 'attachments': [{'step': 'obs', 'relationId': 'R', 'kind': 'left'}],
                   'fields': [{'step': 'base', 'field': 'region', 'label': '地区'}, {'step': 'obs', 'field': 'temperature', 'label': '温度'}],
                   'filters': [{'step': 'obs', 'field': 'status', 'op': 'eq', 'value': '运行'}],
                   'groupBy': [], 'aggregates': [], 'order': [{'label': '温度', 'direction': 'desc'}], 'limit': 5},
    }}


def continuation(change=None):
    value = deepcopy(previous()['plan'])
    value['context'] = {'mode': 'continue', 'sourceTurnId': 'T1', 'delta': change or delta()}
    return value


def where(step):
    tree = sqlglot.parse_one(step['sql'], read='postgres')
    return tree.args['where'].sql(dialect='postgres') if tree.args.get('where') else ''


def test_region_replacement_keeps_other_bounds_time_latest_shape_and_post_filter():
    old = previous()
    requested = continuation(delta(replace=[{'step': 'base', 'field': 'region'}]))
    requested['steps'][0]['sql'] = "SELECT id, region, score FROM device WHERE region = 'B区'"
    requested['steps'][1]['sql'] = 'SELECT id, device_id, at, status, temperature, record_name FROM observation'
    requested['steps'][1]['latest'] = None
    requested['finish'].update(filters=[], order=[], limit=None)
    original_old, original_requested = deepcopy(old), deepcopy(requested)
    result = merge_plan(requested, old, catalog())
    assert 'B区' in where(result['steps'][0]) and 'A区' not in where(result['steps'][0])
    assert '>= 10' in where(result['steps'][0]) and '<= 80' in where(result['steps'][0])
    assert 'active' not in where(result['steps'][0])
    assert '2026-11-01' in where(result['steps'][1])
    assert result['steps'][1]['latest'] == old['plan']['steps'][1]['latest']
    assert result['finish'] == old['plan']['finish']
    assert [node.name for node in sqlglot.parse_one(result['steps'][0]['sql'], read='postgres').selects] == ['id', 'region', 'score']
    assert old == original_old and requested == original_requested
    assert merge_plan(result, old, catalog()) == result


def test_removal_cancels_all_bounds_and_post_filters_without_losing_region_or_time():
    requested = continuation(delta(remove=[{'step': 'base', 'field': 'score'}, {'step': 'obs', 'field': 'status'}]))
    result = merge_plan(requested, previous(), catalog())
    assert 'score' not in where(result['steps'][0]) and 'A区' in where(result['steps'][0])
    assert result['finish']['filters'] == [] and '2026-11-01' in where(result['steps'][1])


def test_declared_post_latest_replacement_stays_after_latest():
    requested = continuation(delta(replace=[{'step': 'obs', 'field': 'status'}]))
    requested['finish']['filters'][0]['value'] = '故障'
    result = merge_plan(requested, previous(), catalog())
    assert 'status' not in where(result['steps'][1])
    assert result['finish']['filters'][0]['value'] == '故障'


def test_declared_new_filter_is_used_with_exact_old_filter_repeated():
    requested = continuation(delta(replace=[{'step': 'base', 'field': 'active'}]))
    requested['steps'][0]['sql'] = "SELECT id, region, score FROM device WHERE active = FALSE AND region = 'A区'"
    result = merge_plan(requested, previous(), catalog())
    assert 'FALSE' in where(result['steps'][0]) and 'A区' in where(result['steps'][0]) and 'B区' not in where(result['steps'][0])


@pytest.mark.parametrize('location', ['before_latest', 'after_latest'])
def test_replacement_cannot_move_an_existing_filter_across_latest_or_join(location):
    if location == 'before_latest':
        requested = continuation(delta(replace=[{'step': 'obs', 'field': 'status'}]))
        requested['steps'][1]['sql'] = "SELECT id, device_id, at, status, temperature, record_name FROM observation WHERE status = '故障'"
        requested['finish']['filters'] = []
    else:
        requested = continuation(delta(replace=[{'step': 'obs', 'field': 'at'}]))
        requested['steps'][1]['sql'] = 'SELECT id, device_id, at, status, temperature, record_name FROM observation'
        requested['finish']['filters'].append({'step': 'obs', 'field': 'at', 'op': 'ge', 'value': '2026-11-02'})
    with pytest.raises(AppError):
        merge_plan(requested, previous(), catalog())


def test_cross_field_or_cannot_be_partially_modified():
    old = previous()
    old['plan']['steps'][0]['sql'] = "SELECT id, region, score FROM device WHERE region = 'A区' OR score > 60"
    requested = continuation(delta(replace=[{'step': 'base', 'field': 'region'}]))
    requested['steps'][0]['sql'] = "SELECT id, region, score FROM device WHERE region = 'B区'"
    with pytest.raises(AppError, match='跨字段'):
        merge_plan(requested, old, catalog())
    requested['context']['delta']['replace'].append({'step': 'base', 'field': 'score'})
    requested['steps'][0]['sql'] = "SELECT id, region, score FROM device WHERE region = 'B区' OR score > 70"
    assert 'OR' in where(merge_plan(requested, old, catalog())['steps'][0])


def test_replace_requires_actual_new_conditions_and_all_values_of_its_field():
    requested = continuation(delta(replace=[{'step': 'base', 'field': 'score'}]))
    requested['steps'][0]['sql'] = "SELECT id, region, score FROM device WHERE region = 'A区'"
    with pytest.raises(AppError):
        merge_plan(requested, previous(), catalog())
    requested['steps'][0]['sql'] = 'SELECT id, region, score FROM device WHERE score >= 30 AND score <= 80 AND score <> 50'
    predicate = where(merge_plan(requested, previous(), catalog())['steps'][0])
    assert '>= 30' in predicate and '<= 80' in predicate and '<> 50' in predicate and '>= 10' not in predicate


def test_projection_shape_latest_sort_and_limit_change_only_when_declared():
    requested = continuation(delta(shapeChanged=True, latestChanged=['obs'], orderChanged=True, limitChanged=True))
    requested['steps'][1].update(latest=None, sql='SELECT id, status FROM observation ORDER BY status ASC')
    requested['finish'].update(fields=[{'step': 'obs', 'field': 'status', 'label': '状态'}],
                               order=[{'label': '状态', 'direction': 'asc'}], limit=2)
    result = merge_plan(requested, previous(), catalog())
    assert result['steps'][1]['latest'] is None
    assert [node.name for node in sqlglot.parse_one(result['steps'][1]['sql'], read='postgres').selects] == ['id', 'status']
    assert result['finish']['fields'] == requested['finish']['fields']
    assert result['finish']['order'] == requested['finish']['order'] and result['finish']['limit'] == 2


def test_order_change_does_not_require_projection_shape_change():
    requested = continuation(delta(orderChanged=True))
    requested['steps'][1]['sql'] = 'SELECT id, device_id, at, status, temperature, record_name FROM observation ORDER BY record_name ASC'
    requested['finish']['order'] = [{'label': '温度', 'direction': 'asc'}]
    result = merge_plan(requested, previous(), catalog())
    tree = sqlglot.parse_one(result['steps'][1]['sql'], read='postgres')
    assert not tree.args['order'].expressions[0].args.get('desc')
    assert [node.name for node in tree.selects] == ['id', 'device_id', 'at', 'status', 'temperature', 'record_name']
    assert result['finish']['order'] == requested['finish']['order']


@pytest.mark.parametrize('change', ['step_id', 'object', 'navigation', 'base', 'kind', 'missing_finish'])
def test_continuation_cannot_silently_change_topology(change):
    requested = continuation()
    if change == 'step_id':
        requested['steps'][0]['id'] = 'new_base'
    elif change == 'object':
        requested['steps'][0]['object'] = 'Observation'
    elif change == 'navigation':
        requested['steps'][1]['navigation']['relationId'] = 'other'
    elif change == 'base':
        requested['finish']['baseStep'] = 'obs'
    elif change == 'kind':
        requested['finish']['attachments'][0]['kind'] = 'inner'
    else:
        requested['finish'] = None
    with pytest.raises(AppError):
        merge_plan(requested, previous(), catalog())


@pytest.mark.parametrize('value', [None, {}, delta(shapeChanged=1),
    delta(replace=[{'step': 'base', 'field': 'score'}], remove=[{'step': 'base', 'field': 'score'}]),
    delta(latestChanged=['obs', 'obs']), delta(replace=[{'step': 'base', 'field': 'score'}] * 2)])
def test_invalid_or_missing_delta_never_silently_becomes_no_change(value):
    with pytest.raises(AppError) as caught:
        validate_delta(value)
    assert caught.value.code == 'FEDERATED_QUERY_INVALID'


@pytest.mark.parametrize('condition', [{'step': [], 'field': 'status'}, {'step': 'obs', 'field': []}])
def test_malformed_post_filter_identity_is_a_validation_error(condition):
    requested = continuation()
    requested['finish']['filters'] = [condition]
    with pytest.raises(AppError) as caught:
        merge_plan(requested, previous(), catalog())
    assert caught.value.code == 'FEDERATED_QUERY_INVALID'


@pytest.mark.parametrize('change', ['read_field', 'read_order', 'output_field', 'output_order', 'group', 'aggregate'])
def test_undeclared_shape_changes_are_rejected_instead_of_silently_restored(change):
    requested = continuation()
    if change == 'read_field':
        requested['steps'][0]['sql'] = 'SELECT id, region, active FROM device'
    elif change == 'read_order':
        requested['steps'][0]['sql'] = 'SELECT region, id, score FROM device'
    elif change == 'output_field':
        requested['finish']['fields'][0]['field'] = 'score'
    elif change == 'output_order':
        requested['finish']['fields'].reverse()
    elif change == 'group':
        requested['finish']['groupBy'] = [{'step': 'base', 'field': 'region', 'label': '地区'}]
    else:
        requested['finish']['aggregates'] = [{'op': 'count', 'step': 'base', 'field': 'id', 'label': '数量'}]
    with pytest.raises(AppError) as caught:
        merge_plan(requested, previous(), catalog())
    assert caught.value.code == 'FEDERATED_QUERY_INVALID' and caught.value.details == {'repair': 'shapeChanged'}


def test_aggregate_operation_is_part_of_the_shape_even_when_field_is_the_same():
    old = previous()
    old['plan']['finish'].update(fields=[], aggregates=[{'op': 'sum', 'step': 'obs', 'field': 'temperature', 'label': '温度'}])
    requested = deepcopy(old['plan'])
    requested['context'] = continuation()['context']
    requested['finish']['aggregates'][0]['op'] = 'avg'
    with pytest.raises(AppError) as caught:
        merge_plan(requested, old, catalog())
    assert caught.value.details == {'repair': 'shapeChanged'}


def test_alias_format_and_display_label_changes_keep_calculation_and_remap_inherited_sort():
    requested = continuation()
    requested['steps'][0]['sql'] = 'SELECT D.id, D.region, D.score FROM device D'
    requested['finish']['fields'][0]['label'] = '区域'
    requested['finish']['fields'][1]['label'] = '当前温度'
    result = merge_plan(requested, previous(), catalog())
    assert result['finish']['fields'] == requested['finish']['fields']
    assert result['finish']['order'] == [{'label': '当前温度', 'direction': 'desc'}]
    assert 'A区' in where(result['steps'][0]) and '>= 10' in where(result['steps'][0])


def test_explicit_shape_change_keeps_requested_column_order():
    requested = continuation(delta(shapeChanged=True))
    requested['finish']['fields'].reverse()
    result = merge_plan(requested, previous(), catalog())
    assert result['finish']['fields'] == requested['finish']['fields']


@pytest.mark.parametrize('predicate,expected', [
    ('score > 20', [{'step': 'base', 'field': 'score'}]),
    ('active = TRUE', [{'step': 'base', 'field': 'active'}]),
    ("score > 20 AND region = 'B区'", [{'step': 'base', 'field': 'region'}, {'step': 'base', 'field': 'score'}]),
])
def test_undeclared_new_or_changed_where_is_not_silently_discarded(predicate, expected):
    old = previous()
    old['plan']['steps'][0]['sql'] = "SELECT id, region, score FROM device WHERE region = 'A区' AND score < 20"
    requested = continuation()
    requested['steps'][0]['sql'] = f'SELECT id, region, score FROM device WHERE {predicate}'
    with pytest.raises(AppError) as caught:
        merge_plan(requested, old, catalog())
    assert caught.value.code == 'FEDERATED_QUERY_INVALID'
    assert caught.value.details == {'repair': 'filterDelta', 'fields': expected}


@pytest.mark.parametrize('condition,expected', [
    ({'step': 'obs', 'field': 'status', 'op': 'eq', 'value': '故障'}, 'status'),
    ({'step': 'obs', 'field': 'temperature', 'op': 'lt', 'value': 15}, 'temperature'),
])
def test_undeclared_new_or_changed_finish_filter_is_not_silently_discarded(condition, expected):
    requested = continuation()
    requested['finish']['filters'] = [condition]
    with pytest.raises(AppError) as caught:
        merge_plan(requested, previous(), catalog())
    assert caught.value.details == {'repair': 'filterDelta', 'fields': [{'step': 'obs', 'field': expected}]}


def test_exact_old_predicates_allow_aliases_and_and_reordering_but_missing_ones_are_restored():
    requested = continuation()
    requested['steps'][0]['sql'] = "SELECT D.id, D.region, D.score FROM device D WHERE (D.score <= 80) AND D.region = 'A区'"
    requested['steps'][1]['sql'] = 'SELECT id, device_id, at, status, temperature, record_name FROM observation'
    requested['finish']['filters'].append(deepcopy(requested['finish']['filters'][0]))
    result = merge_plan(requested, previous(), catalog())
    assert '>= 10' in where(result['steps'][0]) and '<= 80' in where(result['steps'][0])
    assert '2026-11-01' in where(result['steps'][1]) and len(result['finish']['filters']) == 1


def test_explicit_remove_clears_stale_where_and_finish_without_demanding_replace():
    requested = continuation(delta(remove=[{'step': 'base', 'field': 'score'}, {'step': 'obs', 'field': 'status'}]))
    result = merge_plan(requested, previous(), catalog())
    assert 'score' not in where(result['steps'][0]) and result['finish']['filters'] == []


def test_new_constant_false_cannot_be_silently_ignored():
    requested = continuation()
    requested['steps'][0]['sql'] = 'SELECT id, region, score FROM device WHERE FALSE'
    with pytest.raises(AppError, match='无法对应真实字段'):
        merge_plan(requested, previous(), catalog())

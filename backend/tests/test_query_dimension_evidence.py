"""Bound dictionary evidence from metadata mocks only; no source or application startup."""
import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Column, MetaData, String, Table
from sqlalchemy.dialects import postgresql

from app.common.sql_guard import GovernedTable
from app.modules.qa import chain
from app.modules.static.models import DefStatus, DimValueStatus, MatchMode, ObjectStatus


def rows(items):
    return NS(all=lambda: items)


def fixture(monkeypatch):
    table = Table('ext_device', MetaData(), Column('state_phys', String))
    binding = GovernedTable(table, 'Device', {'state_phys': table.c.state_phys}, ontology_id=8,
                           storage_kind='mirror', projection=frozenset({'state_phys'}))
    prop = NS(api_name='status', display_name='状态', source_column='state_phys', backing_column=None,
              data_type='string', is_sensitive=False, visibility='public', transform='')
    obj = NS(id=1, code='Device', api_name='DeviceAPI', display_name='设备', source_table='source.device',
             status=ObjectStatus.published, properties=[prop])
    dim = NS(id=10, code='device_status', api_name='DeviceStatus', display_name='设备状态', object_id=1,
             attr='status', source_column='Device.status', status=DefStatus.published,
             levels=[NS(name='状态', api_name='status')])
    value = NS(id=100, dimension_id=10, value_key='状态:ready', code='ready', name='就绪',
               level_name='状态', parent=None, synonyms=['可用'], status=DimValueStatus.enabled,
               until_release=None, draft_cr=None)
    mapping = NS(id=200, dimension_id=10, phrase='可以投入使用', targets=['ready'], match=MatchMode.exact,
                 draft_cr=None, conflict=None, resolve=None)
    gov = {'ext_device': binding}
    visible = {'objects': {'Device': {'table': 'ext_device', 'fields': {
        'state_phys': {'api': 'status', 'operations': ['read', 'filter']}}}}}
    session = NS(info={'ontology_id': 8}, scalars=AsyncMock(side_effect=[rows([dim]), rows([value]), rows([mapping])]))
    monkeypatch.setattr(chain, 'governed_tables', lambda oid, session: gov)
    monkeypatch.setattr(chain, '_distinct_values', AsyncMock(side_effect=AssertionError('must not scan source values')))
    return session, obj, prop, dim, value, mapping, gov, visible


def evidence(session, objects, gov, visible=None):
    result = asyncio.run(chain._dimension_lines(session, {obj.code for obj in objects}, objects=objects,
                                                governed=gov, visible_catalog=visible))
    return [json.loads(line.removeprefix('- ')) for line in result]


def test_dictionary_binds_object_api_property_and_actual_mirror_column(monkeypatch):
    session, obj, prop, dim, value, mapping, gov, visible = fixture(monkeypatch)
    result = evidence(session, [obj], gov, visible)[0]
    assert result['object'] == {'id': 'Device', 'api': 'DeviceAPI', 'name': '设备'}
    assert result['property'] == {'api': 'status', 'type': 'string'}
    assert (result['table'], result['column'], result['fieldId']) == ('ext_device', 'state_phys', 'ext_device.state_phys')
    assert result['values'] == [{'label': '就绪', 'code': 'ready', 'synonyms': ['可用'], 'level': '状态', 'parent': None}]
    assert result['mappings'] == [{'phrase': '可以投入使用', 'match': '精确',
                                  'targets': [{'label': '就绪', 'code': 'ready', 'level': '状态'}]}]
    assert session.scalars.await_count == 3
    chain._distinct_values.assert_not_awaited()


@pytest.mark.parametrize('change', ['hidden-object', 'hidden-field', 'wrong-api', 'no-read', 'sensitive', 'ungranted-column'])
def test_dictionary_does_not_export_unauthorized_property_evidence(monkeypatch, change):
    session, obj, prop, dim, value, mapping, gov, visible = fixture(monkeypatch)
    if change == 'hidden-object':
        visible['objects'] = {}
    elif change == 'hidden-field':
        visible['objects']['Device']['fields'] = {}
    elif change == 'wrong-api':
        visible['objects']['Device']['fields']['state_phys']['api'] = 'other'
    elif change == 'no-read':
        visible['objects']['Device']['fields']['state_phys']['operations'] = ['filter']
    elif change == 'sensitive':
        prop.is_sensitive = True
    else:
        gov['ext_device'] = replace(gov['ext_device'], projection=frozenset())
    assert evidence(session, [obj], gov, visible) == []
    session.scalars.assert_not_awaited()


@pytest.mark.parametrize('change', ['unknown-attr', 'other-source', 'unbound-object', 'draft'])
def test_dictionary_requires_an_actual_published_property_binding(monkeypatch, change):
    session, obj, prop, dim, value, mapping, gov, visible = fixture(monkeypatch)
    if change == 'unknown-attr':
        dim.attr = 'not_a_property'
    elif change == 'other-source':
        dim.source_column = 'Other.status'
    elif change == 'unbound-object':
        dim.object_id = 999
    else:
        dim.status = DefStatus.draft
    assert evidence(session, [obj], gov, visible) == []
    assert session.scalars.await_count == 1


def test_disabled_withdrawn_and_draft_values_cannot_be_mapping_targets(monkeypatch):
    session, obj, prop, dim, value, mapping, gov, visible = fixture(monkeypatch)
    inactive = []
    for index, attrs in enumerate(({'status': DimValueStatus.disabled}, {'until_release': 'v2'}, {'draft_cr': 'CR-draft'})):
        item = deepcopy(value)
        item.id, item.code, item.name, item.value_key = 101 + index, f'inactive-{index}', f'停用-{index}', f'状态:inactive-{index}'
        item.__dict__.update(attrs)
        inactive.append(item)
    mapping.targets = ['ready', inactive[0].name]
    session.scalars.side_effect = [rows([dim]), rows([value, *inactive]), rows([mapping])]
    result = evidence(session, [obj], gov, visible)[0]
    assert [item['code'] for item in result['values']] == ['ready']
    assert result['mappings'] == []  # A partially resolvable target set must not change its meaning.


@pytest.mark.parametrize('change', ['draft', 'unknown', 'conflict', 'ambiguous'])
def test_unpublished_or_unresolvable_mappings_are_not_global_synonyms(monkeypatch, change):
    session, obj, prop, dim, value, mapping, gov, visible = fixture(monkeypatch)
    values = [value]
    if change == 'draft':
        mapping.draft_cr = 'CR-draft'
    elif change == 'unknown':
        mapping.targets = ['missing']
    elif change == 'conflict':
        mapping.conflict = 'unresolved'
    else:
        other = deepcopy(value)
        other.id, other.code, other.value_key = 101, 'different', '状态:different'
        values.append(other)
        mapping.targets = ['就绪']
    session.scalars.side_effect = [rows([dim]), rows(values), rows([mapping])]
    assert evidence(session, [obj], gov, visible)[0]['mappings'] == []


def test_value_cap_is_per_dimension_and_never_presented_as_complete_prefix(monkeypatch):
    session, obj, prop, dim, value, mapping, gov, visible = fixture(monkeypatch)
    values = [NS(**{**value.__dict__, 'id': index}) for index in range(chain.DIM_VALUE_CAP + 1)]
    session.scalars.side_effect = [rows([dim]), rows(values)]
    assert evidence(session, [obj], gov, visible) == []
    assert session.scalars.await_count == 2
    query = session.scalars.await_args_list[1].args[0]
    sql = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True})).lower()
    assert 'row_number() over (partition by dim_value.dimension_id' in sql
    assert f'value_no <= {chain.DIM_VALUE_CAP + 1}' in sql


def test_same_codes_in_other_objects_stay_separate_bound_evidence(monkeypatch):
    session, obj, prop, dim, value, mapping, gov, visible = fixture(monkeypatch)
    other = deepcopy(obj)
    other.id, other.code, other.api_name, other.display_name = 2, 'Other', 'OtherAPI', '另一对象'
    table = Table('ext_other', MetaData(), Column('state_phys', String))
    gov['ext_other'] = GovernedTable(table, 'Other', {'state_phys': table.c.state_phys}, ontology_id=8,
                                   storage_kind='mirror', projection=frozenset({'state_phys'}))
    other_dim = deepcopy(dim)
    other_dim.id, other_dim.code, other_dim.object_id, other_dim.source_column = 11, 'other_status', 2, 'Other.status'
    other_value = deepcopy(value)
    other_value.id, other_value.dimension_id, other_value.name = 101, 11, '另一种含义'
    other_map = deepcopy(mapping)
    other_map.id, other_map.dimension_id = 201, 11
    visible['objects']['Other'] = {**deepcopy(visible['objects']['Device']), 'table': 'ext_other'}
    session.scalars.side_effect = [rows([dim, other_dim]), rows([value, other_value]), rows([mapping, other_map])]
    result = evidence(session, [obj, other], gov, visible)
    assert [(item['object']['id'], item['fieldId']) for item in result] == [
        ('Device', 'ext_device.state_phys'), ('Other', 'ext_other.state_phys')]
    assert [item['mappings'][0]['targets'][0]['label'] for item in result] == ['就绪', '另一种含义']
    assert session.scalars.await_count == 3


def test_old_dimension_helper_call_still_uses_governed_metadata(monkeypatch):
    session, obj, prop, dim, value, mapping, gov, visible = fixture(monkeypatch)
    session.scalars.side_effect = [rows([obj]), rows([dim]), rows([value]), rows([mapping])]
    result = asyncio.run(chain._dimension_lines(session, {'Device'}))
    assert json.loads(result[0].removeprefix('- '))['fieldId'] == 'ext_device.state_phys'

"""Sort outputs resolve to governed fields without executing SQL or rewriting its AST."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot
from sqlalchemy import Column, Integer, MetaData, String, Table

from app.core.errors import Forbidden
from app.common.sql_guard import normalize_read_identifiers
from app.modules.governance import query_guard
from app.modules.static.lineage import identity


@pytest.fixture
def order_policy(monkeypatch):
    table = Table('documents', MetaData(), Column('score', Integer), Column('status', String), Column('CamelScore', Integer))
    governed = {'documents': SimpleNamespace(object_type='Doc', table=table, columns=dict(table.c),
                                           aliases=(), projection=frozenset(table.c.keys()))}
    fields = {name: identity('property', 'Doc', name) for name in ('score', 'status', 'CamelScore')}
    state = SimpleNamespace(governed=governed, fields=fields, denied=set(), operations={})
    monkeypatch.setattr(query_guard, 'load_definition', AsyncMock(return_value={'resources': [1]}))
    monkeypatch.setattr(query_guard, 'property_resources', AsyncMock(return_value={
        ('Doc', name): {resource} for name, resource in fields.items()
    }))
    monkeypatch.setattr('app.modules.data.object_composition.enforce_sources', AsyncMock())

    async def enforce(session, user, resources, operation):
        resources = set(resources)
        state.operations.setdefault(operation, set()).update(resources)
        if operation == 'filter' and resources & state.denied:
            raise Forbidden('sorting denied', code='GOVERNANCE_DENIED')
        return {resource: {'mask': 'none'} for resource in resources}

    monkeypatch.setattr(query_guard, 'enforce', enforce)
    return state


@pytest.mark.parametrize('sql', [
    'SELECT score AS v FROM documents ORDER BY v',
    'SELECT score AS v FROM documents ORDER BY 1 DESC NULLS LAST',
    'SELECT score FROM documents ORDER BY score',
    'SELECT SUM(score) AS total FROM documents ORDER BY total',
    'SELECT SUM(score) AS total FROM documents ORDER BY 1',
    'SELECT q.v FROM (SELECT score AS v FROM documents) q ORDER BY q.v',
    'WITH q AS (SELECT score AS v FROM documents) SELECT v FROM q ORDER BY 1',
])
async def test_order_alias_and_position_check_underlying_filter_permission(order_policy, sql):
    tree = sqlglot.parse_one(sql, read='postgres')
    before = tree.sql(dialect='postgres')
    await query_guard.check_sql(None, None, tree, order_policy.governed)
    assert order_policy.fields['score'] in order_policy.operations['filter']
    assert tree.sql(dialect='postgres') == before
    order_policy.denied = {order_policy.fields['score']}
    with pytest.raises(Forbidden) as caught:
        await query_guard.check_sql(None, None, tree, order_policy.governed)
    assert caught.value.code == 'GOVERNANCE_DENIED'


async def test_sort_alias_does_not_borrow_sibling_projection(order_policy):
    sql = ('SELECT d.status AS v FROM documents d '
           'JOIN (SELECT score AS v FROM documents) q ON TRUE ORDER BY v')
    await query_guard.check_sql(None, None, sqlglot.parse_one(sql, read='postgres'), order_policy.governed)
    assert order_policy.fields['status'] in order_policy.operations['filter']
    assert order_policy.fields['score'] not in order_policy.operations['filter']


@pytest.mark.parametrize('sql', [
    'SELECT score AS v, status AS v FROM documents ORDER BY v',
    'SELECT score AS v, status AS V FROM documents ORDER BY v',
    'SELECT score, status AS score FROM documents ORDER BY score',
    'SELECT score FROM documents ORDER BY 2',
    'SELECT * FROM documents ORDER BY 1',
    'SELECT q.v FROM (SELECT score AS v, status AS v FROM documents) q ORDER BY q.v',
    'SELECT score AS v FROM documents d WHERE EXISTS '
    '(SELECT status FROM documents x ORDER BY v)',
    'WITH q(v) AS (SELECT score FROM documents) SELECT v FROM q ORDER BY v',
])
async def test_unresolved_or_ambiguous_sort_output_fails_closed(order_policy, sql):
    with pytest.raises(Forbidden) as caught:
        await query_guard.check_sql(None, None, sqlglot.parse_one(sql, read='postgres'), order_policy.governed)
    assert caught.value.code == 'GOVERNANCE_QUERY_UNRESOLVED'


async def test_count_star_sort_does_not_invent_property_permissions(order_policy):
    tree = sqlglot.parse_one('SELECT COUNT(*) AS n FROM documents ORDER BY n', read='postgres')
    await query_guard.check_sql(None, None, tree, order_policy.governed)
    assert not order_policy.operations['filter']
    assert identity('object', 'Doc') in order_policy.operations['aggregate']


async def test_quoted_output_case_is_resolved_as_postgres_identifier(order_policy):
    tree = sqlglot.parse_one('SELECT score AS "V", status AS v FROM documents ORDER BY "V"', read='postgres')
    await query_guard.check_sql(None, None, tree, order_policy.governed)
    assert order_policy.operations['filter'] == {order_policy.fields['score']}


@pytest.mark.parametrize('sql', [
    'WITH Q AS (SELECT score AS v FROM DOCUMENTS) SELECT Q.v FROM Q ORDER BY Q.v',
    'WITH Q AS (SELECT score AS V FROM DOCUMENTS) SELECT Q.V FROM Q ORDER BY Q.V',
    'WITH "Q" AS (SELECT score AS v FROM DOCUMENTS) SELECT "Q".v FROM "Q" ORDER BY "Q".v',
    'SELECT Q.v FROM (SELECT score AS v FROM DOCUMENTS) Q ORDER BY Q.v',
    'SELECT Q.V FROM (SELECT score AS V FROM DOCUMENTS) Q ORDER BY Q.V',
])
async def test_uppercase_cte_and_derived_aliases_after_normalization(order_policy, sql):
    tree = sqlglot.parse_one(sql, read='postgres')
    normalize_read_identifiers(tree, order_policy.governed)
    before = tree.sql(dialect='postgres')
    await query_guard.check_sql(None, None, tree, order_policy.governed)
    assert order_policy.operations['filter'] == {order_policy.fields['score']}
    assert tree.sql(dialect='postgres') == before


@pytest.mark.parametrize('qualifier,expected', [('"Q"', 'score'), ('q', 'status'), ('Q', 'status')])
async def test_quoted_and_unquoted_sibling_aliases_remain_distinct(order_policy, qualifier, expected):
    sql = (f'SELECT {qualifier}.v AS chosen FROM (SELECT score AS v FROM documents) "Q" '
           'JOIN (SELECT status AS v FROM documents) q ON TRUE ORDER BY chosen')
    tree = sqlglot.parse_one(sql, read='postgres')
    normalize_read_identifiers(tree, order_policy.governed)
    await query_guard.check_sql(None, None, tree, order_policy.governed)
    assert order_policy.operations['filter'] == {order_policy.fields[expected]}


@pytest.mark.parametrize('sql', [
    'WITH "Q" AS (SELECT score AS v FROM documents) SELECT q.v FROM "Q" ORDER BY q.v',
    'SELECT Q.v AS chosen FROM (SELECT score AS v FROM documents) Q '
    'JOIN (SELECT status AS v FROM documents) "q" ON TRUE ORDER BY chosen',
    'SELECT Q.score AS chosen FROM (SELECT score FROM documents) Q '
    'JOIN (SELECT status FROM documents) "q" ON TRUE ORDER BY chosen',
    'SELECT "Q".v AS chosen FROM (SELECT score AS v FROM documents) q ORDER BY chosen',
    'SELECT "camelscore" AS v FROM documents ORDER BY v',
])
async def test_sort_source_case_mismatch_or_semantic_alias_collision_fails_closed(order_policy, sql):
    tree = sqlglot.parse_one(sql, read='postgres')
    normalize_read_identifiers(tree, order_policy.governed)
    with pytest.raises(Forbidden) as caught:
        await query_guard.check_sql(None, None, tree, order_policy.governed)
    assert caught.value.code == 'GOVERNANCE_QUERY_UNRESOLVED'


@pytest.mark.parametrize('column', ['CAMELSCORE', '"CamelScore"'])
async def test_sort_physical_column_uses_normalized_canonical_name(order_policy, column):
    tree = sqlglot.parse_one(f'SELECT D.{column} AS v FROM DOCUMENTS D ORDER BY v', read='postgres')
    normalize_read_identifiers(tree, order_policy.governed)
    await query_guard.check_sql(None, None, tree, order_policy.governed)
    assert order_policy.operations['filter'] == {order_policy.fields['CamelScore']}

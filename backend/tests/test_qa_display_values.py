"""Presentation-only integer precision regression definitions. No live requests."""

from copy import deepcopy
from datetime import date, datetime
import json
from types import SimpleNamespace

from app.modules.qa import service, stream
from app.modules.qa.eval.scoring import score
from app.modules.qa.safe_values import MAX_SAFE_INTEGER, safe_values


def turn():
    return SimpleNamespace(code='T-large', kind=SimpleNamespace(value='answer'), asked_at=None,
        question='大整数', sem_plan={}, caliber_variant=None, vote=None, is_seed=False,
        status=SimpleNamespace(value='done'), sql_text='SELECT value FROM observations', release_id=1,
        answered_ver='v1', snapshot={'answer': {'card': 'table', 'table': {
            'columns': [{'key': 'c0', 'title': '大整数'}], 'items': [{'c0': 9007199254740993}]}}})


def test_recursive_safe_values_preserves_types_and_original_values():
    source = {'numbers': [MAX_SAFE_INTEGER, -MAX_SAFE_INTEGER, MAX_SAFE_INTEGER + 1, -MAX_SAFE_INTEGER - 1],
              'ordinary': [True, False, None, 1.25, '9007199254740993'],
              'dates': (date(2026, 11, 9), datetime(2026, 11, 9, 12))}
    before = deepcopy(source)
    displayed = safe_values(source)
    assert displayed['numbers'] == [MAX_SAFE_INTEGER, -MAX_SAFE_INTEGER,
                                    str(MAX_SAFE_INTEGER + 1), str(-MAX_SAFE_INTEGER - 1)]
    assert displayed['ordinary'] == source['ordinary']
    assert displayed['dates'] == source['dates']
    assert displayed is not source and source == before
    assert type(displayed['ordinary'][0]) is bool and type(displayed['ordinary'][3]) is float


def test_turn_projection_and_paginated_rows_keep_the_saved_integer_exact():
    saved = turn()
    before = deepcopy(saved.snapshot)
    assert service.turn_out(saved)['answer']['table']['items'][0]['c0'] == '9007199254740993'
    _, rows, _ = service.turn_result(saved)
    assert rows[0]['c0'] == '9007199254740993'
    assert saved.snapshot == before and type(saved.snapshot['answer']['table']['items'][0]['c0']) is int


def test_live_and_replayed_sse_serialize_large_integers_without_mutating_event_data():
    payload = {'items': [{'c0': 9007199254740993, 'c1': True, 'c2': 12.5}]}
    encoded = stream.sse('table', payload, 4)
    data = json.loads(next(line[6:] for line in encoded.splitlines() if line.startswith('data: ')))
    assert data['items'][0] == {'c0': '9007199254740993', 'c1': True, 'c2': 12.5}
    assert payload['items'][0]['c0'] == 9007199254740993


def test_scoring_still_uses_the_original_numeric_snapshot_after_display_projection():
    saved = turn()
    service.turn_out(saved)
    expected = {'schemaVersion': 2, 'metric': 'large', 'timeRange': None, 'filters': [],
                'expectedSql': saved.sql_text, 'result': {'rows': [{'c0': 9007199254740993}]}}
    assert score(expected, saved.snapshot, saved.sql_text).status == 'pass'
    expected['result']['rows'][0]['c0'] = 9007199254740992
    assert score(expected, saved.snapshot, saved.sql_text).code == 'RESULT_VALUE_MISMATCH'

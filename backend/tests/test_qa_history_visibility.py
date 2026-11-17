"""Owned archive visibility regressions. Defined without live database or model requests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import Forbidden
from app.modules.qa import retained, repo


class Session:
    def __init__(self, conversation):
        self.info = {'ontology_id': 8}
        self.conversation = conversation
        self.get = AsyncMock(return_value=conversation)


@pytest.mark.parametrize('snapshot', [
    {'answer': {'card': 'table', 'table': {'items': [{'c0': 42}]}}},
    {'code': 'NO_DATA', 'bold': '原始拒答说明'},
    {'answer': {'card': 'clarify', 'text': '原始澄清问题', 'clarify': {'options': ['原始选项']}}},
])
async def test_owned_history_uses_original_projection_despite_changed_runtime_and_missing_source_proof(monkeypatch, snapshot):
    user = SimpleNamespace(id='user-1', ontology_id=8)
    session = Session(SimpleNamespace(owner_id=11, ontology_id=8))
    turn = SimpleNamespace(ontology_id=8, session_id=31, sem_plan={'runtime': 'old'}, snapshot=snapshot,
                           release_id=1, answered_ver='v1')
    lookup = AsyncMock(return_value=11)
    live_authorization = AsyncMock(side_effect=AssertionError('Archive display cannot reauthorize live data'))
    output = AsyncMock()
    monkeypatch.setattr(repo, 'user_pk', lookup)
    monkeypatch.setattr(retained, 'authorize_turn', live_authorization)
    monkeypatch.setattr(retained, 'access_definition', output)
    projected = {**snapshot, 'original': True}
    monkeypatch.setattr(retained.service, 'turn_out', lambda row, applied: projected)
    assert await retained.project_turn(session, user, turn, applied=True) is projected
    assert turn.snapshot == snapshot
    live_authorization.assert_not_awaited()
    output.assert_not_awaited()


async def test_history_owner_lookup_is_cached_per_user_and_ontology(monkeypatch):
    user = SimpleNamespace(id='user-1', ontology_id=8)
    session = Session(SimpleNamespace(owner_id=11, ontology_id=8))
    lookup = AsyncMock(return_value=11)
    monkeypatch.setattr(repo, 'user_pk', lookup)
    for index in range(3):
        await retained.authorize_history(session, user, SimpleNamespace(ontology_id=8, session_id=31, code=f'T{index}'))
    lookup.assert_awaited_once_with(session, 'user-1')
    await retained.authorize_history(session, SimpleNamespace(id='user-2', ontology_id=8),
                                     SimpleNamespace(ontology_id=8, session_id=31))
    assert lookup.await_count == 2


@pytest.mark.parametrize('user_ontology,turn_ontology,conversation_ontology,owner,pk', [
    (9, 8, 8, 11, 11), (8, 9, 8, 11, 11), (8, 8, 9, 11, 11),
    (8, 8, 8, 12, 11), (8, 8, 8, 11, None),
])
async def test_history_still_rejects_other_owners_or_ontologies(monkeypatch, user_ontology, turn_ontology,
                                                              conversation_ontology, owner, pk):
    user = SimpleNamespace(id='user-1', ontology_id=user_ontology)
    session = Session(SimpleNamespace(owner_id=owner, ontology_id=conversation_ontology))
    monkeypatch.setattr(repo, 'user_pk', AsyncMock(return_value=pk))
    with pytest.raises(Forbidden):
        await retained.authorize_history(session, user, SimpleNamespace(ontology_id=turn_ontology, session_id=31))


async def test_missing_history_conversation_is_not_disclosed(monkeypatch):
    session = Session(None)
    monkeypatch.setattr(repo, 'user_pk', AsyncMock(return_value=11))
    with pytest.raises(Forbidden):
        await retained.authorize_history(session, SimpleNamespace(id='user-1', ontology_id=8),
                                         SimpleNamespace(ontology_id=8, session_id=31))

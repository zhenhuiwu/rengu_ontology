from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import app.db.dialects as dialects
from app.core.errors import Conflict
from app.modules.dynamic.schemas import StageIn
from app.modules.dynamic.service import ActionService
from app.modules.qa import workshop_actions


@pytest.mark.asyncio
@pytest.mark.parametrize("replay", [True, False])
async def test_graph_action_replays_exact_key_before_checking_other_unresolved_runs(monkeypatch, replay):
    matching = SimpleNamespace(code="ACT-ORIGINAL")
    svc = ActionService.__new__(ActionService)
    svc.session = object()
    svc.user = SimpleNamespace(ontology_id=1, id="operator", is_service_account=False)
    svc._replay_or_conflict = AsyncMock(return_value=matching if replay else None)
    effect = AsyncMock(return_value={"runId": "ACT-UNKNOWN", "reason": "请先对账"})
    monkeypatch.setattr(workshop_actions, "unresolved_receipt", effect)
    monkeypatch.setattr(dialects, "get_adapter", lambda _: SimpleNamespace(xact_lock=AsyncMock()))

    body = StageIn(typeId="ACTION", objKind="OBJECT", objId="KEY", objLabel="KEY", params="{}",
                   source={"type": "手动"}, idempotencyKey="graph-request")
    if replay:
        assert await svc.stage(body, expected_type_version="v1", guard_unresolved=True) == (matching, False)
        effect.assert_not_awaited()
    else:
        with pytest.raises(Conflict) as error:
            await svc.stage(body, expected_type_version="v1", guard_unresolved=True)
        assert error.value.code == "ACTION_RECONCILE_REQUIRED"
        assert error.value.details["runId"] == "ACT-UNKNOWN"
        effect.assert_awaited_once_with(svc, body)

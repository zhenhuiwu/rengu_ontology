from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.qa.workshop_actions import BatchIn, params_for, rejection, same_parameters


def batch(**overrides):
    return BatchIn.model_validate({
        "batchRequestId": str(uuid4()), "expectedTypeVersion": "v3", "objectType": "Item",
        "objectIds": ["01", "02"], "params": {"enabled": False}, "targetParams": ["target"],
        **overrides,
    })


def test_target_binding_preserves_types_and_each_selected_identity():
    import json

    request = batch()
    for target in request.object_ids:
        assert json.loads(params_for(request, target, {"target": "对象引用 · Item"})) == {
            "enabled": False, "target": target,
        }
    with pytest.raises(AppError):
        params_for(request, "invalid", {"target": "整数"})


def test_duplicate_targets_and_conflicting_bindings_are_rejected():
    with pytest.raises(ValidationError):
        batch(objectIds=["01", "01"])
    with pytest.raises(ValidationError):
        batch(params={"target": "different"})


def test_individual_rejection_retains_the_failed_criterion():
    error = SimpleNamespace(details={"failed": [{"name": "数量", "fail": "超过剩余额度"}]},
                            code="SUBMISSION_CRITERIA_FAILED", message="提交条件未通过")
    assert rejection(error) == {"code": "SUBMISSION_CRITERIA_FAILED", "status": "失败",
                                "reason": "提交条件未通过；超过剩余额度"}


def test_unknown_run_match_uses_typed_params_independent_of_key_order():
    assert same_parameters('{"b":true,"a":"01"}', '{"a":"01", "b":true}')
    assert not same_parameters('{"n":1}', '{"n":"1"}')
    assert not same_parameters('{"n":true}', '{"n":1}')


@pytest.mark.asyncio
async def test_unresolved_effect_is_retained_without_revealing_hidden_run(monkeypatch):
    from app.core.errors import Forbidden
    from app.modules.dynamic.models import ActionStatus
    from app.modules.integration import reconcile
    from app.modules.qa import workshop_actions

    lock = AsyncMock(return_value=SimpleNamespace(code="original", status=ActionStatus.unknown))
    monkeypatch.setattr(reconcile, "lock_run", lock)
    monkeypatch.setattr(workshop_actions, "get_adapter", lambda _: SimpleNamespace(xact_lock=AsyncMock()))
    session = SimpleNamespace(execute=AsyncMock(return_value=[("original", '{"quantity":2}', None)]))
    svc = SimpleNamespace(session=session, user=SimpleNamespace(ontology_id=1), get=AsyncMock(side_effect=Forbidden()))
    stage = SimpleNamespace(type_id="action", obj_kind="item", obj_id="first", params='{"quantity":1}')

    assert await workshop_actions.unresolved_receipt(svc, stage) is None
    lock.assert_not_called()

    stage.params = '{"quantity":2}'
    receipt = await workshop_actions.unresolved_receipt(svc, stage)
    assert receipt["status"] == ActionStatus.unknown.value and "runId" not in receipt
    lock.assert_awaited_once_with(session, "original")

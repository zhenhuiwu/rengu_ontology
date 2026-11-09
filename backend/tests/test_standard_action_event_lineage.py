"""Standard queue and completion facts retain the same action visibility. Not run during development."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.common.auth import CurrentUser
from app.core.errors import NotFound
from app.modules.event.platform_context import authorize_completion_view


def envelope(api):
    payload = {"runId": "ACT-28", "actionType": "operate"}
    payload.update({"system": "EXT-1", "idemKey": "stable", "waitedMs": 0}
                   if api == "ActionOutcomeUnknown" else {
                       "targetId": "row-1", "initiator": "U-1", "confirmer": "U-1", "writeback": "200"})
    return SimpleNamespace(ontology_id=8, obj_kind=None, source="dynamic", producer_type=api,
        producer_object_type="ActionRun", object_id="ACT-28", payload=payload,
        definition_snapshot={"api": api, "id": api, "source": "动作", "objectApi": "ActionRun",
            "objKind": None, "payload": [{"api": key, "type": "整数" if key == "waitedMs" else "字符串",
                "required": True} for key in payload]})


@pytest.mark.parametrize("api", ["ActionOutcomeUnknown", "ActionExecuted"])
def test_real_standard_event_uses_original_action_scope_even_after_success(monkeypatch, api):
    from app.common import ontology
    from app.modules.dynamic import row_scope

    scope = AsyncMock(side_effect=lambda _session, query, *_args: query)
    monkeypatch.setattr(row_scope, "scoped_instances", scope)
    monkeypatch.setattr(ontology, "require_ontology_id", lambda _session: 8)
    run = SimpleNamespace(code="ACT-28", action_type_code="operate-code", type_version="v1",
                          sys_code="EXT-1", idem_key="stable", obj_id="row-1", status="成功")
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[run, "operate"]))
    user = CurrentUser(id="U-1", name="viewer", ontology_id=8, func={"action-center": "view"})
    event = envelope(api)
    assert asyncio.run(authorize_completion_view(session, user, event))
    assert event.payload.get("waitedMs", 0) == 0
    scope.assert_awaited_once()


def test_forged_unknown_envelope_cannot_use_platform_visibility():
    event = envelope("ActionOutcomeUnknown")
    event.payload["waitedMs"] = "0"
    assert not asyncio.run(authorize_completion_view(None, None, event))
    event = envelope("ActionOutcomeUnknown")
    event.source = "external"
    assert not asyncio.run(authorize_completion_view(None, None, event))


def test_hidden_original_action_remains_hidden(monkeypatch):
    from app.common import ontology
    from app.modules.dynamic import row_scope

    monkeypatch.setattr(row_scope, "scoped_instances", AsyncMock(side_effect=lambda _session, query, *_args: query))
    monkeypatch.setattr(ontology, "require_ontology_id", lambda _session: 8)
    session = SimpleNamespace(scalar=AsyncMock(return_value=None))
    user = CurrentUser(id="U-1", name="viewer", ontology_id=8, func={"action-center": "view"})
    with pytest.raises(NotFound):
        asyncio.run(authorize_completion_view(session, user, envelope("ActionOutcomeUnknown")))

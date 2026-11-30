"""Unit tests for P1 intent router ontology capability digest and large fetch_connector observation projection."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.qa import goal_runtime, workbench_service


@pytest.mark.asyncio
async def test_capability_digest_returns_compact_permission_scoped_summary(monkeypatch):
    from app.modules.qa import ontology_subgraph

    fake_graph = {
        "objects": {
            "ObjA": {"id": "ObjA", "name": "对象A", "rowAccess": "all"},
            "ObjHidden": {"id": "ObjHidden", "name": "隐藏对象", "rowAccess": "none"},
        },
        "actions": [
            {"id": "act_1", "name": "动作一", "object": "ObjA", "policy": {"mode": "auto"}, "rowAccess": "all"},
            {"id": "act_hidden", "name": "隐藏动作", "object": "ObjHidden", "policy": {"mode": "confirm"}, "rowAccess": "none"},
        ],
        "connectors": [
            {"sysCode": "EXT-1", "opCode": "live_state", "name": "实时态势"},
        ],
        "rules": [
            {"id": "R-1", "name": "高危规则", "trigger": "事件", "actionType": "act_1", "rowAccess": "all"},
            {"id": "R-hidden", "name": "隐藏规则", "trigger": "事件", "rowAccess": "none"},
        ],
    }
    monkeypatch.setattr(ontology_subgraph, "build_authorized_graph", AsyncMock(return_value=fake_graph))

    fake_session = SimpleNamespace(
        scalars=AsyncMock(),
        execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [])),
        info={"ontology_id": 45},
    )
    fake_user = SimpleNamespace(func={"object-search": "view", "rules": "none"})
    digest = await workbench_service._capability_digest(fake_session, fake_user)
    assert digest is not None
    assert digest["objects"] == [{"id": "ObjA", "name": "对象A"}]
    assert digest["actions"] == [{"id": "act_1", "name": "动作一", "targetObject": "ObjA", "policy": "auto"}]
    assert digest["connectors"] == [{"sysCode": "EXT-1", "opCode": "live_state", "name": "实时态势"}]
    assert digest["rules"] == [{"id": "R-1", "name": "高危规则", "trigger": "事件", "actionType": "act_1"}]


def test_large_fetch_connector_preserves_up_to_60_entities_without_dropping_after_10():
    # Build a >16KB connector payload with 35 entities carrying bulky nested telemetry arrays.
    entities = [
        {
            "entityId": f"E-{idx:03d}",
            "name": f"平台{idx}",
            "camp": 1 if idx % 2 == 0 else 2,
            "lon": 114.0 + idx * 0.1,
            "lat": 20.0 + idx * 0.05,
            "speed": 20 + idx,
            "alive": True,
            "trajectoryHistory": [{"t": t, "x": 114.0, "y": 20.0, "meta": "x" * 40} for t in range(12)],
        }
        for idx in range(35)
    ]
    payload = {"ok": True, "data": {"roomId": 88001, "status": "running", "entities": entities}}

    projected = goal_runtime.model_evidence(payload, "fetch_connector")
    assert isinstance(projected["data"]["entities"], list)
    assert len(projected["data"]["entities"]) == 35
    # Verify entity #35 (index 34) is still visible and bulky trajectory array was summarized cleanly.
    last = projected["data"]["entities"][-1]
    assert last["entityId"] == "E-034"
    assert last["speed"] == 54
    assert last["trajectoryHistory"] == {"omitted": "list", "count": 12}


def test_huge_fetch_connector_over_60_entities_keeps_cap_and_read_more_hint():
    entities = [
        {
            "entityId": f"E-{idx:03d}",
            "name": f"平台{idx}",
            "camp": 2,
            "lon": 120.0,
            "lat": 23.0,
            "speed": 18,
            "blob": "a" * 300,
        }
        for idx in range(85)
    ]
    payload = {"ok": True, "data": {"roomId": 88001, "entities": entities}}

    projected = goal_runtime.model_evidence(payload, "fetch_connector")
    ent_block = projected["data"]["entities"]
    assert isinstance(ent_block, dict)
    assert ent_block["total"] == 85
    assert ent_block["readMore"] is True
    assert len(ent_block["items"]) >= 30

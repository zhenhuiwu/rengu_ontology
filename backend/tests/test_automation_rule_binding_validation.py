"""Unexecuted boundary regressions; malformed mappings are client errors, never raw validation failures."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.errors import AppError
from app.modules.automation import rule_binding


def flow():
    return SimpleNamespace(
        enabled=True,
        version=1,
        definition={
            "inputs": [{"api": "value", "name": "输入", "type": "integer"}],
            "steps": [
                {"id": "calculate", "name": "计算", "kind": "function", "target": "fn", "version": "v1"}
            ],
        },
    )


@pytest.mark.parametrize("trigger", ["not-an-object", [], False, 1])
async def test_non_dict_rule_trigger_is_422(trigger):
    with pytest.raises(AppError) as exc:
        await rule_binding.validate_binding(object(), object(), {"trigger": trigger})
    assert exc.value.code == "AUTOMATION_INVALID" and exc.value.status_code == 422


@pytest.mark.parametrize(
    "binding", ["secret-raw-value", {"source": "unknown"}, {"source": "context", "path": "bad..path"}]
)
async def test_binding_schema_errors_become_safe_client_errors(binding):
    rule = {
        "trigger": {"automation": {"enabled": True, "id": "flow", "version": 1, "inputs": {"value": binding}}}
    }
    with (
        patch.object(rule_binding, "definition", AsyncMock(return_value=flow())),
        patch.object(rule_binding, "validate_targets", AsyncMock()),
        pytest.raises(AppError) as exc,
    ):
        await rule_binding.validate_binding(object(), object(), rule)
    assert exc.value.code == "AUTOMATION_INVALID" and exc.value.status_code == 422
    assert "secret-raw-value" not in exc.value.message


async def test_missing_resolved_value_is_422_and_never_starts_a_run():
    rule = SimpleNamespace(
        trigger={
            "automation": {
                "enabled": True,
                "id": "flow",
                "version": 1,
                "inputs": {"value": {"source": "context", "path": "payload.missing"}},
            }
        },
        auto_stage={},
        code="R-known",
        version=1,
    )
    event = SimpleNamespace(code="EV-known", object_id="1", obj_kind="Thing", payload={})
    with (
        patch.object(rule_binding, "validate_binding", AsyncMock()),
        patch("app.modules.machine.principal.actor_of", return_value="owner"),
        patch("app.modules.dynamic.sections.rule_def", return_value=dict.fromkeys(
            ("version", "objKind", "expr", "conds", "logic", "trigger", "autoStage", "output", "level")
        )),
        patch.object(rule_binding, "start", AsyncMock()) as start,
        pytest.raises(AppError) as exc,
    ):
        await rule_binding.start_from_rule(
            object(), object(), rule, event, SimpleNamespace(code="A-known", hit_code="RH-known"), origin={"kind": "event"}
        )
    assert exc.value.code == "AUTOMATION_INVALID" and exc.value.status_code == 422
    start.assert_not_awaited()

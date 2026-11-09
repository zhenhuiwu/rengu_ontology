"""Pure receipt-policy regressions; no database or remote calculation is contacted."""

import json

from app.core.errors import AppError
from app.modules.functions.invocations import invocation_kind, safe_error, safe_origin, summary


def test_payload_values_and_keys_are_not_retained():
    value = {"password": "rg_live_private-token", "message": {"authorization": "Bearer private"}, "score": 42}
    observed = json.dumps(summary(value))
    assert summary(value) == {"type": "object", "fields": 3, "types": ["number", "object", "string"]}
    assert not any(secret in observed for secret in ("password", "rg_live_", "authorization", "Bearer", "42"))


def test_test_and_preflight_are_never_production_calls():
    assert invocation_kind(safe_origin({"kind": "action", "phase": "preflight", "runId": "ACT-1"})) == "trial"
    assert invocation_kind(safe_origin({"kind": "test", "phase": "test"})) == "test"
    assert (
        invocation_kind(safe_origin({"kind": "automation", "phase": "execute", "runId": "FLOW-1"}))
        == "automation"
    )


def test_only_safe_origin_ids_and_error_codes_survive():
    assert safe_origin(
        {
            "kind": "automation",
            "runId": "FLOW-1",
            "stepId": "step-2",
            "phase": "execute",
            "password": "secret",
        }
    ) == {"kind": "automation", "runId": "FLOW-1", "stepId": "step-2", "phase": "execute"}
    assert "runId" not in safe_origin({"kind": "api", "runId": "rg_live_secret"})
    assert safe_error(ValueError("password secret")) == "FUNCTION_EXECUTION_FAILED"
    assert (
        safe_error(AppError("password secret", code="FUNCTION_REMOTE_TIMEOUT")) == "FUNCTION_REMOTE_TIMEOUT"
    )

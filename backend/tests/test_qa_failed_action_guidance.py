"""Unexecuted regression definitions for API9's rejected lifecycle action card."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.qa.intent import action_snapshot


def proposal():
    return {"type": "change_name", "name": "修改名称", "objKind": "Device", "objId": "2",
            "objLabel": "设备2", "params": {"target_name": "fixture-invalid-state"}}


@pytest.mark.parametrize("mode,ai_allowed", [("confirm", True), ("auto", True), ("suggest", True), ("confirm", False)])
@pytest.mark.parametrize("reason_key", ["fail", "msg"])
def test_failed_check_displays_safe_reason_and_adjustment_guidance(mode, ai_allowed, reason_key):
    failure = {"name": "生命周期条件", reason_key: "当前状态变化没有唯一的已授权迁移"}
    check = {"passed": False, "checked": 0, "failed": [failure]}
    answer = action_snapshot(proposal(), check, {"mode": mode, "aiAllowed": ai_allowed})["answer"]
    assert "当前状态变化没有唯一的已授权迁移" in answer["text"]
    assert "调整目标对象或参数" in answer["text"]
    assert "可在问数中确认并执行" not in answer["text"]
    assert answer["action"]["dryRun"]["failed"] == [failure]
    assert answer["action"]["dryRun"]["passed"] is False


def test_checker_fail_reason_takes_precedence_and_success_keeps_policy_guidance():
    answer = action_snapshot(proposal(), {"passed": False, "failed": [{
        "name": "生命周期条件", "msg": "概述", "fail": "安全的具体原因",
    }]})["answer"]
    assert "安全的具体原因" in answer["text"] and "概述" not in answer["text"]
    passed = action_snapshot(proposal(), {"passed": True, "failed": []})["answer"]
    assert "提交条件已满足" in passed["text"] and "可在问数中确认并执行" in passed["text"]


@pytest.mark.parametrize("code,label", [
    ("LIFECYCLE_TRANSITION_DENIED", "生命周期条件"),
    ("LIFECYCLE_MIRROR_UNAVAILABLE", "生命周期条件"),
    ("SOURCE_WRITE_NOT_AUTHORIZED", "操作与副作用映射"),
])
async def test_shared_checker_labels_lifecycle_failures_without_replacing_reason(monkeypatch, code, label):
    from app.modules.action import checker
    from app.modules.admin.roles import RoleService
    from app.modules.integration import action_edits, source_database

    session = SimpleNamespace(scalars=AsyncMock(return_value=[]))
    user = SimpleNamespace(is_service_account=False, id="owner")
    monkeypatch.setattr(checker, "require_ontology_id", lambda _: 8)
    monkeypatch.setattr(RoleService, "effective_access", AsyncMock(return_value=([], None)))
    monkeypatch.setattr(checker.DatabaseSubmissionChecker, "context_references", AsyncMock(return_value={}))
    monkeypatch.setattr(action_edits, "resolved_params", AsyncMock(return_value={}))
    monkeypatch.setattr(action_edits, "external_webhook", AsyncMock(return_value=False))
    monkeypatch.setattr(source_database, "preflight_lifecycle", AsyncMock(side_effect=AppError(
        "安全的具体原因", code=code, status_code=409,
    )))
    action = {"id": "change_name", "version": "v1", "params": [], "conds": [], "sysId": "EXT-source"}
    result = await checker.DatabaseSubmissionChecker(session, user).run(action, {
        "objKind": "Device", "objId": "2", "params": {},
    })
    assert result["passed"] is False
    assert result["failed"] == [{"name": label, "fail": "安全的具体原因"}]

"""Unit tests for scheduled AI goal triggers and rule-to-AI-goal bindings."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.qa.goal_contracts import TriggerInput
from app.modules.qa.goal_events import (
    next_schedule_slot,
    prev_schedule_slot,
    schedule_slot_expired,
    validate_schedule,
)
from app.modules.qa.rule_goal_binding import _render_goal, validate_rule_goal_binding


def test_trigger_input_schedule_contract():
    item = TriggerInput.model_validate(
        {
            "kind": "schedule",
            "name": "每小时巡检",
            "enabled": True,
            "cron": "0 * * * *",
            "timezone": "Asia/Shanghai",
            "overlap": "skip",
            "deadlineMinutes": 55,
            "template": {
                "goal": "每小时检查未关闭工单并评估超时风险",
                "mode": "auto",
                "deliverable": "business",
                "scope": [],
            },
        }
    )
    assert item.kind == "schedule"
    assert item.cron == "0 * * * *"
    assert item.deadline_minutes == 55
    assert item.event_type is None


def test_trigger_input_schedule_rejects_invalid_combinations():
    with pytest.raises(ValidationError):
        TriggerInput.model_validate(
            {
                "kind": "schedule",
                "name": "缺少Cron",
                "template": {"goal": "巡检", "mode": "auto", "deliverable": "report", "scope": []},
            }
        )
    with pytest.raises(ValidationError):
        TriggerInput.model_validate(
            {
                "kind": "schedule",
                "name": "带固定截止时间",
                "cron": "0 * * * *",
                "template": {
                    "goal": "巡检",
                    "mode": "auto",
                    "deliverable": "report",
                    "scope": [],
                    "deadline": "2030-01-01T00:00:00+08:00",
                },
            }
        )
    with pytest.raises(ValidationError):
        TriggerInput.model_validate(
            {
                "kind": "event",
                "name": "事件模式不允许Cron",
                "eventType": "order_created",
                "cron": "0 * * * *",
                "template": {"goal": "处理", "mode": "plan", "deliverable": "report", "scope": []},
            }
        )


def test_schedule_slot_math_and_expiry():
    expr, zone = validate_schedule("0 * * * *", "Asia/Shanghai")
    assert expr == "0 * * * *"
    assert zone.key == "Asia/Shanghai"

    with pytest.raises(AppError):
        validate_schedule("0 * * *", "Asia/Shanghai")
    with pytest.raises(AppError):
        validate_schedule("H * * * *", "Asia/Shanghai")
    with pytest.raises(AppError):
        validate_schedule("0 * * * *", "Invalid/Timezone")

    base = datetime(2026, 11, 20, 2, 15, 0, tzinfo=UTC)  # 10:15 Asia/Shanghai
    nxt = next_schedule_slot("0 * * * *", "Asia/Shanghai", base)
    prv = prev_schedule_slot("0 * * * *", "Asia/Shanghai", base)
    assert nxt == datetime(2026, 11, 20, 3, 0, 0, tzinfo=UTC)
    assert prv == datetime(2026, 11, 20, 2, 0, 0, tzinfo=UTC)

    assert schedule_slot_expired(0, prv, datetime(2026, 11, 20, 2, 0, 30, tzinfo=UTC)) is False
    assert schedule_slot_expired(0, prv, datetime(2026, 11, 20, 2, 1, 0, tzinfo=UTC)) is True
    assert schedule_slot_expired(15, prv, datetime(2026, 11, 20, 2, 15, 0, tzinfo=UTC)) is False
    assert schedule_slot_expired(15, prv, datetime(2026, 11, 20, 2, 16, 0, tzinfo=UTC)) is True


def test_rule_goal_placeholder_rendering():
    rendered = _render_goal(
        "检查对象 ${objectLabel}（${objectId}），命中值 ${value}，告警 ${alertId}",
        {"objectId": "SO-01", "objectLabel": "工单SO-01", "value": "6.5", "alertId": "AL-1"},
        {"objectId", "objectLabel", "value", "alertId"},
    )
    assert rendered == "检查对象 工单SO-01（SO-01），命中值 6.5，告警 AL-1"

    with pytest.raises(AppError):
        _render_goal(
            "引用非法字段 ${secretToken}",
            {"objectId": "SO-01"},
            {"objectId"},
        )


@pytest.mark.asyncio
async def test_validate_rule_goal_binding_rejects_conflicts():
    user = SimpleNamespace(id="U010001")
    with pytest.raises(AppError) as exc:
        await validate_rule_goal_binding(
            None,
            user,
            {
                "output": "告警",
                "autoStage": {"enabled": True},
                "trigger": {"kind": "定时", "aiGoal": {"enabled": True, "goal": "检查异常", "mode": "auto"}},
            },
        )
    assert "不能同时启用" in exc.value.message

    with pytest.raises(AppError) as exc2:
        await validate_rule_goal_binding(
            None,
            user,
            {
                "output": "通知",
                "trigger": {"kind": "定时", "aiGoal": {"enabled": True, "goal": "检查异常", "mode": "auto"}},
            },
        )
    assert "仅生成告警的规则" in exc2.value.message

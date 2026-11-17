"""Customer-facing answers use verified evidence, retaining historical provenance."""

from unittest.mock import AsyncMock

import pytest

from app.modules.office import service as office
from app.modules.qa.goal_acceptance import success_summary
from app.modules.qa.workbench_service import summary_text


def test_office_answer_describes_real_ticket_and_does_not_claim_hardware_repair():
    result = {
        "kind": "office_ticket",
        "status": "satisfied",
        "actual": True,
        "evidence": {
            "assets": [{"id": "A1", "name": "前台打印机"}],
            "assigneeNames": {"U1": "李工"},
            "tickets": {"A1": {"status": "assigned", "priority": "high", "assignee": "U1"}},
        },
    }
    text = success_summary({"kind": "all", "status": "satisfied", "children": [result, result]})
    assert text == "前台打印机的维修工单已指派，维修人为李工，优先级为高。"
    assert "修复" not in text and "U1" not in text


def test_condition_answer_includes_business_value_without_internal_identifiers():
    result = {
        "kind": "condition",
        "status": "satisfied",
        "actual": True,
        "observedAt": "2026-11-15T08:51:17+00:00",
        "evidence": {
            "conditionName": "资产位置已登记",
            "condition": "BC-internal",
            "facts": {
                "location": {"label": "办公位置", "value": "三楼接待区", "status": "observed"},
            },
        },
    }
    text = success_summary(result)
    assert "已确认资产位置已登记" in text and "办公位置为三楼接待区" in text
    assert "核验时间" in text and "BC-internal" not in text
    saved = summary_text({"conclusion": {"status": "goal_verified", "acceptance": result}})
    assert saved.startswith("根据已保存的核验记录") and "三楼接待区" in saved


def test_negative_condition_and_any_alternatives_keep_their_actual_truth():
    negative = {
        "kind": "condition",
        "status": "satisfied",
        "actual": False,
        "evidence": {"conditionName": "设备已归档"},
    }
    text = success_summary(
        {
            "kind": "any",
            "status": "satisfied",
            "children": [
                {"kind": "condition", "status": "pending", "evidence": {"conditionName": "错误结论"}},
                negative,
            ],
        }
    )
    assert "设备已归档”的核验结果为否" in text and "错误结论" not in text
    assert success_summary({"status": "pending", "children": [negative]}) == ""


def test_sustained_metric_answer_reports_only_observed_sampling_window():
    result = {
        "kind": "sustained",
        "status": "satisfied",
        "requiredSeconds": 60,
        "children": [{"kind": "metric", "status": "satisfied", "actual": "0"}],
    }
    text = success_summary(result, {"root.0": "缺失位置数量（台，v1）等于 0"})
    assert "缺失位置数量，实际为0" in text and "按采样记录连续达标 60 秒" in text
    assert "v1" not in text


def test_saved_report_and_revoked_evidence_follow_existing_visibility():
    assert summary_text(
        {"conclusion": {"status": "report_ready", "aiExplanation": "当前有两台设备待维修。"}}
    ).endswith("当前有两台设备待维修。")
    assert (
        summary_text({"evidenceUnavailable": "当前权限不足", "conclusion": {"aiExplanation": "隐藏内容"}})
        == "当前权限不足"
    )


@pytest.mark.asyncio
async def test_member_names_reuse_existing_eligibility_lookup_without_mutating_scope_shape(monkeypatch):
    lookup = AsyncMock(return_value=[{"id": "U1", "name": "李工"}])
    monkeypatch.setattr(office, "members", lookup)
    result = {"tickets": {"A1": {"assignee": "U1"}, "A2": {"assignee": "U2"}}}
    names = await office._scope_eligibility(None, result)
    assert names == {"U1": "李工"}
    assert result["tickets"]["A1"] == {"assignee": "U1", "assigneeEligible": True}
    assert not result["tickets"]["A2"]["assigneeEligible"]
    lookup.assert_awaited_once_with(None, codes={"U1", "U2"})

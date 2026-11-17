"""Action discovery regressions; fake sessions only, no database or external actions."""

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace as Namespace
from unittest.mock import AsyncMock

import pytest

from app.modules.action.models import (
    ActionParam,
    ActionType,
    CriterionKind,
    EditOp,
    EffectKind,
    OntologyEditRule,
    SideEffect,
    SubmissionCriterion,
    TypeStatus,
)
from app.modules.qa import action_context, definition_answers, intent
from app.modules.static import capabilities as caps


def action(code="A-031", name="合成调整"):
    return {
        "id": code,
        "name": name,
        "version": "v2",
        "object": "Device",
        "rowAccess": "scoped",
        "status": "已发布",
        "params": [{"api": "score", "name": "评分", "type": "整数", "required": True}],
        "policy": {"mode": "confirm"},
        "desc": "用于合成设备评分调整",
        "conds": [
            {"kind": "上下文对象", "name": "设备可用", "expr": "obj.enabled == True", "fail": "设备不可用"}
        ],
        "writeback": {
            "edits": [{"op": "修改", "obj": "Device", "field": "评分"}],
            "effects": [{"kind": "通知", "target": "负责人", "when": "成功后", "note": "发送调整通知"}],
        },
    }


@asynccontextmanager
async def nested():
    yield


def test_public_action_details_use_an_explicit_allowlist():
    item = action()
    item.update(endpoint="SECRET_ENDPOINT", httpMapping={"token": "SECRET_TOKEN"}, _ast="SECRET_AST")
    item["conds"][0]["_ast"] = "SECRET_CONDITION_AST"
    item["writeback"]["edits"].append({"op": "修改", "obj": "Device", "field": '{"token":"SECRET_MAPPING"}'})
    item["writeback"]["effects"].append(
        {
            "kind": "Webhook",
            "target": "SECRET_URL",
            "when": "成功后",
            "note": '{"headers":"SECRET_HEADERS"}',
        }
    )
    details = caps.action_details(item)
    assert set(details) == {"desc", "conds", "writeback"}
    assert details["conds"][0] == {key: value for key, value in item["conds"][0].items() if key != "_ast"}
    assert details["writeback"]["edits"][0]["field"] == "评分"
    assert "结构化映射" in details["writeback"]["edits"][1]["field"]
    assert "SECRET" not in str(details)
    assert item["writeback"]["effects"][1]["target"] == "SECRET_URL"
    assert details["writeback"]["effects"][1]["target"] == ""
    assert details["writeback"]["effects"][1]["targetHidden"] is True
    assert caps.action_details(details) == details
    assert "目标地址不公开" in intent.action_summary(details)


def test_published_condition_reference_is_discoverable_without_execution_mapping():
    item=action()
    item["conds"][0]["expr"]='{"v":2,"condition":{"id":"BC-one","version":3}}'
    details=caps.action_details(item)
    assert details["conds"][0]["expr"]==item["conds"][0]["expr"]
    assert caps.action_details(details)==details


@pytest.mark.asyncio
async def test_capability_action_projection_keeps_declarations_not_execution_configuration(monkeypatch):
    model = ActionType(
        id=1,
        code="A-031",
        name="合成调整",
        api="adjust",
        grp="合成",
        version="v2",
        status=TypeStatus.published,
        target_kind="Device",
        target_api="Device",
        desc_tpl="评分调整",
        system=None,
        params=[
            ActionParam(
                seq=0,
                name="评分",
                api="score",
                type="整数",
                required=True,
                default_text="",
                rule_text="",
                rule_expr=None,
            )
        ],
        conds=[
            SubmissionCriterion(
                seq=0,
                kind=CriterionKind.context_object,
                name="设备可用",
                expr_text="obj.enabled == True",
                expr_ast={"secret": True},
                fail_msg="不可用",
            )
        ],
        edits=[OntologyEditRule(seq=0, op=EditOp.modify, obj="Device", field="评分")],
        effects=[SideEffect(seq=0, kind=EffectKind.notify, target="负责人", when_text="成功后", note="通知")],
        rules=[],
        endpoint="SECRET_ENDPOINT",
        http_mapping={"headers": "SECRET_HEADERS"},
    )
    session = Namespace(scalars=AsyncMock(return_value=[model]))
    monkeypatch.setattr(caps.action_policy, "version_policies", AsyncMock(return_value={}))
    monkeypatch.setattr(caps, "_row_access", AsyncMock(return_value="scoped"))
    item = (await caps._actions(session, Namespace(), {}, {}, None))[0]
    assert item["desc"] == "评分调整" and item["conds"][0]["expr"] == "obj.enabled == True"
    assert item["writeback"]["edits"][0]["field"] == "评分"
    assert item["writeback"]["effects"][0]["target"] == "负责人"
    assert item["version"] == "v2" and item["rowAccess"] == "scoped"
    assert "SECRET" not in str(item) and "expr_ast" not in str(item)


@pytest.mark.asyncio
async def test_all_authorized_actions_are_available_to_plans_and_revisions(monkeypatch):
    rows = [action(f"A-{index:03}", f"合成调整{index}") for index in range(1, 42)]
    rows.append({**action("HIDDEN"), "rowAccess": "none"})
    reader = AsyncMock(return_value={"actions": rows})
    monkeypatch.setattr("app.modules.qa.capability_context.capabilities", reader)
    catalog = await intent.action_catalog(Namespace(begin_nested=nested), Namespace())
    assert len(catalog) == 41
    question = "请调整编号 DEV-1 的设备，评分设为40，仅生成建议"
    proposal, error = intent.parse_action_plan(
        {
            "type": "A-041",
            "target": {"by": "id", "value": "DEV-1", "quote": "编号 DEV-1 的设备"},
            "params": {"score": 40},
            "reason": "合成验证",
        },
        catalog,
        question=question,
    )
    assert error is None and proposal["type"] == "A-041"
    previous = {
        "sourceTurnId": "T1",
        "sourceCardHash": "a" * 64,
        "type": "A-041",
        "typeVersion": "v2",
        "objKind": "Device",
        "objId": "DEV-1",
        "params": {"score": 40},
    }
    revised, error = action_context.revision_plan(
        {
            "sourceTurnId": "T1",
            "sourceCardHash": "a" * 64,
            "changes": {"score": 50},
        },
        previous,
        catalog,
    )
    assert error is None and revised["params"] == {"score": 50}
    lines = intent.action_lines(catalog)
    assert len(lines) == 41 and "A-041" in lines[-1]
    assert "合成设备评分调整" in lines[-1] and "设备可用" in lines[-1] and "发送调整通知" in lines[-1]
    assert "confirm" in lines[-1]
    for empty in ({}, {"omitted": [{"section": "actions"}]}):
        reader.return_value = empty
        assert await intent.action_catalog(Namespace(begin_nested=nested), Namespace()) == []
    reader.side_effect = RuntimeError("unavailable")
    assert await intent.action_catalog(Namespace(begin_nested=nested), Namespace()) == []


def test_summary_is_bounded_explicit_and_does_not_clip_structural_fields():
    item = action()
    item["targetKind"] = item["object"]
    item["params"].append({"api": "last_parameter", "name": "尾部参数", "type": "字符串", "required": False})
    item["desc"] = "很长的说明" * 1000
    original = deepcopy(item)
    summary = intent.action_summary(item)
    assert len(summary) <= 1200 and "摘要已截短" in summary
    assert "未核验" in summary and "不证明已执行" in summary
    line = intent.action_lines([item])[0]
    assert "A-031" in line and "Device" in line and "last_parameter" in line
    assert item == original


@pytest.mark.asyncio
async def test_action_evidence_checks_version_and_prioritizes_unique_named_action(monkeypatch):
    rows = [action("A-001", "普通调整"), action()]
    objects = [{"id": f"O{index}", "name": f"对象{index}"} for index in range(85)]
    catalog = {"objects": objects, "actions": rows}
    definition = {**action(), "targetKind": "Device"}
    monkeypatch.setattr(definition_answers, "capabilities", AsyncMock(return_value=catalog))
    read_definition = AsyncMock(return_value=definition)
    monkeypatch.setattr(definition_answers, "definition", read_definition)
    monkeypatch.setattr(definition_answers, "StaticService", lambda *args: Namespace())
    session, user = Namespace(info={}, begin_nested=nested), Namespace(func={})
    evidence = await definition_answers.evidence(session, user, None, "解释合成调整的用途、条件和效果")
    assert len(evidence) == 80 and next(iter(evidence)) == "action:A-031"
    text = evidence["action:A-031"]
    assert "合成设备评分调整" in text and "obj.enabled == True" in text and "发送调整通知" in text
    assert "不证明已执行" in text and "未核验" in text
    assert "已配置执行策略：确认后执行" in text
    rows[1]["policy"] = {"mode": "suggest"}
    suggest = await definition_answers.evidence(session, user, None, "解释A-031")
    assert "已配置执行策略：仅提供建议" in suggest["action:A-031"]
    rows[1]["policy"] = {"mode": "confirm", "callers": ["人"]}
    human_only = await definition_answers.evidence(session, user, None, "解释A-031")
    assert "AI调用来源：不允许" in human_only["action:A-031"]
    rows[1]["policy"] = {"mode": "confirm"}
    for patch in ({"id": "OTHER"}, {"version": "v3"}, {"targetKind": "Other"}, {"status": "草稿"}):
        read_definition.return_value = {**definition, **patch, "desc": "SECRET_STALE"}
        result = await definition_answers.evidence(session, user, None, "解释A-031")
        assert "SECRET" not in str(result)
        assert "无法确认" in result["action:A-031"] or "不一致" in result["action:A-031"]
    read_definition.return_value = definition
    catalog["actions"] = [action("A-001"), action()]
    ambiguous = await definition_answers.evidence(session, user, None, "解释合成调整")
    assert not any(key.startswith("action:") for key in ambiguous)
    catalog["actions"] = [{**action(), "rowAccess": "none"}]
    hidden = await definition_answers.evidence(session, user, None, "解释A-031")
    assert not any(key.startswith("action:") for key in hidden)


@pytest.mark.asyncio
async def test_named_function_aliases_survive_evidence_limit_without_exposing_hidden_functions(monkeypatch):
    function = {
        "id": "FN-DQ", "name": "dq_nonnegative", "title": "数据质量：非负数值校验",
        "version": "v1", "runtimeMode": "local", "rowAccess": "scoped",
        "description": "检查输入是否非负", "inputs": [{"name": "value", "type": "float | None"}],
        "outputs": [{"name": "result", "type": "bool"}],
    }
    catalog = {
        "objects": [{"id": f"O{index}", "name": f"对象{index}"} for index in range(85)],
        "functions": [function],
    }
    monkeypatch.setattr(definition_answers, "capabilities", AsyncMock(return_value=catalog))
    monkeypatch.setattr(definition_answers, "StaticService", lambda *args: Namespace())
    session, user = Namespace(info={}, begin_nested=nested), Namespace(func={})
    for name in (function["id"], function["name"], function["title"],
                 function["name"] + "（" + function["title"] + "）"):
        result = await definition_answers.evidence(session, user, question="解释" + name)
        assert len(result) == 80 and next(iter(result)) == "functions:FN-DQ"
        assert "检查输入是否非负" in result["functions:FN-DQ"]
        assert "float | None" in result["functions:FN-DQ"]
    function["rowAccess"] = "none"
    hidden = await definition_answers.evidence(session, user, question="解释FN-DQ dq_nonnegative")
    assert not any(key.startswith("functions:") for key in hidden)

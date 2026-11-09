"""Focused regression definitions, with in-memory writers and no runtime execution."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.auto_ontology.assistant_contracts import clean_draft
from app.modules.auto_ontology.definition_edit import replacement_patch, rule_values
from app.modules.dynamic.rules_schemas import RuleDraftIn
from app.modules.functions.schemas import SaveIn


def test_annotation_contract_and_explicit_restore():
    body = RuleDraftIn.model_validate({"autoStage": {"enabled": False}, "desc": "", "level": "高"})
    assert body.desc == "" and body.level == "高"
    with pytest.raises(ValidationError):
        RuleDraftIn.model_validate({"autoStage": {"enabled": False}, "level": "critical"})
    assert rule_values({"desc": "原说明", "level": "低"})["desc"] == "原说明"
    assert rule_values({"desc": "原说明", "level": "低"})["level"] == "低"
    assert clean_draft("function", {"sampleOut": None}) == {"sampleOut": None}
    assert replacement_patch("function", {"inputDescriptions": [{"name": "x", "desc": "旧"}, {"name": "y", "desc": "保留"}]}, {"inputDescriptions": [{"name": "x", "desc": "新"}]}) == {"inputDescriptions": [{"name": "x", "desc": "新"}, {"name": "y", "desc": ""}]}
    assert clean_draft("function", {"inputDescriptions": [{"name": "password", "desc": "文本参数"}]}) == {"inputDescriptions": [{"name": "password", "desc": "文本参数"}]}
    for changes in ({"sampleIn": None}, {"inputDescriptions": None}, {"inputDescriptions": [{"name": "x", "desc": "a" * 8193}]}, {"inputDescriptions": [{"name": "x", "desc": "一"}, {"name": "x", "desc": "二"}]}):
        with pytest.raises(ValidationError):
            SaveIn.model_validate({"title": "计算", "code": "def calc(x: int) -> int:\n    return x", **changes})


@pytest.mark.asyncio
async def test_normal_function_writer_preserves_and_versions_annotations(monkeypatch):
    from app.modules.functions import service
    from app.modules.static import publish

    original = {
        "name": "calc", "title": "计算", "desc": "说明", "timeoutS": 5,
        "code": "def calc(x: int, y: int) -> int:\n    return x + y",
        "inputs": [{"name": "x", "type": "int", "desc": "原x"}, {"name": "y", "type": "int", "desc": "原y"}],
        "output": {"name": "result", "type": "int", "desc": "原输出"},
        "sampleIn": {"x": 1, "y": 2}, "sampleOut": 3, "lockVersion": 7,
        "runtimeMode": "local", "remote": None,
    }
    monkeypatch.setattr(service, "detail", AsyncMock(return_value=original))
    monkeypatch.setattr(service, "get_adapter", lambda _: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(service, "require_ontology_id", lambda _: 1)
    writer = SimpleNamespace(create=AsyncMock(return_value="CR-1"), put_items=AsyncMock(return_value={"lockVersion": 1}))
    monkeypatch.setattr(service, "CrWriteService", lambda _: writer)
    publisher = SimpleNamespace(publish=AsyncMock(return_value="v-next"))
    monkeypatch.setattr(publish, "PublishService", lambda _: publisher)
    session, user = object(), object()

    async def save(changes):
        result = await service.save(session, user, SaveIn.model_validate({
            "title": original["title"], "desc": original["desc"], "code": original["code"], "lockVersion": 7, **changes,
        }), "FN-001")
        assert result["ver"] == "v-next"
        return {row.key: row.after for row in writer.put_items.call_args.args[2].rows}

    unchanged = await save({})
    assert unchanged["sampleIn"] == original["sampleIn"] and unchanged["sampleOut"] == 3
    assert [row["desc"] for row in unchanged["inputs"]] == ["原x", "原y"]
    changed = await save({"inputDescriptions": [{"name": "x", "desc": "新x"}], "outputDescription": "", "sampleOut": None})
    assert [row["desc"] for row in changed["inputs"]] == ["新x", "原y"]
    assert changed["output"]["desc"] == "" and changed["sampleOut"] is None
    assert changed["sampleIn"] == original["sampleIn"]
    assert changed["_baseLockVersion"] == 7
    assert publisher.publish.call_count == 2
    removed = await save({"code": "def calc(x: int) -> int:\n    return x", "inputDescriptions": [{"name": "y", "desc": ""}]})
    assert [row["name"] for row in removed["inputs"]] == ["x"]
    sensitive_name = await save({"code": "def calc(x: int, y: int, password: str = '') -> int:\n    return x + y", "inputDescriptions": [{"name": "password", "desc": "文本参数"}]})
    assert sensitive_name["inputs"][-1]["desc"] == "文本参数"
    with pytest.raises(AppError, match="不存在的参数"):
        await save({"inputDescriptions": [{"name": "unknown", "desc": "说明"}]})

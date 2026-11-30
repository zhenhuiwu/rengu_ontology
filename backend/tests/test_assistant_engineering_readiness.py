"""Source regressions for the authoring-to-use handoff. Execution requires authorization."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.qa import discovery_answer, explore_api, ontology_readiness, resource_catalog
from app.modules.static.models import ObjectStatus


@pytest.mark.asyncio
async def test_exact_missing_primary_key_never_samples_unrelated_records(monkeypatch):
    sample = AsyncMock()
    monkeypatch.setattr(discovery_answer, "call", sample)
    for args in ({"filters": {"code": {"op": "eq", "value": "missing"}}},
                 {"objectIds": ["missing"], "kw": "label"}):
        assert await discovery_answer._maybe_zero_row_hints(
            None, None, None, None, {"objectType": "asset", **args},
            {"complete": True, "rows": [], "primaryKey": "code"}, {}, None, "", None,
        ) is None
    sample.assert_not_awaited()


def test_only_cited_answer_text_streams_after_metadata_and_secrets_are_withheld():
    records = [{"tool": "query_objects", "arguments": {}, "result": {"rows": []}}]
    graph = {"subgraph": None}
    start = '{"kind":"answer","basis":"data","evidence":[1],"tableFrom":1,"resetContext":false,"text":"'
    preview = discovery_answer._preview_text
    assert preview(start + "数据", records, graph) == "数据"
    assert preview(start + '数据\\n来自对象', records, graph) == "数据\n来自对象"
    assert preview(start.replace("[1]", "[2]") + "错误", records, graph) == ""
    assert preview('{"kind":"tools","calls":[{"arguments":{"text":"工具参数', records, graph) == ""
    assert preview('{"kind":"answer","text":"缺少证据', records, graph) == ""
    assert preview(start + "结果 rg_liv", records, graph) == "结果 "
    assert preview(start + "结果 rg_live_abc", records, graph) == ""
    assert preview(start + '结果","kind":"tool"}', records, graph) == ""


@pytest.mark.asyncio
async def test_streaming_reply_clears_failed_draft_and_returns_only_validated_answer():
    observed = []
    start = '{"kind":"answer","basis":"knowledge","evidence":[],"tableFrom":null,"resetContext":false,"text":"'

    async def publish(text):
        observed.append(text)

    class Model:
        attempts = 0

        async def generate_json_stream(self, prompt, *, on_content):
            self.attempts += 1
            if self.attempts == 1:
                await on_content(start + "旧草稿")
                return start + '旧草稿","evidence":[99]}'
            await on_content(start + "新")
            await on_content(start + "新答复")
            return start + '新答复"}'

    result = await discovery_answer.answer(
        SimpleNamespace(info={"assistant_text_delta": publish}), None, Model(),
        SimpleNamespace(func={}), "如何理解业务术语？",
    )
    assert observed == ["旧草稿", "", "新", "新答复"]
    assert result[1]["answer"]["text"] == "新答复"


def subject():
    props = [SimpleNamespace(api_name=name, is_pk=name == "id", is_sensitive=False,
                             visibility="normal", source_column=name) for name in ("id", "state")]
    return SimpleNamespace(code="Subject", ontology_id=731, display_name="主体", lock_version=2,
                           pk_property="id", properties=props, status=ObjectStatus.published)


@pytest.mark.asyncio
async def test_both_assistants_receive_same_engineering_gaps(monkeypatch):
    obj = subject()
    actor = SimpleNamespace(ontology_id=731, func={"object-types": "manage"})
    session = SimpleNamespace(scalar=AsyncMock(return_value=obj))
    monkeypatch.setattr(resource_catalog, "definition", AsyncMock(return_value={"properties": [{"api": "id"}, {"api": "state"}]}))
    binding = AsyncMock(return_value=(obj, None))
    monkeypatch.setattr(explore_api, "_bind", binding)
    ordinary = await ontology_readiness.inspect(session, actor, {"objectType": "Subject", "fields": ["state"]})
    authoring = await ontology_readiness.inspect(session, actor, {"objectType": "Subject", "fields": ["state"]}, authoring=True)
    assert ordinary["gaps"] == authoring["gaps"]
    assert ordinary["buildRequest"]["objectType"] == "Subject"
    assert not ordinary["dataRead"]
    assert ordinary["readiness"] == "needs_configuration"


@pytest.mark.asyncio
async def test_configured_binding_does_not_claim_data_was_observed(monkeypatch):
    obj = subject()
    actor = SimpleNamespace(ontology_id=731, func={"object-types": "manage"})
    session = SimpleNamespace(scalar=AsyncMock(return_value=obj))
    monkeypatch.setattr(explore_api, "_bind", AsyncMock(return_value=(obj, SimpleNamespace(out=["id", "state"]))))
    result = await ontology_readiness.inspect(session, actor, {"objectType": "Subject"}, authoring=True)
    assert result["readiness"] == "configured" and result["dataRead"] is False
    assert "query_objects" in result["next"]


@pytest.mark.asyncio
async def test_repeated_read_keeps_original_evidence_and_finishes(monkeypatch):
    request = {"kind": "tool", "name": "read_definition", "arguments": {"kind": "objects", "id": "Subject"}}
    final = {"kind": "answer", "basis": "definition", "text": "主体按唯一编号识别。", "evidence": [1]}
    generate = AsyncMock(side_effect=[json.dumps(request)] * 4 + [json.dumps(final)])
    monkeypatch.setattr(discovery_answer, "timed_generate_json", generate)
    monkeypatch.setattr(discovery_answer, "object_catalog_answer", AsyncMock(return_value=None))
    read = AsyncMock(return_value={"id": "Subject", "primaryKey": "id"})
    monkeypatch.setattr(resource_catalog, "read", read)
    result = await discovery_answer.answer(SimpleNamespace(info={}), None, None, SimpleNamespace(api_scopes=None), "怎样识别主体")
    answer = result[1]["answer"]
    assert answer["text"] == final["text"]
    assert len(answer["evidence"]) == 1 and answer["evidence"][0]["result"]["primaryKey"] == "id"
    read.assert_awaited_once()
    assert generate.await_count == 5


@pytest.mark.asyncio
async def test_uncooperative_model_returns_incomplete_evidence_instead_of_looping(monkeypatch):
    request = json.dumps({"kind": "tool", "name": "read_definition", "arguments": {"kind": "objects", "id": "Subject"}})
    generate = AsyncMock(return_value=request)
    monkeypatch.setattr(discovery_answer, "timed_generate_json", generate)
    monkeypatch.setattr(discovery_answer, "object_catalog_answer", AsyncMock(return_value=None))
    monkeypatch.setattr(resource_catalog, "read", AsyncMock(return_value={"id": "Subject"}))
    result = await discovery_answer.answer(SimpleNamespace(info={}), None, None, SimpleNamespace(api_scopes=None), "说明主体")
    assert result[1]["answer"]["unfinished"] is True
    assert result[1]["answer"]["completeness"]["complete"] is False
    assert generate.await_count == 5


@pytest.mark.asyncio
async def test_earlier_evidence_remains_paged_and_addressable():
    records = [{"tool": "query_objects", "arguments": {"page": i}, "result": {"rows": [{"id": i}]}} for i in range(23)]
    index = await discovery_answer.call(None, None, None, None, "read_result", {"offset": 20}, {"records": records}, None, "", None)
    assert [item["index"] for item in index["items"]] == [21, 22, 23]
    assert index["nextOffset"] is None


@pytest.mark.asyncio
async def test_invalid_readiness_input_returns_a_domain_error():
    from app.core.errors import AppError
    with pytest.raises(AppError) as error:
        await ontology_readiness.inspect(None, None, {"objectType": "", "fields": []})
    assert error.value.status_code == 422

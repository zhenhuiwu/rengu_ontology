"""Phase P1 unit & contract tests: Functions on Objects sandbox, Ontology SDK, AIP Logic, and Function-backed Actions."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.modules.functions import llm_runtime, runtime
from app.modules.functions.ontology_sdk import OntologySdk
from app.modules.integration.action_edits import _compile_function_edits


def test_python_sandbox_loops_comprehensions_helpers_and_stdlib():
    code = """
import math
from statistics import mean

def distance(p1: list[float], p2: list[float]) -> float:
    return math.hypot(p2[0] - p1[0], p2[1] - p1[1])

def analyze_nodes(points: list[list[float]], label: str = "阵位") -> dict[str, object]:
    if not points:
        return {"summary": f"{label}:空", "avgDist": 0.0, "tags": []}
    dists: list[float] = []
    for idx in range(len(points) - 1):
        d = round(distance(points[idx], points[idx + 1]), 3)
        dists.append(d)
    tags = [f"N{i + 1}" for i, _ in enumerate(points) if i < 10]
    avg_val = round(mean(dists), 3) if dists else 0.0
    return {"summary": label.strip() + f":{len(points)}", "avgDist": avg_val, "tags": tags}
"""
    out = runtime.run(code, "analyze_nodes", {"points": [[0.0, 0.0], [3.0, 4.0], [6.0, 8.0]]}, 5)
    assert out == {"summary": "阵位:3", "avgDist": 5.0, "tags": ["N1", "N2", "N3"]}


def test_python_sandbox_blocks_unsafe_imports_dunders_and_infinite_loops():
    with pytest.raises(AppError) as exc_import:
        runtime.validate_source("import os\ndef f(x: int) -> int:\n    return x\n", "f")
    assert exc_import.value.code == "FUNCTION_UNSUPPORTED"

    with pytest.raises(AppError) as exc_dunder:
        runtime.validate_source("def f(x: str) -> str:\n    return x.__class__.__name__\n", "f")
    assert exc_dunder.value.code == "FUNCTION_UNSUPPORTED"

    with pytest.raises(AppError) as exc_loop:
        runtime.run("def spin(n: int) -> int:\n    while True:\n        n += 1\n    return n\n", "spin", {"n": 0}, 1)
    assert exc_loop.value.code == "FUNCTION_LIMIT"


def test_ont_edit_builder_and_function_backed_action_compilation():
    code = """
def plan_dispatch(asset_id: str, ticket_title: str) -> dict[str, object]:
    return ont.edit.batch(
        ont.edit.modify("Asset", asset_id, {"status": "维修中"}, lock_version=2),
        ont.edit.create("WorkOrder", {"title": ticket_title, "priority": "高"}),
        ont.edit.link("asset_work_order", asset_id, "WO-001"),
    )
"""
    raw = runtime.run(code, "plan_dispatch", {"asset_id": "AST-9", "ticket_title": "水听器检修"}, 5)
    compiled = _compile_function_edits(raw, "*")
    assert len(compiled) == 3
    assert compiled[0][0]["op"] == "修改"
    assert compiled[0][1]["target"] == {"literalTarget": "AST-9"}
    assert compiled[0][1]["lockVersion"] == {"value": 2}
    assert compiled[1][0]["op"] == "新建"
    assert compiled[1][1]["values"] == {"title": {"value": "水听器检修"}, "priority": {"value": "高"}}
    assert compiled[2][0]["op"] == "关联"
    assert compiled[2][1] == {"from": {"literalTarget": "AST-9"}, "to": {"literalTarget": "WO-001"}}


@pytest.mark.asyncio
async def test_aip_logic_llm_function_validation_and_repair_retry():
    replies = [
        '{"severity": "INVALID_ENUM", "summary": "第一次输出枚举越界"}',
        '{"severity": "高", "summary": "主推进电机温升异常，建议立即停机排查"}',
    ]

    class StubLlm:
        def __init__(self) -> None:
            self.calls: list[list[dict[str, str]]] = []

        async def generate_json(self, messages: list[dict[str, str]]) -> str:
            self.calls.append(messages)
            return replies[len(self.calls) - 1]

    stub = StubLlm()
    fake_session = SimpleNamespace(info={"function_llm_client": stub})
    llm_spec = {
        "modelUsage": "qa",
        "temperature": 0.0,
        "systemPrompt": "你是装备故障分级助手",
        "inputSchema": {
            "type": "object",
            "properties": {"report": {"type": "string", "description": "故障描述"}},
            "required": ["report"],
            "additionalProperties": False,
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "severity": {"type": "string", "enum": ["高", "中", "低"], "description": "等级"},
                "summary": {"type": "string", "description": "摘要"},
            },
            "required": ["severity", "summary"],
            "additionalProperties": False,
        },
        "contextBindings": [],
    }
    inputs, output = llm_runtime.signature(llm_spec)
    assert inputs == [{"name": "report", "type": "str", "desc": "故障描述"}]
    assert output["type"] == "dict[str, Any]"

    result = await llm_runtime.invoke(
        session=fake_session,
        user=None,
        prompt_template="请分析以下报修单：{{report}}",
        llm_spec=llm_spec,
        inputs={"report": "主推进电机轴承温度达到 98℃，伴随异响"},
        timeout_s=10,
    )
    assert result == {"severity": "高", "summary": "主推进电机温升异常，建议立即停机排查"}
    assert len(stub.calls) == 2


def test_aip_logic_rejects_embedded_credentials():
    spec = {
        "modelUsage": "qa",
        "temperature": 0,
        "systemPrompt": "Authorization: Bearer sk-1234567890abcdef",
        "inputSchema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        "outputSchema": {"type": "string"},
        "contextBindings": [],
    }
    with pytest.raises(AppError) as exc:
        llm_runtime.validate_llm_spec(spec, "分析")
    assert exc.value.code == "FUNCTION_LLM_INVALID"
    assert isinstance(OntologySdk().edit.delete("Asset", "A1"), dict)

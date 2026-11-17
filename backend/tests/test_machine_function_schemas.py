"""Machine tool schemas use the same JSON types as local execution, without services."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.machine.tools import function_tools, py_schema


@pytest.mark.parametrize(
    "annotation,value",
    [
        ("int | None", None),
        ("typing.List[int]", [1]),
        ("dict[str, int]", {"count": 1}),
        ("Literal[1]", 1),
    ],
)
def test_python_tool_schema_matches_execution_contract(annotation, value):
    from app.contracts.functions import typed

    schema = py_schema(annotation)
    assert schema, "supported annotations cannot silently advertise an unrestricted input"
    typed(value, annotation)
    if "List" in annotation:
        assert schema["items"] == {"type": "integer"}
    if annotation.startswith("dict"):
        assert schema["additionalProperties"] == {"type": "integer"}


def test_unknown_python_type_is_not_an_unrestricted_schema():
    with pytest.raises(AppError) as error:
        py_schema("list[Unknown]")
    assert error.value.code == "FUNCTION_TYPE_UNSUPPORTED"


def test_unavailable_function_does_not_hide_other_tools():
    function = {
        "id": "FN-OK",
        "name": "identity",
        "title": "Identity",
        "description": "",
        "version": "v1",
        "inputs": [{"name": "value", "type": "int", "required": True}],
    }
    unsupported = {
        **function,
        "id": "FN-OLD",
        "name": "old_identity",
        "inputs": [{"name": "value", "type": "LegacyObject"}],
        "machine": {"unavailable": {"code": "FUNCTION_TYPE_UNSUPPORTED"}},
    }
    assert [tool["binding"]["id"] for tool in function_tools([unsupported, function], set())] == ["FN-OK"]
    assert [
        tool["binding"]["id"]
        for tool in function_tools(
            [
                {**unsupported, "machine": {}},
                function,
            ],
            set(),
        )
    ] == ["FN-OK"]


def test_explicit_input_schema_is_authoritative():
    schema = {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
        "additionalProperties": False,
    }
    function = {
        "id": "FN-REMOTE",
        "name": "remote_identity",
        "title": "Remote",
        "description": "",
        "version": "v1",
        "runtimeMode": "remote_http",
        "inputSchema": schema,
        "inputs": [{"name": "value", "type": "ExternalMetadataName"}],
    }
    tool = function_tools([function], set())[0]
    assert tool["schema"]["properties"]["input"] == schema
    assert tool["schema"]["required"] == ["input", "version"]


@pytest.mark.parametrize("snapshot_timeout", [None, "5", 0, 121])
async def test_incomplete_published_snapshot_does_not_advertise_invocation(snapshot_timeout):
    from app.modules.static.capabilities import _functions

    fn = SimpleNamespace(
        id=1, code="FN-OLD", name="identity", title="Identity", runtime="python", description=""
    )
    version = SimpleNamespace(
        function_id=1,
        ver="v1",
        snapshot={
            "name": "identity",
            "code": "def identity(value: int) -> int: return value",
            "timeoutS": snapshot_timeout,
        },
    )
    rows = iter(([fn], [version], []))
    catalog = await _functions(SimpleNamespace(scalars=AsyncMock(side_effect=lambda _: next(rows))))
    assert catalog[0]["machine"]["unavailable"]["code"] == "FUNCTION_VERSION_UNAVAILABLE"
    assert "invoke" not in catalog[0]["machine"]

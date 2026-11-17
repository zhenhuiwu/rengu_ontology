"""Capability-derived client contracts. Retained regression, no live services."""

from types import SimpleNamespace

import pytest

from app.modules.delivery.sdk import generate
from app.modules.machine.tools import function_tools
from app.modules.static.capabilities import _functions


@pytest.mark.asyncio
async def test_local_required_inputs_use_published_defaults():
    fn = SimpleNamespace(id=1, code="FN-001", name="label", title="Label", runtime="python", description="")
    version = SimpleNamespace(function_id=1, ver="v1.0.0", snapshot={
        "name": "label", "timeoutS": 5,
        "code": "def label(value: int, prefix: str = 'device') -> str:\n    return prefix\n",
    })
    fields = [SimpleNamespace(function_id=1, direction="in", name=name, type=kind, obj_type=None, desc="")
              for name, kind in (("value", "int"), ("prefix", "str"))]

    class Session:
        def __init__(self):
            self.rows = iter(([fn], [version], fields))

        async def scalars(self, _):
            return next(self.rows)

    catalog = await _functions(Session())
    assert [p["required"] for p in catalog[0]["inputs"]] == [True, False]
    sdk = generate({"functions": catalog})
    assert '"value": number' in sdk
    assert '"prefix"?: string' in sdk
    assert '"value"?: number' not in sdk
    tool = function_tools(catalog, set())[0]
    assert tool["schema"]["properties"]["input"]["required"] == ["value"]


def test_collection_result_is_discriminated_by_actual_object_type():
    sdk = generate({"objects": [
        {"id": "Device", "properties": [{"api": "temperature", "type": "number"}]},
        {"id": "Team", "properties": [{"api": "teamName", "type": "string"}]},
    ]})
    assert "objectType: K" in sdk
    assert "collection(id: string, query: CollectionQuery" in sdk
    assert "Promise<CollectionPage>" in sdk
    assert "collection<K extends ObjectKind>" not in sdk

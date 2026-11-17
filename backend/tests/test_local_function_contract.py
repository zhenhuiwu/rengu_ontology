"""Local machine contracts without database, invocation logging, or external calls."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.contracts import functions as contract
from app.core.errors import AppError
from app.modules.functions import executor
from app.modules.functions.schemas import TestIn as FunctionInput
from app.modules.machine import router as machine
from app.modules.static.capabilities import _functions


@pytest.mark.parametrize(
    ("annotation", "value", "schema"),
    [
        ("int", 3, {"type": "integer"}),
        ("float", 3, {"type": "number"}),
        ("int | None", None, {"anyOf": [{"type": "integer"}, {"type": "null"}]}),
        ("typing.Optional[int]", None, {"anyOf": [{"type": "integer"}, {"type": "null"}]}),
        ("List[int]", [3], {"type": "array", "items": {"type": "integer"}}),
        ("typing.Dict[str, int]", {"n": 3}, {"type": "object", "additionalProperties": {"type": "integer"}}),
        ("Literal['red', 'blue']", "red", {"enum": ["red", "blue"]}),
        ("typing.Literal[-1, True, None]", -1, {"enum": [-1, True, None]}),
        ("Any", {"n": [None, True]}, {}),
    ],
)
def test_annotation_schema_and_validation_share_contract(annotation, value, schema):
    assert contract.annotation_schema(annotation) == schema
    contract.typed(value, annotation)


@pytest.mark.parametrize(
    ("annotation", "value"),
    [
        ("int", "3"),
        ("int", True),
        ("bool", 1),
        ("list[int]", ["3"]),
        ("dict[str, list[int]]", {"n": [False]}),
        ("Literal[1]", True),
        ("Literal['red']", "blue"),
    ],
)
def test_declared_types_never_coerce(annotation, value):
    with pytest.raises(AppError) as error:
        contract.typed(value, annotation)
    assert error.value.code == "FUNCTION_TYPE_INVALID"


@pytest.mark.parametrize(
    ("annotation", "value"),
    [
        ("Inventory", {}),
        ("Decimal", 1),
        ("decimal.Decimal", 1),
        ("list[Unknown]", []),
        ("int | Unknown", 1),
        ("dict[str, Unknown]", {}),
        ("typing.int", 1),
        ("__import__('os')", None),
    ],
)
def test_unknown_types_are_rejected_even_when_values_do_not_visit_them(annotation, value):
    with pytest.raises(AppError) as error:
        contract.typed(value, annotation)
    assert error.value.code == "FUNCTION_TYPE_UNSUPPORTED"


@pytest.mark.parametrize(
    ("source", "inputs", "expected"),
    [
        ("def identity(value: int | None) -> int | None: return value", {"value": None}, None),
        ("def identity(value: int = 3) -> int: return value", {}, 3),
        ("def identity(value): return value", {"value": "legacy"}, "legacy"),
    ],
)
async def test_strict_execution_preserves_nullable_defaults_and_unannotated_values(source, inputs, expected):
    snapshot = {"code": source, "name": "identity", "timeoutS": 5}
    assert (
        await executor._invoke_snapshot(
            snapshot, inputs, ontology_id=7, code="FN-offline", version="v1.0.0", strict_local=True
        )
        == expected
    )


@pytest.mark.parametrize(
    ("source", "inputs", "code"),
    [
        ("def identity(value: int = 'legacy') -> Any: return value", {}, "FUNCTION_TYPE_INVALID"),
        ("def identity(value: int | None) -> Any: return value", {}, "FUNCTION_INPUT_INVALID"),
        ("def identity(value: int) -> int: return 'wrong'", {"value": 1}, "FUNCTION_TYPE_INVALID"),
        ("def identity(value: int) -> Unknown: return value", {"value": 1}, "FUNCTION_TYPE_UNSUPPORTED"),
        ("def identity(value: int) -> Unknown: return 1 / 0", {"value": 1}, "FUNCTION_TYPE_UNSUPPORTED"),
    ],
)
async def test_strict_execution_checks_effective_inputs_and_output(source, inputs, code):
    snapshot = {"code": source, "name": "identity", "timeoutS": 5}
    with pytest.raises(AppError) as error:
        await executor._invoke_snapshot(
            snapshot, inputs, ontology_id=7, code="FN-offline", version="v1.0.0", strict_local=True
        )
    assert error.value.code == code


async def test_default_execution_retains_legacy_annotation_policy():
    snapshot = {"code": "def identity(value: int) -> int: return value", "name": "identity", "timeoutS": 5}
    assert (
        await executor._invoke_snapshot(
            snapshot, {"value": "legacy"}, ontology_id=7, code="FN-offline", version="v1.0.0"
        )
        == "legacy"
    )


@pytest.mark.parametrize("version", [None, "v1.0.0"])
@pytest.mark.parametrize("value", [3, "3"])
async def test_machine_always_uses_strict_published_snapshot(monkeypatch, version, value):
    snapshot = {"code": "def identity(value: int) -> int: return value", "name": "identity", "timeoutS": 5}
    mutable = {**snapshot, "version": "v2.0.0", "code": "def identity(value: int) -> int: return 'mutable'"}
    selected = AsyncMock(return_value=snapshot)
    monkeypatch.setattr(contract, "version_snapshot", selected)
    monkeypatch.setattr(contract, "require_ontology_id", lambda _: 7)
    monkeypatch.setattr(machine.service, "detail", AsyncMock(return_value=mutable))

    async def invoke(saved, inputs, **options):
        return await executor._invoke_snapshot(
            saved,
            inputs,
            **{key: options.get(key, False) for key in ("ontology_id", "code", "version", "strict_local")},
        )

    invoke_saved = AsyncMock(side_effect=invoke)
    monkeypatch.setattr(contract, "invoke_snapshot", invoke_saved)
    monkeypatch.setattr(executor, "invoke_snapshot", invoke_saved)
    monkeypatch.setattr(executor, "authorize", AsyncMock())
    monkeypatch.setattr("app.common.ontology.require_ontology_id", lambda _: 7)
    session, user = SimpleNamespace(info={}, scalar=AsyncMock(return_value="published")), object()
    body = FunctionInput(input={"value": value}, version=version)
    if isinstance(value, str):
        with pytest.raises(AppError) as error:
            await machine.function_invoke("FN-offline", body, session, user)
        assert error.value.code == "FUNCTION_TYPE_INVALID"
    else:
        result = await machine.function_invoke("FN-offline", body, session, user)
        assert result["output"] == 3 and result["version"] == (version or "v2.0.0")
    selected.assert_awaited_once_with(session, user, "FN-offline", version or "v2.0.0")
    assert invoke_saved.await_args.kwargs["strict_local"] is True


async def test_catalog_publishes_source_contract_and_isolates_unsupported_definition():
    functions = [
        SimpleNamespace(id=i, code=f"FN-{i}", name=name, title=name, runtime="python", description="")
        for i, name in ((1, "label"), (2, "unsupported"))
    ]
    versions = [
        SimpleNamespace(
            function_id=1,
            ver="v1.0.0",
            snapshot={
                "name": "label",
                "timeoutS": 5,
                "code": "def label(value: int | None, prefix: str = 'device') -> str: return prefix",
            },
        ),
        SimpleNamespace(
            function_id=2,
            ver="v1.0.0",
            snapshot={
                "name": "unsupported",
                "timeoutS": 5,
                "code": "def unsupported(value: Inventory) -> int: return 1",
            },
        ),
    ]
    fields = [
        SimpleNamespace(function_id=1, direction="in", name=name, type=kind, obj_type=None, desc=desc)
        for name, kind, desc in (("value", "int | None", "编号"), ("prefix", "str", "前缀"))
    ]
    rows = iter((functions, versions, fields))
    catalog = await _functions(SimpleNamespace(scalars=AsyncMock(side_effect=lambda _: next(rows))))
    valid, invalid = catalog
    schema = valid["inputSchema"]
    assert schema["required"] == ["value"] and schema["additionalProperties"] is False
    assert schema["properties"]["value"] == {
        "anyOf": [{"type": "integer"}, {"type": "null"}],
        "description": "编号",
    }
    assert valid["outputSchema"] == {"type": "string"}
    assert "default" not in schema["properties"]["prefix"]
    assert (
        invalid["id"] == "FN-2" and invalid["machine"]["unavailable"]["code"] == "FUNCTION_TYPE_UNSUPPORTED"
    )
    assert "invoke" not in invalid["machine"]

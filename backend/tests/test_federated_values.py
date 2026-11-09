"""Mocked empty-value probes; no real sources, databases or application startup."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import sqlglot
from sqlglot import exp

from app.core.errors import AppError, Forbidden
from app.modules.qa import federated_values as module


def catalog():
    return {"objects": {"Device": {"id": "Device", "table": "devices", "source": {
        "sourceType": "PostgreSQL", "objectType": "Device", "objectName": "设备"}, "fields": {
            "id": {"pk": True, "type": "string"}, "region": {"pk": False, "type": "string"},
            "status": {"pk": False, "type": "enum"}, "kind": {"pk": False, "type": "string"},
            "score": {"pk": False, "type": "integer"}}}}}


def command(sql="SELECT id, region FROM devices WHERE region = 'A'"):
    return {"id": "base", "object": "Device", "sql": sql, "navigation": None, "latest": None}


def result(values):
    return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: values))


def test_only_true_empty_read_candidates_are_evidence_not_automatic_rewrites(monkeypatch):
    reader = AsyncMock(return_value=result(["A区"]))
    monkeypatch.setattr(module, "run_guarded", reader)
    session, conn = SimpleNamespace(info={"ontology_id": 8}), object()
    user = SimpleNamespace(ontology_id=8)
    original = command()
    output = asyncio.run(module.probe_empty_values(session, conn, user, catalog(), original))
    assert output[0]["field"] == "region" and output[0]["queryValue"] == "A"
    assert output[0]["values"] == ["A区"] and output[0]["complete"] is True
    assert output[0]["source"]["objectName"] == "设备" and output[0]["readAt"]
    assert original == command()
    args = reader.await_args
    assert args.args[0] is conn and args.args[2] is user and args.kwargs["session"] is session
    tree = sqlglot.parse_one(args.args[1], read="postgres")
    assert tree.find(exp.Table).name == "devices"
    assert tree.find(exp.ILike).expression.this == "%A%"
    assert tree.find(exp.Escape).expression.this == "\\"
    assert tree.args["limit"].expression.this == "51"
    assert tree.args.get("group") and tree.args.get("order")


@pytest.mark.parametrize("value", ["A_%\\' OR 1=1--", "x'; SELECT other FROM secret; --"])
def test_literal_wildcards_quotes_and_backslashes_stay_escaped_ast_data(value):
    tree = sqlglot.parse_one(module._probe_sql("devices", "region", value), read="postgres")
    expected = "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    assert tree.find(exp.ILike).expression.this == expected
    assert len(list(tree.find_all(exp.Table))) == 1
    assert tree.find(exp.Table).name == "devices"


def test_only_top_level_and_authorized_non_pk_text_equalities_are_probed():
    _, fields = module._candidates(catalog(), command("SELECT id FROM devices d WHERE d.id = 'known' "
        "AND score = 4 AND hidden = 'x' AND (region = 'A' OR status = 'ready') AND kind = 'ship'"))
    assert fields == [("kind", "ship")]
    _, fields = module._candidates(catalog(), command("SELECT id FROM devices WHERE region = 'A' AND status = 'ready' AND kind = 'ship'"))
    assert fields == [("region", "A"), ("status", "ready")]
    assert module._candidates(catalog(), command("SELECT id FROM other WHERE region = 'A'"))[1] == []
    assert module._candidates(catalog(), command("SELECT ID FROM DEVICES WHERE REGION = 'A'"))[1] == [("region", "A")]


@pytest.mark.parametrize("values", [[], ["A"], ["A", "A区"]])
def test_no_candidate_without_replacement_evidence(monkeypatch, values):
    monkeypatch.setattr(module, "run_guarded", AsyncMock(return_value=result(values)))
    output = asyncio.run(module.probe_empty_values(SimpleNamespace(info={"ontology_id": 8}), None,
        SimpleNamespace(ontology_id=8), catalog(), command()))
    assert output == []


def test_candidate_limit_is_explicit_and_real_reads_consume_shared_budget(monkeypatch):
    reader = AsyncMock(return_value=result([f"A{i}" for i in range(51)]))
    monkeypatch.setattr(module, "run_guarded", reader)
    budget = Mock()
    session, user = SimpleNamespace(info={"ontology_id": 8}), SimpleNamespace(ontology_id=8)
    request = command("SELECT id FROM devices WHERE region = 'A' AND status = 'r'")
    output = asyncio.run(module.probe_empty_values(session, None, user, catalog(), request, on_read=budget, max_reads=1))
    assert len(output) == 1 and len(output[0]["values"]) == 50 and output[0]["complete"] is False
    assert reader.await_count == 1 and budget.call_count == 1
    assert asyncio.run(module.probe_empty_values(session, None, user, catalog(), request, on_read=budget, max_reads=0)) == []
    assert reader.await_count == 1


@pytest.mark.parametrize("error", [Forbidden("denied", code="GOVERNANCE_DENIED"),
                                  AppError("unsupported", code="ES_QUERY_UNSUPPORTED", status_code=422)])
def test_permissions_and_unsupported_scalar_mapping_do_not_offer_candidates(monkeypatch, error):
    monkeypatch.setattr(module, "run_guarded", AsyncMock(side_effect=error))
    assert asyncio.run(module.probe_empty_values(SimpleNamespace(info={"ontology_id": 8}), None,
        SimpleNamespace(ontology_id=8), catalog(), command())) == []


@pytest.mark.parametrize("error", [AppError("timeout", code="ES_QUERY_TIMEOUT", status_code=504), RuntimeError("offline connection failure")])
def test_source_failures_are_not_hidden_as_no_candidates(monkeypatch, error):
    monkeypatch.setattr(module, "run_guarded", AsyncMock(side_effect=error))
    with pytest.raises(type(error)):
        asyncio.run(module.probe_empty_values(SimpleNamespace(info={"ontology_id": 8}), None,
            SimpleNamespace(ontology_id=8), catalog(), command()))

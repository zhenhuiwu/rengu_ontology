"""Unexecuted regression for ACT-20261105-0022's SQLAlchemy keys/list failure."""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table

from app.modules.integration import source_database as database


@pytest.mark.parametrize("current_score,expected", [(40, "SUCCESS"), (29, "FAILED")])
def test_source_operation_accepts_real_column_collection_and_preserves_guard(
    current_score, expected, monkeypatch
):
    target = Table(
        "device",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("name", String(64)),
        Column("score", Integer),
    )
    receipt = Table(
        "receipt",
        MetaData(),
        Column("receipt_id", String, primary_key=True),
        *[Column(name, String) for name in ("run_id", "request_hash", "outcome", "result_code", "reason")],
    )
    monkeypatch.setattr(
        database, "Table", lambda name, *args, **kwargs: receipt if name == "receipt" else target
    )
    plan = database.Plan(
        {},
        "达梦 DM8",
        "business",
        "device",
        "id",
        "receipt",
        "receipt-1",
        "hash-1",
        "ACT-regression",
        "2",
        {"name": "checked"},
        "database://fixture",
        lifecycle={
            "field": "name",
            "states": [{"key": "baseline", "kind": "初始"}, {"key": "checked", "kind": "中间"}],
            "transitions": [
                {
                    "from": "baseline",
                    "to": "checked",
                    "trigger": "动作",
                    "actionId": "change_name",
                    "guard": json.dumps({"v": 1, "all": [{"field": "score", "op": "gte", "value": 30}]}),
                    "effect": json.dumps({"v": 1, "set": {"score": {"value": 42}}}),
                }
            ],
        },
        lifecycle_columns={"name": "name", "score": "score"},
        lifecycle_write_columns=frozenset({"name", "score"}),
        action_code="change_name",
    )
    inserts, updates = [], []

    def execute(statement):
        if getattr(statement, "is_insert", False):
            inserts.append(statement.compile().params)
            return SimpleNamespace(rowcount=1)
        if getattr(statement, "is_update", False):
            updates.append(statement.compile().params)
            return SimpleNamespace(rowcount=1)
        if statement.get_final_froms()[0] is receipt:
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: None))
        return SimpleNamespace(mappings=lambda: [{"id": 2, "name": "baseline", "score": current_score}])

    connection = SimpleNamespace(dialect=SimpleNamespace(name="dm"), execute=execute)
    result = database.operation(connection, plan)
    assert result["outcome"] == expected and inserts[0]["outcome"] == expected
    if expected == "SUCCESS":
        assert len(updates) == 1
        assert updates[0]["name"] == "checked" and updates[0]["score"] == 42
        assert updates[0]["name_1"] == "baseline", "the update still compares the locked original state"
        assert plan.lifecycle_observation["before"]["score"] == 40
    else:
        assert not updates and result["result_code"] == "LIFECYCLE_GUARD_FAILED"

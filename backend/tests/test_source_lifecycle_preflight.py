"""Unexecuted ACT27 regressions: source grant mapping -> governed mirror -> shared lifecycle guard."""

import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table

from app.core.errors import AppError
from app.modules.integration import source_database as database


def fixture(monkeypatch, target="checked", *, score=40, trigger="change_name"):
    from app.common import object_identity
    from app.modules.dynamic import lifecycle_runtime
    from app.modules.governance import policy, source_write
    from app.modules.integration import action_edits
    from app.modules.data import object_composition

    props = [NS(api_name=api, source_column=source, is_sensitive=False, visibility="public", transform="")
             for api, source in [("name", "source_name"), ("score", "source_score")]]
    obj = NS(code="Device", properties=props)
    grant = NS(actions={"change_name": {"version": "v1", "fields": {
        "source_name": "target_name", "source_score": "score",
    }}}, write_columns=["source_name", "source_score"])
    system = NS(endpoint="database://source")
    monkeypatch.setattr(source_write, "bindings", AsyncMock(return_value=[(system, grant, NS(), obj)]))
    monkeypatch.setattr(source_write, "mapped_properties", lambda *_: ({"write-resource"}, {"key-resource"}))
    monkeypatch.setattr(policy, "enforce", AsyncMock())
    monkeypatch.setattr(database, "require_ontology_id", lambda _: 8)
    monkeypatch.setattr(database, "native_writable_columns", AsyncMock(return_value=set(grant.write_columns)))
    monkeypatch.setattr(object_composition, "composed_readonly_columns", AsyncMock(return_value=set()))
    plan = {"field": "name", "transitions": [{"from": "baseline", "to": "checked", "trigger": "动作",
        "actionId": trigger, "guard": json.dumps({"v": 1, "all": [{"field": "score", "op": "gte", "value": 30}]}),
        "effect": json.dumps({"v": 1, "set": {"score": {"value": 42}}})}]}
    monkeypatch.setattr(lifecycle_runtime, "lifecycle_plan", AsyncMock(return_value=plan))
    mirror = Table("mirror", MetaData(), Column("mirror_name", String), Column("mirror_score", Integer))
    monkeypatch.setattr(object_identity, "property_column", lambda p, _g: mirror.c[f"mirror_{p.api_name}"])
    monkeypatch.setattr(action_edits, "object_binding", AsyncMock(return_value=(obj, NS())))
    read = AsyncMock(return_value={"mirror_name": "baseline", "mirror_score": score})
    monkeypatch.setattr(action_edits, "existing_row", read)
    perform = AsyncMock(side_effect=AssertionError("preflight must never connect to source"))
    monkeypatch.setattr(database, "perform", perform)
    run = NS(obj_kind="Device", obj_id="2", type_version="v1", action_type_code="change_name",
             params={"target_name": target, "score": 42})
    definition = {"id": "change_name", "version": "v1", "sysId": "EXT-source"}
    return NS(), run, definition, read, perform


@pytest.mark.parametrize("target,score,trigger,code", [
    ("fixture-invalid-state", 40, "change_name", "LIFECYCLE_TRANSITION_DENIED"),
    ("checked", 29, "change_name", "LIFECYCLE_GUARD_FAILED"),
    ("checked", 40, "different_action", "LIFECYCLE_TRANSITION_DENIED"),
])
async def test_dry_run_rejects_determinable_source_transition_before_stage(monkeypatch, target, score, trigger, code):
    session, run, definition, read, perform = fixture(monkeypatch, target, score=score, trigger=trigger)
    with pytest.raises(AppError) as exc:
        await database.preflight_lifecycle(session, NS(), run, definition)
    assert exc.value.code == code
    assert read.await_args.kwargs == {"lock": False}
    perform.assert_not_awaited()


async def test_valid_non_status_transition_uses_independent_parameter_and_mirror_columns(monkeypatch):
    session, run, definition, read, perform = fixture(monkeypatch)
    await database.preflight_lifecycle(session, NS(), run, definition)
    read.assert_awaited_once()
    perform.assert_not_awaited()


async def test_non_state_write_does_not_require_guard_evaluation_or_mirror_read(monkeypatch):
    session, run, definition, read, perform = fixture(monkeypatch)
    from app.modules.governance import source_write

    grant = (await source_write.bindings(session))[0][1]
    grant.actions["change_name"]["fields"] = {"source_score": "score"}
    await database.preflight_lifecycle(session, NS(), run, definition)
    read.assert_not_awaited()
    perform.assert_not_awaited()


async def test_missing_public_mirror_field_fails_closed(monkeypatch):
    session, run, definition, read, perform = fixture(monkeypatch)
    from app.common import object_identity

    monkeypatch.setattr(object_identity, "property_column", lambda *_: None)
    with pytest.raises(AppError) as exc:
        await database.preflight_lifecycle(session, NS(), run, definition)
    assert exc.value.code == "LIFECYCLE_MIRROR_UNAVAILABLE"
    read.assert_not_awaited()
    perform.assert_not_awaited()

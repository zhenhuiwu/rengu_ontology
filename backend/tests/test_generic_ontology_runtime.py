"""Generic-runtime regression source. Execution requires explicit user authorization."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.common.ontology import parse_ontology_id, uses_unscoped_identity
from app.core.config import get_settings
from app.core.errors import AppError, Forbidden
from app.modules.data import quality
from app.modules.integration.action_edits import writable_columns
from app.modules.qa import goal_events, goal_reads, goal_runtime, goal_tools, resource_catalog
from app.modules.qa.goal_contracts import DECISION, ProfileInput, discovery_schema
from app.modules.static.explorer import default_flags, snapshot_flags


def test_profile_accepts_ontology_defined_domains():
    assert ProfileInput().domain == "ontology"
    assert ProfileInput(domain="自定义领域").domain == "自定义领域"
    with pytest.raises(ValidationError):
        ProfileInput(domain="x" * 33)


def test_generic_discovery_omits_application_contracts():
    tools = goal_tools.specs()
    names = {item["name"] for item in tools}
    assert {"query_metric", "invoke_function", "execute_action", "start_automation"} <= names
    assert not {"read_office", "office_operation"} & names
    assert "office_operation" not in json.dumps(tools)
    assert "office_ticket" not in json.dumps(discovery_schema(DECISION.json_schema(by_alias=True)))
    assert "office_operation" not in json.dumps(discovery_schema(DECISION.json_schema(by_alias=True)))
    assert "office_operation" in json.dumps(goal_tools.specs(legacy_office=True))


def test_legacy_decoder_is_selected_by_saved_contract():
    published = {"legacyOffice": False, "scope": [{"objectType": "office.asset", "objectIds": ["A"]}]}
    goal_tools.check_task_tool(published, "execute_action", {"id": "configured-action"})
    with pytest.raises(Forbidden):
        goal_tools.check_task_tool(published, "inspect_operation", {"tool": "office_operation"})
    assert not goal_runtime.uses_legacy_office(published)
    assert goal_runtime.uses_legacy_office({"legacyOffice": True})
    assert goal_runtime.uses_legacy_office({"officeTargets": {}, "scope": published["scope"]})
    assert goal_runtime.uses_legacy_office({"officeTargets": {}, "scope": []})


@pytest.mark.asyncio
async def test_new_goals_use_published_object_definitions_even_for_legacy_names(monkeypatch):
    monkeypatch.setattr(goal_runtime, "profile", AsyncMock(return_value=SimpleNamespace(domain="任意领域")))
    read_definition = AsyncMock(return_value={"primaryKey": "identity", "identityVersion": "v1"})
    monkeypatch.setattr(resource_catalog, "definition", read_definition)
    monkeypatch.setattr(goal_reads, "collection_counts", AsyncMock(return_value={"total": 1}))
    actor = SimpleNamespace(func={}, attrs={}, ontology_role="owner", row_filters={"office.asset": None})
    value = await goal_runtime.prepare(None, actor, {
        "goal": "核对所选对象", "scope": [{"objectType": "office.asset", "objectIds": ["A"]}],
    })
    assert value["legacyOffice"] is False
    assert "officeTargets" not in value
    assert value["dependencies"]["objects:office.asset"]["fields"] == ["identity"]
    read_definition.assert_awaited_once_with(None, actor, "objects", "office.asset")


@pytest.mark.asyncio
async def test_published_events_read_their_configured_object_source(monkeypatch):
    monkeypatch.setattr(resource_catalog, "definition", AsyncMock(return_value={"properties": [{"api": "id", "pk": True}]}))
    read = AsyncMock(return_value={"rows": [{"id": "A"}]})
    monkeypatch.setattr(goal_reads, "objects", read)
    event = {"source": "events", "type": "configured-event", "objectType": "office.asset", "objectId": "A"}
    assert await goal_events.current_object(None, None, event) == {"id": "A"}
    assert read.await_args.args[2]["objectType"] == "office.asset"


def test_display_defaults_are_independent_of_workspace_number():
    prop = {"api": "state", "type": "enum", "listed": True, "order": 7}
    assert default_flags("任意类型", prop, 1) == default_flags("任意类型", prop, 731)
    assert snapshot_flags("任意类型", prop, 3, 1) == snapshot_flags("任意类型", prop, 3, 731)
    assert snapshot_flags("任意类型", prop, 3, 731)["seq"] == 7


def test_runtime_scope_requires_explicit_selection():
    assert parse_ontology_id("731") == 731
    for raw in (None, "", "0", "-1", "invalid"):
        with pytest.raises(AppError):
            parse_ontology_id(raw)


def test_legacy_identity_format_is_explicitly_configured(monkeypatch):
    monkeypatch.setattr(get_settings(), "legacy_unscoped_ontology_ids", frozenset({731}))
    assert uses_unscoped_identity(731)
    assert not uses_unscoped_identity(1)
    monkeypatch.setattr(get_settings(), "legacy_unscoped_ontology_ids", frozenset())
    assert not uses_unscoped_identity(731)


def test_local_writes_follow_property_metadata_and_explicit_binding():
    properties = [SimpleNamespace(api_name=name, source_column=name, backing_column=None,
        is_pk=name == "id", is_sensitive=name == "private", visibility="normal", transform=None)
        for name in ("id", "state", "private", "created_at")]
    obj = SimpleNamespace(pk_property="id", properties=properties)
    binding = SimpleNamespace(write_columns=None, source_sql=None, storage_kind="local",
                              columns={prop.api_name: SimpleNamespace(name=prop.api_name) for prop in properties})
    assert writable_columns(obj, binding) == frozenset({"state"})
    binding.write_columns = frozenset()
    assert not writable_columns(obj, binding)
    binding.write_columns = None
    binding.storage_kind = "mirror"
    assert not writable_columns(obj, binding)


@pytest.mark.asyncio
async def test_quality_does_not_infer_a_business_field_from_a_type_name():
    with pytest.raises(AppError) as error:
        await quality.evaluate(None, None, "order", "空值率", 0)
    assert error.value.code == "QUALITY_NOT_CONFIGURED"

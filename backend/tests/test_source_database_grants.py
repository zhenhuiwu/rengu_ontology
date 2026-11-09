"""Unexecuted regressions for additive fixed grants and unchanged source identities."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.core.errors import AppError
from app.modules.data.models import DsType
from app.modules.integration import source_database as database
from app.modules.static.models import ObjectStatus


def configuration(*, action_code="change_name", password=None):
    source = SimpleNamespace(
        code="DS-fixture",
        name="source",
        type=DsType.mysql,
        username="reader",
        host="source.invalid",
        port=3306,
        database="fixture",
        ssl=False,
    )
    obj = SimpleNamespace(
        code="Fixture",
        status=ObjectStatus.published,
        datasource_name=source.code,
        source_table="business.device",
    )
    primary = SimpleNamespace(source_column="id", is_sensitive=False, visibility="normal", transform="")
    system = SimpleNamespace(id=1, endpoint=f"database://{source.code}")
    action = SimpleNamespace(
        code=action_code,
        version="v2",
        retired_release_id=None,
        target_kind=obj.code,
        sys_id=1,
        params=[SimpleNamespace(api="desired_name"), SimpleNamespace(api="desired_score")],
    )
    row = SimpleNamespace(
        lock_version=5,
        datasource_code=source.code,
        source_signature=database.source_signature(source),
        object_code=obj.code,
        schema_name="business",
        table_name="device",
        key_column="id",
        receipt_table="rengu_action_receipt",
        username="writer",
        password_enc="retained-ciphertext",
        actions={"change_score": {"version": "v1", "fields": {"score": "desired_score"}}},
        write_columns=["score", "orphaned_column"],
        enabled=True,
    )
    body = database.BindingIn.model_validate(
        {
            "version": 5,
            "datasourceId": source.code,
            "objectTypeCode": obj.code,
            "username": row.username,
            "receiptTable": row.receipt_table,
            "enabled": True,
            "actionId": action.code,
            "actionVersion": action.version,
            "mapping": [
                {"column": "name", "parameter": "desired_name"},
                {"column": "score", "parameter": "desired_score"},
            ],
            **({"password": password} if password is not None else {}),
        }
    )
    return source, obj, primary, system, action, row, body


async def save_fixture(config):
    source, obj, primary, system, action, row, body = config
    session = SimpleNamespace(
        info={"ontology_id": 8},
        scalar=AsyncMock(side_effect=[system, source, obj, action]),
        flush=AsyncMock(),
        add=Mock(),
    )
    request = SimpleNamespace(client=SimpleNamespace(host="local-fixture"))
    with (
        patch.object(database, "authorize", Mock()),
        patch.object(database, "binding", AsyncMock(return_value=row)),
        patch.object(database, "native_writable_columns", AsyncMock(return_value={"name", "score"})),
        patch("app.modules.qa.object_source.primary_property", Mock(return_value=primary)),
        patch("app.db.dialects.get_adapter", Mock(return_value=SimpleNamespace(xact_lock=AsyncMock()))),
        patch("app.modules.data.external_cdc.cfg_for", Mock(return_value={})),
        patch.object(
            database.connector,
            "inspect_tables",
            AsyncMock(return_value=[SimpleNamespace(kind="table", pk=["id"])]),
        ) as inspect,
        patch.object(database, "decrypt_password", Mock(return_value="fixture-original-password")),
        patch.object(database, "encrypt_password", Mock(return_value="rotated-ciphertext")) as encrypt,
        patch("app.modules.admin.repo.insert_audit", AsyncMock()) as audit,
    ):
        result = await database.save(
            "EXT-fixture", body, session, SimpleNamespace(id="owner", name="owner"), request
        )
    return result, session, inspect, encrypt, audit


async def test_new_action_keeps_existing_fixed_grant_and_recomputes_column_union():
    config = configuration()
    row = config[-2]
    previous = deepcopy(row.actions["change_score"])
    _, session, _, encrypt, audit = await save_fixture(config)
    assert row.actions["change_score"] == previous
    assert row.actions["change_name"] == {
        "version": "v2",
        "fields": {"name": "desired_name", "score": "desired_score"},
    }
    assert row.write_columns == ["name", "score"] and row.password_enc == "retained-ciphertext"
    session.add.assert_not_called()
    encrypt.assert_not_called()
    assert "2项" in audit.await_args.kwargs["action"]


async def test_updating_one_action_preserves_other_versions_and_shared_columns():
    config = configuration(action_code="change_score")
    row, body = config[-2:]
    row.actions["change_name"] = {"version": "v7", "fields": {"name": "original_parameter"}}
    row.write_columns.append("name")
    body.mapping = [database.FieldMapping(column="score", parameter="desired_score")]
    await save_fixture(config)
    assert row.actions["change_score"] == {"version": "v2", "fields": {"score": "desired_score"}}
    assert row.actions["change_name"] == {"version": "v7", "fields": {"name": "original_parameter"}}
    assert row.write_columns == ["name", "score"]


@pytest.mark.parametrize("password", [None, "", "fixture-original-password", "fixture-new-password"])
async def test_same_writer_password_maintenance_retains_every_grant(password):
    config = configuration(password=password)
    row = config[-2]
    _, _, _, encrypt, audit = await save_fixture(config)
    assert set(row.actions) == {"change_score", "change_name"}
    if password == "fixture-new-password":
        encrypt.assert_called_once_with(password)
        assert row.password_enc == "rotated-ciphertext" and "轮换" in audit.await_args.kwargs["action"]
    else:
        encrypt.assert_not_called()
        assert row.password_enc == "retained-ciphertext"


@pytest.mark.parametrize(
    "field",
    [
        "datasource_code",
        "source_signature",
        "object_code",
        "schema_name",
        "table_name",
        "key_column",
        "username",
        "receipt_table",
    ],
)
async def test_identity_change_cannot_implicitly_move_existing_grants(field):
    config = configuration()
    row = config[-2]
    setattr(row, field, "different-identity")
    original = deepcopy(row.__dict__)
    with pytest.raises(AppError) as exc:
        await save_fixture(config)
    assert exc.value.code == "SOURCE_WRITE_BOUNDARY_CHANGED" and exc.value.status_code == 409
    assert row.__dict__ == original


async def test_inconsistent_old_grants_cannot_expand_the_authorized_columns():
    config = configuration()
    row = config[-2]
    row.actions["change_score"]["fields"] = {"ungranted_column": "desired_score"}
    original = deepcopy(row.__dict__)
    with pytest.raises(AppError) as exc:
        await save_fixture(config)
    assert exc.value.code == "SOURCE_WRITE_GRANTS_INVALID"
    assert row.__dict__ == original

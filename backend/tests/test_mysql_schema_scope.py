"""Configured MySQL databases bound metadata and mirror reads without opening a connection."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.modules.data import connector


def test_mysql_schema_scope_preserves_exact_database_name():
    cfg = {"database": "Office_Demo"}
    connector.require_configured_schema("MySQL", cfg, ["Office_Demo"])
    for schemas in (["office_demo"], ["other"], ["Office_Demo", "other"]):
        with pytest.raises(ValueError, match="限定范围"):
            connector.require_configured_schema("MySQL", cfg, schemas)


@pytest.mark.parametrize("database", [None, "", "  ", "mysql", "MySQL", "information_schema", "performance_schema", "sys", "pg_catalog"])
async def test_mysql_invalid_database_fails_before_metadata_read(monkeypatch, database):
    read = AsyncMock()
    monkeypatch.setattr(connector, "_read", read)
    cfg = {"database": database}
    with pytest.raises(ValueError):
        connector.require_configured_schema("MySQL", cfg, [])
    with pytest.raises(ValueError):
        await connector.list_schemas("MySQL", cfg)
    with pytest.raises(ValueError):
        await connector.list_tables("MySQL", cfg)
    with pytest.raises(ValueError):
        await connector.inspect_tables("MySQL", cfg, "other", ["orders"])
    read.assert_not_awaited()


async def test_mysql_cross_database_metadata_and_view_key_fail_before_read(monkeypatch):
    read = AsyncMock()
    monkeypatch.setattr(connector, "_read", read)
    cfg = {"database": "Office_Demo"}
    for operation in (
        lambda: connector.list_tables("MySQL", cfg, ["other"]),
        lambda: connector.inspect_tables("MySQL", cfg, "other", ["orders"]),
        lambda: connector.validate_view_key("MySQL", cfg, "other", "orders", "id"),
    ):
        with pytest.raises(ValueError, match="限定范围"):
            await operation()
    read.assert_not_awaited()


async def test_mysql_default_and_explicit_table_lists_use_only_configured_database(monkeypatch):
    connection = object()
    listed = Mock(return_value=["configured-table"])
    monkeypatch.setattr(connector, "_list", listed)
    async def read(kind, cfg, operation, **kwargs):
        assert kind == "MySQL"
        return operation(connection)
    monkeypatch.setattr(connector, "_read", read)
    cfg = {"database": "Office_Demo"}
    for schemas in (None, [], ["Office_Demo"]):
        assert await connector.list_tables("MySQL", cfg, schemas) == ["configured-table"]
        listed.assert_called_with(connection, ["Office_Demo"], names_only=False)


async def test_mysql_schema_list_does_not_export_other_visible_databases(monkeypatch):
    monkeypatch.setattr(connector, "_read", AsyncMock(return_value=["other", "Office_Demo", "mysql", "information_schema"]))
    assert await connector.list_schemas("MySQL", {"database": "Office_Demo"}) == ["Office_Demo"]
    with pytest.raises(ValueError, match="区分大小写"):
        await connector.list_schemas("MySQL", {"database": "office_demo"})


async def test_mysql_same_database_inspection_keeps_real_identifiers(monkeypatch):
    connection = object()
    reflected = Mock(return_value=[SimpleNamespace(name="Orders")])
    monkeypatch.setattr(connector, "inspect_connection_tables", reflected)
    async def read(kind, cfg, operation, **kwargs):
        return operation(connection)
    monkeypatch.setattr(connector, "_read", read)
    rows = await connector.inspect_tables("MySQL", {"database": "Office_Demo"}, "Office_Demo", ["Orders"])
    assert rows[0].name == "Orders"
    reflected.assert_called_once_with(connection, "Office_Demo", ["Orders"])


async def test_postgres_database_is_not_a_schema_boundary(monkeypatch):
    kind = "PostgreSQL"
    connector.require_configured_schema(kind, {"database": "application_db"}, ["public", "tenant"])
    monkeypatch.setattr(connector, "_read", AsyncMock(return_value=["public", "tenant", "pg_catalog"]))
    assert await connector.list_schemas(kind, {"database": "application_db"}) == ["public", "tenant"]


async def test_legacy_kingbase_catalog_is_blocked_before_read(monkeypatch):
    read = AsyncMock()
    monkeypatch.setattr(connector, "_read", read)
    with pytest.raises(RuntimeError, match="尚未适配"):
        await connector.list_schemas("人大金仓 KingbaseES", {"database": "application_db"})
    read.assert_not_awaited()


def test_dm_optional_schema_contract_is_unchanged():
    connector.require_configured_schema("达梦 DM8", {"database": ""}, ["SMRW", "other"])
    connector.require_configured_schema("达梦 DM8", {"database": "SMRW"}, ["SMRW"])
    with pytest.raises(ValueError, match="限定范围"):
        connector.require_configured_schema("达梦 DM8", {"database": "SMRW"}, ["smrw"])

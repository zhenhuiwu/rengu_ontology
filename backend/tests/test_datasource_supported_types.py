"""Published source options and writes agree with implemented adapters without opening a database."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from app.modules.data import connector, external_cdc, ontology_import, service
from app.modules.data.models import Datasource, DsStatus, DsSyncMode, DsType
from app.modules.data.ontology_schemas import ImportPreviewIn
from app.modules.data.schemas import DatasourceCreate, DatasourceUpdate, DsTestIn


SUPPORTED = ["PostgreSQL", "达梦 DM8", "MySQL", "Elasticsearch"]
LEGACY = [DsType.kingbase, DsType.erp]


def source(kind=DsType.kingbase, **changes):
    values = dict(
        id=1, code="DS-001", name="历史连接", type=kind, host="legacy.invalid", port=54321,
        database="legacy", username="reader", ssl=False, owner="原负责人", password_enc="saved-secret-ref",
        compat_mode=None, database_mode="oracle" if kind == DsType.kingbase else None,
        erp_system="用友 NC Cloud" if kind == DsType.erp else None,
        app_id="legacy-app" if kind == DsType.erp else None,
        sync_mode=DsSyncMode.incremental, sync_cron="0 * * * *", note="保留原备注",
    )
    values.update(changes)
    return SimpleNamespace(**values)


def update_body(old, **changes):
    values = dict(name=old.name, type=old.type, host=old.host, port=old.port, database=old.database, user=old.username)
    values.update(changes)
    return DatasourceUpdate(**values)


def fake_service(monkeypatch, old):
    monkeypatch.setattr(external_cdc, "schema_ready", AsyncMock(return_value=False))
    session = SimpleNamespace(scalar=AsyncMock(return_value=None), info={"ontology_id": 1})
    result = service.DatasourceService(session)
    result.get = AsyncMock(return_value=old)
    result.repo.update = AsyncMock(return_value=old)
    return result


def test_public_options_and_default_ports_have_only_implemented_types():
    assert service.DS_TYPES == SUPPORTED == service.META.types
    assert set(service.META.default_port) == set(SUPPORTED)
    assert service.META.kb_modes == service.META.erp_systems == []
    assert "人大金仓 KingbaseES" in connector.DRIVERS
    assert service.KB_MODES and service.ERP_SYSTEMS
    for kind in DsType:
        assert connector.supports(kind.value) is (kind.value in SUPPORTED)


@pytest.mark.parametrize("kind", LEGACY)
def test_unsupported_has_priority_over_host_authorization(monkeypatch, kind):
    permitted = Mock(side_effect=AssertionError("host resolution must not run"))
    monkeypatch.setattr(connector, "permitted", permitted)
    with pytest.raises(service.RealConnectUnavailable) as error:
        service._require_real(kind, {})
    assert error.value.details == {"reason": "unsupported", "type": kind.value}
    permitted.assert_not_called()


@pytest.mark.parametrize("kind", LEGACY)
async def test_unsupported_create_and_unsaved_test_never_touch_storage_or_connector(monkeypatch, kind):
    encrypt = Mock(side_effect=AssertionError("must reject before encrypting"))
    monkeypatch.setattr(service, "encrypt_password", encrypt)
    body = dict(name="新连接", type=kind, host="legacy.invalid", database="legacy", user="reader", password="input")
    svc = service.DatasourceService(SimpleNamespace())
    svc.repo.max_code_no = AsyncMock()
    with pytest.raises(service.RealConnectUnavailable):
        await svc.create(DatasourceCreate(**body), actor="owner")
    with pytest.raises(service.RealConnectUnavailable):
        await svc.test_unsaved(DsTestIn(**body))
    encrypt.assert_not_called()
    svc.repo.max_code_no.assert_not_awaited()


@pytest.mark.parametrize("kind", LEGACY)
async def test_historical_type_can_maintain_name_owner_and_preserves_connection(monkeypatch, kind):
    old = source(kind)
    svc = fake_service(monkeypatch, old)
    await svc.update(old.code, update_body(old, name="历史连接资料", owner="新负责人", password=""), actor="owner")
    assert svc.repo.update.await_args.args[1] == {"name": "历史连接资料", "owner": "新负责人"}
    assert old.note == "保留原备注"
    external_cdc.schema_ready.assert_not_awaited()


@pytest.mark.parametrize("kind", LEGACY)
@pytest.mark.parametrize("change", [
    {"host": "different.invalid"}, {"port": 6000}, {"database": "different"}, {"user": "different"},
    {"ssl": True}, {"password": "replacement"}, {"compatMode": "MySQL"}, {"databaseMode": "pg"},
    {"erpSystem": "SAP S/4HANA"}, {"appId": "new-app"}, {"mode": "定时全量"}, {"cron": "0 1 * * *"},
])
async def test_historical_unsupported_connection_cannot_be_reconfigured(monkeypatch, kind, change):
    old = source(kind)
    svc = fake_service(monkeypatch, old)
    with pytest.raises(service.RealConnectUnavailable):
        await svc.update(old.code, update_body(old, **change), actor="owner")
    svc.repo.update.assert_not_awaited()
    external_cdc.schema_ready.assert_not_awaited()


@pytest.mark.parametrize("old_kind", [DsType.postgresql, DsType.mysql])
@pytest.mark.parametrize("new_kind", LEGACY)
async def test_retyping_to_unsupported_type_is_rejected(monkeypatch, old_kind, new_kind):
    old = source(old_kind)
    svc = fake_service(monkeypatch, old)
    with pytest.raises(service.RealConnectUnavailable):
        await svc.update(old.code, update_body(old, type=new_kind, password="new-input"), actor="owner")
    svc.repo.update.assert_not_awaited()


@pytest.mark.parametrize("kind", LEGACY)
@pytest.mark.parametrize("old_password", [None, "saved-secret-ref"])
async def test_retyping_legacy_connection_requires_fresh_credentials(monkeypatch, kind, old_password):
    old = source(kind, password_enc=old_password)
    svc = fake_service(monkeypatch, old)
    with pytest.raises(service.PasswordRequired):
        await svc.update(old.code, update_body(old, type="PostgreSQL"), actor="owner")
    svc.repo.update.assert_not_awaited()


async def test_legacy_connection_can_migrate_to_supported_type_with_new_password(monkeypatch):
    old = source()
    svc = fake_service(monkeypatch, old)
    monkeypatch.setattr(service, "encrypt_password", Mock(return_value="new-encrypted-ref"))
    await svc.update(old.code, update_body(old, type="PostgreSQL", password="new-input"), actor="owner")
    values = svc.repo.update.await_args.args[1]
    assert values["type"] == DsType.postgresql
    assert values["password_enc"] == "new-encrypted-ref"
    assert values["sync_mode"] == DsSyncMode.manual and values["sync_cron"] == "-"
    assert values["status"] == DsStatus.untested and values["last_test"] is None
    assert "note" not in values and values["database_mode"] is None


@pytest.mark.parametrize("kind", [DsType.postgresql, DsType.elasticsearch])
def test_non_sync_sources_default_to_manual_and_reject_new_schedules(kind):
    values = dict(name="连接", type=kind, host="source.invalid", database="source", user="reader", password="input")
    default = DatasourceCreate(**values)
    assert default.mode == DsSyncMode.manual and default.cron == "-"
    for mode in (DsSyncMode.incremental, DsSyncMode.full, DsSyncMode.cdc):
        with pytest.raises(ValidationError):
            DatasourceCreate(**values, mode=mode)


@pytest.mark.parametrize("kind", [DsType.postgresql, DsType.elasticsearch])
async def test_historical_schedule_is_readable_and_metadata_save_does_not_rearm(monkeypatch, kind):
    old = source(kind, port=5432 if kind == DsType.postgresql else 9200)
    svc = fake_service(monkeypatch, old)
    await svc.update(old.code, update_body(old), actor="owner")
    values = svc.repo.update.await_args.args[1]
    assert values["sync_mode"] == old.sync_mode and values["sync_cron"] == old.sync_cron
    assert values["mirror_schedule_actor"] is None
    with pytest.raises(service.AppError, match="不支持同步计划"):
        await svc.update(old.code, update_body(old, mode=DsSyncMode.full), actor="owner")
    await svc.update(old.code, update_body(old, mode=DsSyncMode.manual), actor="owner")
    assert svc.repo.update.await_args.args[1]["sync_mode"] == DsSyncMode.manual
    assert svc.repo.update.await_args.args[1]["sync_next_run"] is None


async def test_elasticsearch_default_normalization_does_not_disable_saved_tls(monkeypatch):
    old = source(DsType.elasticsearch, port=9200, database="*", ssl=True, sync_mode=DsSyncMode.manual, sync_cron="-")
    svc = fake_service(monkeypatch, old)
    body = update_body(old)
    assert "ssl" not in body.model_fields_set
    await svc.update(old.code, body, actor="owner")
    assert svc.repo.update.await_args.args[1]["ssl"] is True


@pytest.mark.parametrize("kind", LEGACY)
async def test_cached_legacy_catalog_remains_readable_without_source_access(monkeypatch, kind):
    old = source(kind)
    svc = fake_service(monkeypatch, old)
    svc.tables.page_for = AsyncMock(return_value=([], 0))
    read = AsyncMock(side_effect=AssertionError("must not open legacy source"))
    monkeypatch.setattr(connector, "_read", read)
    page = object()
    assert await svc.list_tables(old.code, "", page) == ([], 0)
    svc.tables.page_for.assert_awaited_once_with(old.id, "", page, schema=None)
    read.assert_not_awaited()


@pytest.mark.parametrize("kind", LEGACY)
async def test_unsupported_saved_operations_reject_before_decrypting(monkeypatch, kind):
    old = source(kind)
    svc = fake_service(monkeypatch, old)
    decrypt = Mock(side_effect=AssertionError("must reject before decrypting"))
    monkeypatch.setattr(service, "decrypt_password", decrypt)
    for operation in (svc.test_saved, svc.refresh_tables, svc.list_schemas):
        with pytest.raises(service.RealConnectUnavailable):
            await operation(old.code)
    decrypt.assert_not_called()


@pytest.mark.parametrize("kind", LEGACY)
async def test_unsupported_import_and_mapping_inspection_reject_before_decrypt(monkeypatch, kind):
    monkeypatch.setattr(service.DatasourceService, "get", AsyncMock(return_value=source(kind)))
    decrypt = Mock(side_effect=AssertionError("must not decrypt or inspect"))
    monkeypatch.setattr(ontology_import, "decrypt_password", decrypt)
    with pytest.raises(service.RealConnectUnavailable):
        await ontology_import.inspect_source(None, "DS-001", ImportPreviewIn(schema="public", tables=["item"]))
    decrypt.assert_not_called()


@pytest.mark.parametrize("kind", LEGACY)
async def test_direct_connector_paths_cannot_bypass_unsupported_type(monkeypatch, kind):
    read = AsyncMock(side_effect=AssertionError("must not read"))
    monkeypatch.setattr(connector, "_read", read)
    assert not (await connector.test_real(kind.value, {})).ok
    for operation in (
        connector.list_schemas(kind.value, {}), connector.list_tables(kind.value, {}),
        connector.inspect_tables(kind.value, {}, "public", ["item"]),
    ):
        with pytest.raises(RuntimeError, match="尚未适配"):
            await operation
    read.assert_not_awaited()


def test_public_projection_hides_unimplemented_schedule_but_preserves_history():
    old = Datasource(
        code="DS-001", name="历史PG", type=DsType.postgresql, host="source.invalid", port=5432,
        database="source", username="reader", ssl=False, status=DsStatus.untested, last_test=None,
        owner="owner", object_types=[], sync_mode=DsSyncMode.incremental, sync_cron="0 * * * *",
        sync_cron_text="旧同步标签", sync_window="全天", sync_cursor_field="updated_at",
        sync_next_run=datetime(2026, 11, 16, tzinfo=UTC), mirror_schedule_actor=None,
        table_count=0, created_on=date(2026, 11, 15), runs=[],
    )
    result = service.to_out(old)
    assert result.sync.mode == DsSyncMode.incremental
    assert result.sync.next_run is None and result.sync.mirror_schedule_enabled is False

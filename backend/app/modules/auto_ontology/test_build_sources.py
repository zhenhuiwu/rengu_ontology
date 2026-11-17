"""Source-only regression definitions for selected metadata and mapping reuse."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError, VersionConflict
from app.modules.auto_ontology import build_sources


@pytest.mark.asyncio
async def test_source_definition_pages_columns_without_sampling_values(monkeypatch):
    from app.modules.data import ontology_import

    columns = [{"name": f"field_{index}", "type": "varchar"} for index in range(55)]
    preview = AsyncMock(return_value={
        "tables": [{"columns": columns, "pk": ["field_0"], "fks": [], "uniqueSets": []}],
        "proposal": {"objectTypes": [{"table": "office_assets", "name": "办公资产", "props": [
            {"api": f"property_{index}", "source": f"field_{index}"} for index in range(55)
        ]}]},
        "fingerprint": "current_source", "warnings": [],
    })
    monkeypatch.setattr(build_sources, "authorize", lambda *_: None)
    monkeypatch.setattr(ontology_import, "preview", preview)
    result = await build_sources.source_definition(None, object(), "DS-office", "public", "office_assets", offset=50)
    assert preview.call_args.args[1].sample_values is False
    assert preview.call_args.args[1].tables == ["office_assets"]
    assert result["sampled"] is False and result["totalColumns"] == 55
    assert result["columns"] == columns[50:]
    assert result["nextOffset"] is None
    assert len(result["properties"]) == 5 and "props" not in result["objectProposal"]


@pytest.mark.asyncio
async def test_source_search_rejects_invalid_cursor_before_storage(monkeypatch):
    monkeypatch.setattr(build_sources, "authorize", lambda *_: None)
    for cursor in ("next", "-1", "1.5", "99999999999999999999", "999999999999999999999"):
        with pytest.raises(AppError) as caught:
            await build_sources.source_search(None, object(), cursor=cursor)
        assert caught.value.code == "BUILD_SOURCE_CURSOR_INVALID"


@pytest.mark.asyncio
async def test_mapping_current_receipt_does_not_create_another_change(monkeypatch):
    from app.db import dialects
    from app.modules.data import ontology_import
    from app.modules.data.service import DatasourceService

    session = SimpleNamespace(scalar=AsyncMock(return_value=None))
    user = SimpleNamespace(ontology_id=23)
    patch = {"objectType": "OfficeAsset", "datasourceId": "DS-office", "schema": "public", "table": "office_assets"}
    current = {"baseDigest": "fixed", "base": patch}
    writer = AsyncMock()
    monkeypatch.setattr(build_sources, "authorize", lambda *_: None)
    monkeypatch.setattr(build_sources, "mapping_base", AsyncMock(return_value=current))
    monkeypatch.setattr(DatasourceService, "get", AsyncMock(return_value=object()))
    monkeypatch.setattr(dialects, "get_adapter", lambda _: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(ontology_import, "apply_mapping", writer)
    result = await build_sources.mapping_apply(session, user, "OfficeAsset", patch, {"edit": {"baseDigest": "fixed"}})
    assert result == {"targetId": "OfficeAsset", "unchanged": True}
    writer.assert_not_awaited()
    with pytest.raises(VersionConflict):
        await build_sources.mapping_apply(session, user, "OfficeAsset", patch, {"edit": {"baseDigest": "stale"}})
    writer.assert_not_awaited()

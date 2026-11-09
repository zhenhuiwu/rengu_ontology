"""Object overview counts both relation endpoints without fetching current link rows."""

from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from app.modules.static import read_pages, shapes
from app.modules.static.service import StaticService


async def test_current_relation_count_is_one_scoped_scalar():
    session = NS(info={"ontology_id": 9}, scalar=AsyncMock(return_value=3))
    svc = StaticService(session, NS(ver=None))
    svc.repo = NS(object_type=AsyncMock(return_value=NS(
        status=NS(value="已发布"), properties=[], datasource_name=None,
    )))
    with (
        patch.object(shapes, "object_link_obj", return_value={}),
        patch.object(shapes, "object_meta", return_value={}),
        patch.object(shapes, "object_brief", return_value={}),
        patch("app.modules.static.source_labels.labels", AsyncMock(return_value={})),
    ):
        result = await svc.object_detail("Device")
    assert result["relationCount"] == 3
    session.scalar.assert_awaited_once()
    statement = session.scalar.await_args.args[0]
    sql, params = str(statement), statement.compile().params
    assert "count(*)" in sql and "ontology_id" in sql and "status" in sql
    assert "from_code" in sql and " OR " in sql and "to_code" in sql
    assert 9 in params.values() and "Device" in params.values()


async def test_historical_relation_count_uses_only_selected_snapshot():
    sections = {
        "objectTypes": {"Device": {"id": "Device", "name": "设备", "api": "Device"}},
        "properties": {},
        "links": {
            "incoming": {"from": "Record", "to": "Device", "status": "已发布"},
            "outgoing": {"from": "Device", "to": "Record", "status": "已发布"},
            "self": {"from": "Device", "to": "Device", "status": "已发布"},
            "draft": {"from": "Device", "to": "Record", "status": "草稿"},
            "other": {"from": "Record", "to": "Other", "status": "已发布"},
        },
    }
    svc = NS(session=NS(scalar=AsyncMock()), _section=AsyncMock(side_effect=sections.get))
    with patch("app.modules.static.source_labels.labels", AsyncMock(return_value={})):
        result = await read_pages.object_detail(svc, "Device")
    assert result["relationCount"] == 3
    svc.session.scalar.assert_not_awaited()

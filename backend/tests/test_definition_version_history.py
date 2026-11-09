"""Historical action/event ledgers stop at the selected snapshot version; no database fixture."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.common.context import ViewContext
from app.modules.action.service import ActionTypeService
from app.modules.event.service import EventTypeService


@pytest.mark.asyncio
@pytest.mark.parametrize("service_type", [ActionTypeService, EventTypeService])
@pytest.mark.parametrize("snapshot_version, historical, expected", [
    ("v2", True, ["v2", "v1"]),
    ("v10", True, ["v10", "v2", "v1"]),
    ("unrecorded", True, []),
    ("v2", False, ["v10", "v2", "v1"]),
])
async def test_versions_follow_snapshot_boundary(service_type, snapshot_version, historical, expected):
    rows = [SimpleNamespace(
        ver=version, release_ver=f"saved-{version}", by_name="admin", at="same-time", change_note=version,
    ) for version in ("v10", "v2", "v1")]
    service = service_type(None)
    service.one = AsyncMock(return_value={"version": snapshot_version})
    service.repo = SimpleNamespace(
        get_by_code_or_404=AsyncMock(return_value=SimpleNamespace(id=1, version="v10")),
        versions=AsyncMock(return_value=rows),
    )
    result = await service.versions(ViewContext(ver="formal-old" if historical else None), "fixture")
    assert [row["ver"] for row in result] == expected
    assert [row["ver"] for row in result if row["status"] == "生效中"] == (
        [snapshot_version if historical else "v10"] if expected else []
    )
    assert [row["release"] for row in result] == [f"saved-{version}" for version in expected]
    assert [row.ver for row in rows] == ["v10", "v2", "v1"]

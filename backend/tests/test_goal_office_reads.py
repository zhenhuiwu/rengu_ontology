"""Read selection must not expand a goal's write authorization."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.modules.office import service as office
from app.modules.qa import goal_tools, goal_runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [True, False])
async def test_report_can_read_known_asset_without_expanding_write_scope(monkeypatch, explicit):
    config = {"scope": [] if explicit else [{"objectType": "office.asset", "objectIds": ["OA-1"]}],
              "mode": "plan", "legacyOffice": True, "officeTargets": {}}
    original = deepcopy(config)
    read = AsyncMock(return_value={"complete": True})
    write = AsyncMock(side_effect=AssertionError("read must not authorize a business write"))
    monkeypatch.setattr(office, "read_scope", read)
    monkeypatch.setattr(goal_runtime, "authorize_write", write)
    result = await goal_tools.execute(None, None, SimpleNamespace(context={"goalRuntime": config}),
                                      None, "read_office", {"assetIds": ["OA-1"]} if explicit else {}, "read-only")
    assert result["complete"]
    assert read.await_args.args[2] == {"assetIds": ["OA-1"]}
    assert config == original
    write.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [{"assetIds": ["A"] * 4}, {"assetIds": [1]}, {"scope": []}])
async def test_office_read_contract_is_checked_before_planning(arguments):
    with pytest.raises(ValidationError):
        await goal_tools.validate_call(None, None, "read_office", arguments)

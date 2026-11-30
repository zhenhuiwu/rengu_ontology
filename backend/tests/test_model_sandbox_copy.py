from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.common.context import ViewContext
from app.core.errors import Forbidden
from app.modules.models import router as hub


def owner(oid):
    return SimpleNamespace(ontology_id=oid, ontology_role="owner", ontology_ids=None, is_service_account=False,
                           api_scopes=None, api_key_prefix=None, platform_func={"settings": "manage"},
                           id="operator", tenant_id=None)


@pytest.mark.asyncio
async def test_copy_requires_opted_in_pair_and_two_human_owners(monkeypatch):
    from app.core import config
    from app.jobs import scope

    dest = SimpleNamespace(info={"ontology_id": 22})
    body = hub.CopyModelIn(sourceOntologyId=11, sourceVersion=3)
    settings = SimpleNamespace(model_copy_workspace_pairs=[])
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    with pytest.raises(Forbidden):
        await hub.copy_chat_model("chat", body, dest, owner(22), ViewContext())
    settings.model_copy_workspace_pairs.append((11, 22))
    @asynccontextmanager
    async def source():
        yield SimpleNamespace()
    monkeypatch.setattr(scope, "scoped_sessions", lambda oid, worker: source)
    caller = owner(11)
    caller.ontology_role = "viewer"
    monkeypatch.setattr(hub, "resolve_user", AsyncMock(return_value=caller))
    read = AsyncMock()
    monkeypatch.setattr(hub, "_lookup_model_endpoint", read)
    with pytest.raises(Forbidden):
        await hub.copy_chat_model("chat", body, dest, owner(22), ViewContext())
    read.assert_not_awaited()

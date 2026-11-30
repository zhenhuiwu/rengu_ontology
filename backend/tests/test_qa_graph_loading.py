from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import select

from app.modules.dynamic.rules_models import Lifecycle, LifecycleVersion
from app.modules.qa.ontology_subgraph import _load_lifecycles
from tests.dynamic_support import dyn  # noqa: F401


async def test_graph_loads_only_the_current_lifecycle_snapshot(dyn):  # noqa: F811
    lifecycle = await dyn.scalar(select(Lifecycle).where(Lifecycle.code == "order"))
    versions = (await dyn.scalars(select(LifecycleVersion).where(LifecycleVersion.lifecycle_id == lifecycle.id))).all()
    assert len(versions) > 1
    expected = next(version.snapshot for version in versions if version.version == lifecycle.version)
    session = SimpleNamespace(execute=AsyncMock(wraps=dyn.execute))
    user = SimpleNamespace(func={"object-types": "view"})

    result = await _load_lifecycles(session, user, {"order"})

    session.execute.assert_awaited_once()
    assert set(result) == {"order"}
    assert [state["name"] for state in result["order"]["states"]] == [s["name"] for s in expected["states"][:16]]

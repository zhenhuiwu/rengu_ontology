from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import DateTime, Integer, String, column, select, table
from sqlalchemy.dialects import postgresql

from app.modules.ontology_algebra import pending_overlay


def test_inflight_overlay_preserves_naive_timestamp_binding():
    value = pending_overlay.typed_value(column("stamp", DateTime()), "2026-11-21T08:00:00+00:00", "stamp")
    assert value == datetime(2026, 11, 21, 8)


@pytest.mark.anyio
async def test_inflight_overlay_keeps_original_identity_and_requires_observed_base(monkeypatch):
    source = table("assets", column("id", Integer), column("state", String), column("masked", String))
    visible = SimpleNamespace(is_sensitive=False, visibility="public", transform=None)
    binding = SimpleNamespace(
        code="asset", source=None, id_col=source.c.id, id_value=int,
        cols={col.name: col for col in source.c}, props=dict.fromkeys(source.c.keys(), visible), pending_cols={},
    )

    async def retained(_session, _kind):
        return {("42", "id"): (42, 1), ("42", "state"): ("old", None), ("42", "masked"): ("old", "new")}

    async def catalog(_session, _viewer, _catalog):
        return {"objects": [{"properties": [{"api": "id"}, {"api": "state"},
                                            {"api": "masked", "governanceMask": "redact"}]}]}

    monkeypatch.setattr(pending_overlay, "retained_fields", retained)
    monkeypatch.setattr(pending_overlay, "filter_catalog", catalog)
    await pending_overlay.apply(None, None, binding)

    assert binding.cols["id"] is source.c.id
    assert binding.cols["masked"] is source.c.masked
    assert binding.authoritative_cols["state"] is source.c.state
    assert list(binding.pending_cols) == ["state"]
    statement = select(binding.cols["state"], binding.pending_cols["state"])
    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "CASE WHEN (assets.id = 42 AND assets.state = 'old') THEN NULL ELSE assets.state END" in sql

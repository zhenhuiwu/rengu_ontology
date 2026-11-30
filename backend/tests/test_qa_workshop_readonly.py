from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.common.context import ViewContext
from app.core.errors import AppError
from app.modules.qa import pages_api, workshop_reads


@pytest.mark.asyncio
async def test_preview_workshop_reads_under_target_identity(monkeypatch):
    actor = SimpleNamespace(id="admin")
    viewer = SimpleNamespace(id="member", func={"qa-pages": "view"})
    account = SimpleNamespace(dept="scope")
    page = SimpleNamespace(id=12, workshop={"objectType": "order"})
    session = SimpleNamespace(info={"governance_user": actor})
    resolver = AsyncMock(return_value=(8, account, viewer))
    monkeypatch.setattr(pages_api.svc, "effective_viewer", resolver)
    monkeypatch.setattr(pages_api.execution, "current_viewer", AsyncMock(return_value=actor))
    reader = SimpleNamespace(detail=AsyncMock(return_value=page), is_visible=AsyncMock(return_value=True),
                             visible_clause=lambda pk, dept, include_shared: (pk, dept, include_shared))
    monkeypatch.setattr(pages_api.r, "PageRepo", lambda session: reader)
    read_table = AsyncMock(return_value={"rows": []})
    monkeypatch.setattr(workshop_reads, "read_table", read_table)

    ctx = ViewContext(preview_as=viewer.id)
    table_query = workshop_reads.TableQuery(filters={"state": {"op": "eq", "value": "待核实"}})
    await workshop_reads.page_objects("P1", table_query, session, actor, ctx)
    resolver.assert_awaited_once_with(session, actor, ctx)
    reader.is_visible.assert_awaited_once_with(page.id, (8, account.dept, True))
    read_table.assert_awaited_once_with(session, viewer, page.workshop, table_query, history=None)
    assert session.info["governance_user"] is viewer


@pytest.mark.asyncio
async def test_historical_release_queries_at_publication_and_preserves_workshop_constraints(monkeypatch):
    viewer = object()
    page = SimpleNamespace(workshop={"objectType": "order", "kw": "待处理", "filters": {"state": ["待核实"]}})
    release = SimpleNamespace(ver="v1", published_at=datetime(2026, 11, 18, tzinfo=UTC))
    releases = SimpleNamespace(by_ver_or_404=AsyncMock(return_value=release))
    monkeypatch.setattr(pages_api, "visible_workshop_page", AsyncMock(return_value=(page, viewer)))
    monkeypatch.setattr(workshop_reads, "ReleaseRepo", lambda session: releases)
    read_table = AsyncMock(return_value={"rows": [{"id": "old"}]})
    monkeypatch.setattr(workshop_reads, "read_table", read_table)
    query = workshop_reads.TableQuery(kw="进一步筛选")
    session = object()
    result = await workshop_reads.page_objects("P1", query, session, object(), ViewContext(ver="v1"))
    assert result["rows"] == [{"id": "old"}]
    releases.by_ver_or_404.assert_awaited_once_with("v1")
    assert read_table.await_args.args == (session, viewer, page.workshop, query)
    assert read_table.await_args.kwargs["history"].as_of == release.published_at


@pytest.mark.asyncio
async def test_uncaptured_workshop_history_stays_unavailable_without_current_fallback(monkeypatch):
    page = SimpleNamespace(workshop={"objectType": "order"})
    release = SimpleNamespace(ver="v1", published_at=datetime(2026, 11, 18, tzinfo=UTC))
    monkeypatch.setattr(pages_api, "visible_workshop_page", AsyncMock(return_value=(page, object())))
    monkeypatch.setattr(workshop_reads, "ReleaseRepo", lambda session: SimpleNamespace(
        by_ver_or_404=AsyncMock(return_value=release)))
    reader = AsyncMock(side_effect=AppError("该时点尚未捕获完整数据", code="HISTORY_NOT_CAPTURED", status_code=409))
    monkeypatch.setattr(workshop_reads, "read_table", reader)

    result = await workshop_reads.page_objects("P1", workshop_reads.TableQuery(), object(), object(), ViewContext(ver="v1"))
    assert reader.await_count == 1
    assert result["rows"] == []
    assert result["unavailable"] == "该时点尚未捕获完整数据"
    assert result["historyAsOf"] == release.published_at.isoformat()

"""Metadata-only release loading contracts. Not executed during frontend acceptance."""

from types import SimpleNamespace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, call

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.versioning.repo import ReleaseRepo


def metadata_sql(statement):
    return str(statement.compile(dialect=postgresql.dialect()))


def test_metadata_excludes_snapshot_and_joined_user_credentials():
    sql = metadata_sql(ReleaseRepo(None)._metadata())
    assert "snapshot" not in sql
    assert "change_summary" not in sql
    assert "password" not in sql
    assert "ontology_release.ver" in sql
    assert "sys_user_1.name" in sql and "sys_user_1.code" in sql


async def test_current_metadata_bounds_each_version_lookup():
    statements = []

    async def scalar(statement):
        statements.append(statement)
        return None

    repository = ReleaseRepo(SimpleNamespace(scalar=scalar))
    assert await repository.latest_metadata() is None
    assert await repository.latest_metadata(formal=True) is None
    assert len(statements) == 2
    for statement in statements:
        sql = metadata_sql(statement)
        assert statement._limit_clause.value == 1
        assert "snapshot" not in sql and "change_summary" not in sql
    assert "ontology_release.scope =" in metadata_sql(statements[1])


@pytest.mark.parametrize("current,at,timezone,expected", [
    ("v2026.10.3", datetime(2026, 10, 27, 1, tzinfo=UTC), "Asia/Shanghai", "v2026.10.4"),
    ("v2026.10.3", datetime(2026, 11, 1, 1, tzinfo=UTC), "Asia/Shanghai", "v2026.11.1"),
    (None, datetime(2026, 11, 8, 1, tzinfo=UTC), "Asia/Shanghai", "v2026.11.1"),
    ("v2026.10.3", datetime(2026, 10, 31, 16, 30, tzinfo=UTC), "Asia/Shanghai", "v2026.11.1"),
    ("v2026.10.3", datetime(2026, 10, 31, 16, 30, tzinfo=UTC), "UTC", "v2026.10.4"),
])
async def test_current_next_version_uses_the_publication_calendar(monkeypatch, current, at, timezone, expected):
    from app.modules.versioning import router, service

    release = SimpleNamespace(id=12, ver=current, scope="working", published_at=at,
        published_by="发布人", published_by_code="U-1", note="", parent_ver=None, rollback_of=None) if current else None
    latest_metadata = AsyncMock(side_effect=[release, None])
    monkeypatch.setattr(router, "ReleaseRepo", lambda _session: SimpleNamespace(latest_metadata=latest_metadata))
    monkeypatch.setattr(router.clock, "now", lambda: at)
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(display_tz=timezone))
    result = await router.current_release(SimpleNamespace(), SimpleNamespace())
    assert result.current == current and result.next == expected
    assert result.lock_version == (12 if current else 0)
    assert result.formal_current is None and result.formal_release is None
    assert latest_metadata.await_args_list == [call(), call(formal=True)]

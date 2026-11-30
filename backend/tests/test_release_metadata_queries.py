"""Metadata-only release loading contracts. Not executed during frontend acceptance."""

import inspect
from types import SimpleNamespace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, call

import pytest
from sqlalchemy.dialects import postgresql

from app.common.pagination import PageParams
from app.modules.versioning.repo import ReleaseRepo


def metadata_sql(statement):
    return str(statement.compile(dialect=postgresql.dialect()))


def compiled_sql(statement):
    compiled = statement.compile(dialect=postgresql.dialect())
    return str(compiled), compiled.params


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


async def test_formal_queries_exclude_working_saves():
    scalar_stmts = []
    scalars_stmts = []

    async def scalar(statement):
        scalar_stmts.append(statement)
        return 0 if "count(" in metadata_sql(statement).lower() else None

    async def scalars(statement):
        scalars_stmts.append(statement)
        return SimpleNamespace(all=lambda: [])

    repo = ReleaseRepo(SimpleNamespace(scalar=scalar, scalars=scalars))
    await repo.formal()
    await repo.formal_page(PageParams(page=1, size=20))
    await repo.latest_metadata(formal=True)
    await repo.latest_formal_ver()

    formal_statements = [
        scalars_stmts[0],  # formal()
        scalar_stmts[0],   # formal_page() count
        scalars_stmts[1],  # formal_page() page
        scalar_stmts[1],   # latest_metadata(formal=True)
        scalar_stmts[2],   # latest_formal_ver()
    ]
    for statement in formal_statements:
        sql, params = compiled_sql(statement)
        assert "ontology_release.scope =" in sql
        assert "ontology_release.scope IN" not in sql
        assert params.get("scope_1") == "formal"
        assert "working" not in params.values()


@pytest.mark.parametrize("save_mode,expected_scope", [(True, "working"), (False, "formal")])
async def test_publish_service_separates_working_saves_from_formal_releases(monkeypatch, save_mode, expected_scope):
    from app.modules.static import publish as publish_mod
    from app.modules.static.models import CRStatus

    at = datetime(2026, 11, 23, 2, tzinfo=UTC)
    user = SimpleNamespace(
        id="U010001",
        name="王敏",
        is_ontology_admin=True,
        func={"releases": "manage"},
    )
    cr = SimpleNamespace(
        id=9,
        code="CR-0099",
        title="AI 构建定义",
        status=CRStatus.draft if save_mode else CRStatus.approved,
        changes=1,
        detail={},
        created_by="U010001",
        is_seed=False,
        release_id=None,
        status_at=None,
    )
    session = SimpleNamespace(
        info={},
        scalar=AsyncMock(return_value=cr),
        scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [cr])),
        add=lambda _obj: None,
        flush=AsyncMock(),
    )
    release_head = SimpleNamespace(id=5, ver="v2026.11.5")
    new_release = SimpleNamespace(id=6, ver="v2026.11.6")
    repo = SimpleNamespace(
        latest=AsyncMock(return_value=release_head),
        by_ver=AsyncMock(return_value=new_release),
    )
    versioning = SimpleNamespace(
        current_version=AsyncMock(return_value="v2026.11.5"),
        create_version=AsyncMock(return_value="v2026.11.6"),
    )

    monkeypatch.setattr(publish_mod.clock, "now", lambda: at)
    monkeypatch.setattr(publish_mod, "get_adapter", lambda _s: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(publish_mod, "ReleaseRepo", lambda _s: repo)
    monkeypatch.setattr(publish_mod, "check_cr", AsyncMock())
    monkeypatch.setattr(publish_mod, "cr_target_kinds", AsyncMock(return_value={"object"}))
    monkeypatch.setattr(publish_mod, "CrWriteService", lambda _s: SimpleNamespace(run_checks=AsyncMock()))
    monkeypatch.setattr(publish_mod, "apply_crs", AsyncMock(return_value=[]))

    svc = publish_mod.PublishService(session, versioning=versioning)
    ver = await svc.publish(
        user,
        "AI 构建定义",
        lock_version=5,
        draft_code="CR-0099" if save_mode else None,
        save_mode=save_mode,
    )

    assert ver == "v2026.11.6"
    assert versioning.create_version.await_args.kwargs["scope"] == expected_scope
    if save_mode:
        assert versioning.create_version.await_args.kwargs["sections"] == {"objectTypes", "properties", "qaPaths"}
    else:
        assert versioning.create_version.await_args.kwargs["sections"] is None


async def test_publish_service_rollback_keeps_formal_scope(monkeypatch):
    from app.modules.static import publish as publish_mod

    at = datetime(2026, 11, 23, 2, tzinfo=UTC)
    user = SimpleNamespace(id="U010001", name="王敏", is_ontology_admin=True, func={"releases": "manage"})
    session = SimpleNamespace(
        info={},
        scalars=AsyncMock(return_value=[]),
        add=lambda _obj: None,
        flush=AsyncMock(),
    )
    target = SimpleNamespace(id=6, ver="v2026.11.6", parent_ver="v2026.11.5")
    rolled = SimpleNamespace(id=7, ver="v2026.11.7")
    repo = SimpleNamespace(by_ver=AsyncMock(side_effect=[target, rolled]))
    versioning = SimpleNamespace(create_version=AsyncMock(return_value="v2026.11.7"))

    monkeypatch.setattr(publish_mod.clock, "now", lambda: at)
    monkeypatch.setattr(publish_mod, "get_adapter", lambda _s: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(publish_mod, "ReleaseRepo", lambda _s: repo)
    monkeypatch.setattr(publish_mod, "next_cr_code", AsyncMock(return_value="CR-0100"))

    svc = publish_mod.PublishService(session, versioning=versioning)
    ver = await svc.rollback(user, "v2026.11.6", "回滚测试")

    assert ver == "v2026.11.7"
    assert versioning.create_version.await_args.kwargs["scope"] == "formal"
    assert versioning.create_version.await_args.kwargs["rollback_of"] == "v2026.11.6"


async def test_versioning_create_version_forwards_scope_and_append_defaults_working(monkeypatch):
    from app.modules.versioning import service as ver_mod

    assert inspect.signature(ver_mod.VersioningService._append).parameters["scope"].default == "working"

    provider = SimpleNamespace(build_snapshot=AsyncMock(return_value={"objectTypes": {}}))
    svc = ver_mod.VersioningService(provider)
    append_mock = AsyncMock(return_value=SimpleNamespace(id=10, ver="v2026.11.2"))
    monkeypatch.setattr(svc, "_append", append_mock)
    monkeypatch.setattr(ver_mod, "get_adapter", lambda _s: SimpleNamespace(xact_lock=AsyncMock()))
    monkeypatch.setattr(
        ver_mod,
        "ReleaseRepo",
        lambda _s: SimpleNamespace(latest=AsyncMock(return_value=SimpleNamespace(id=9, ver="v2026.11.1"))),
    )

    ver = await svc.create_version(
        SimpleNamespace(),
        ["CR-0001"],
        published_by="U010001",
        note="AI 构建定义",
        scope="working",
    )
    assert ver == "v2026.11.2"
    assert append_mock.await_args.kwargs["scope"] == "working"

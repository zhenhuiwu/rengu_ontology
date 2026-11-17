"""QA业务API测试的真实静态对象身份与角色授权；不覆盖行级过滤器。"""

from contextlib import asynccontextmanager

from app.modules.static.sections import BUILDERS
from app.modules.versioning.sections import isolated_sections
from app.seeds.loader import run_seeds
from tests.function_access_support import grant_fixture_roles
from tests.helpers.workspace import TEST_DB, bind_workspace_members


async def seed_qa_access(session):
    from app.common.sql_guard import load_governed_tables
    from app.modules.biz import governance  # noqa: F401  Explicit fixture setup, independent of earlier HTTP requests.

    with isolated_sections(*BUILDERS):
        await run_seeds(session, ["versioning", "static", "biz", "qa"])
    await grant_fixture_roles(session, {"U010001": "R-01", "U010763": "R-05"})
    await bind_workspace_members(session)
    await load_governed_tables(session)


def use_transaction_local_reader(monkeypatch, session):
    """Expose uncommitted fixture rows; production readonly transport is tested separately."""
    from app.common.ontology import require_ontology_id
    from app.modules.data.external_mirror import load_read_snapshot
    from app.modules.qa import readonly

    url = session.get_bind().engine.url
    assert url.database == TEST_DB and TEST_DB.startswith(("rengu_test", "rengu_fix_"))
    assert url.host in {"127.0.0.1", "localhost", "::1"}

    @asynccontextmanager
    async def read(request_session, connection=None):
        assert request_session is session, "Fixture reader cannot serve another session"
        async with readonly.shared_local_reads(session):
            connection = await session.connection()
            if "local_mirror_snapshot" not in session.info:
                oid = require_ontology_id(session)
                session.info["local_mirror_snapshot"] = oid, await load_read_snapshot(connection, oid)
            yield connection

    # shortcut: reuse the rollback transaction; test_read_snapshot_consistency covers real reader isolation.
    monkeypatch.setattr(readonly, "local_read", read)
